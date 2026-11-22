"""Budgets, agent credentials and the reserve/settle ledger.

Amounts are integer nano-dollars (`nusd`, 1e-9 USD). An agent's committed spend is
everything settled plus every reservation not yet settled, so concurrent calls can
never push it past the budget: each reservation is checked against the budget
inside one `BEGIN IMMEDIATE` transaction, which serializes all reservers.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal

from lab.store.events import append_event, utc_now

NUSD_PER_USD = 1_000_000_000
TOKEN_PREFIX = "fb_"


def usd_to_nusd(usd: float | str | Decimal) -> int:
    return int((Decimal(str(usd)) * NUSD_PER_USD).to_integral_value())


def nusd_to_usd(nusd: int) -> float:
    return nusd / NUSD_PER_USD


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class BudgetError(Exception):
    """A budget operation was refused."""


class BudgetExceeded(BudgetError):
    def __init__(self, scope: str, needed_nusd: int, remaining_nusd: int):
        super().__init__(
            f"{scope} budget exceeded: needs {nusd_to_usd(needed_nusd):.6f} USD, "
            f"{nusd_to_usd(remaining_nusd):.6f} USD remaining"
        )
        self.scope = scope
        self.needed_nusd = needed_nusd
        self.remaining_nusd = remaining_nusd


class CallsExhausted(BudgetError):
    """The agent (or a pool it draws on) has made all the model calls it may make."""

    def __init__(self, scope: str, limit: int):
        super().__init__(f"{scope} calls exhausted: all {limit} model calls are used")
        self.scope = scope
        self.limit = limit


class RateLimited(BudgetError):
    def __init__(self, message: str, retry_after_s: int):
        super().__init__(message)
        self.retry_after_s = retry_after_s


BUSY_RETRY_S = 3


class BudgetBusy(RateLimited):
    """The call would fit in what is left once other calls' open reservations settle, but
    not now: a shared budget (the run's, a pool) is held by calls in flight, each reserved
    at its worst case. Wait and try again; refusing it as exhausted would end an agent
    because others happened to be mid-call (a $0.015 purse held four reservations of
    $0.0035 while a fraction of it was spent)."""

    def __init__(self, scope: str, needed_nusd: int, current: Spend):
        super().__init__(
            f"{scope} budget busy: needs {nusd_to_usd(needed_nusd):.6f} USD, "
            f"{nusd_to_usd(current.remaining_nusd):.6f} USD free while"
            f" {nusd_to_usd(current.open_reserved_nusd):.6f} USD is reserved by calls in"
            f" flight; retry in {BUSY_RETRY_S}s",
            BUSY_RETRY_S,
        )
        self.scope = scope
        self.needed_nusd = needed_nusd


@dataclass(frozen=True)
class Credential:
    experiment_id: str
    run_id: str
    agent_id: str
    budget_nusd: int
    allowed_models: tuple[str, ...]
    max_output_tokens: int
    rate_per_min: int
    max_calls: int | None = None  # model calls this agent may make in the run; None: any


# --- setup (admin side) -----------------------------------------------------


def allocate_run_budget(
    conn: sqlite3.Connection, *, experiment_id: str, run_id: str, budget_usd: float
) -> None:
    nusd = usd_to_nusd(budget_usd)
    if nusd < 0:
        raise BudgetError("budget must be >= 0")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO run_budgets (run_id, experiment_id, budget_nusd, created_at)"
            " VALUES (?, ?, ?, ?)",
            (run_id, experiment_id, nusd, utc_now()),
        )
        append_event(
            conn,
            experiment_id=experiment_id,
            run_id=run_id,
            source="system",
            type="budget.allocated",
            payload={"scope": "run", "budget_usd": nusd_to_usd(nusd)},
        )
        conn.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise BudgetError(f"run {run_id} already has a budget") from exc
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def allocate_pool(
    conn: sqlite3.Connection,
    *,
    experiment_id: str,
    run_id: str,
    pool: str,
    budget_usd: float,
    members: list[str],
    max_calls: int | None = None,
) -> None:
    """A budget shared by `members`, checked on every call in addition to their own
    budgets and the run's; with `max_calls`, also a number of model calls they share."""
    nusd = usd_to_nusd(budget_usd)
    if nusd < 0 or not members:
        raise BudgetError("a pool needs a budget >= 0 and at least one member")
    if max_calls is not None and (not isinstance(max_calls, int) or max_calls <= 0):
        raise BudgetError("a pool's max_calls must be a whole number > 0")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO budget_pools (run_id, pool, budget_nusd, max_calls, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (run_id, pool, nusd, max_calls, utc_now()),
        )
        conn.executemany(
            "INSERT INTO budget_pool_members (run_id, pool, agent_id) VALUES (?, ?, ?)",
            [(run_id, pool, m) for m in members],
        )
        append_event(
            conn,
            experiment_id=experiment_id,
            run_id=run_id,
            source="system",
            type="budget.allocated",
            payload={
                "scope": "pool",
                "pool": pool,
                "members": members,
                "budget_usd": nusd_to_usd(nusd),
                **({"max_calls": max_calls} if max_calls else {}),
            },  # fmt: skip
        )
        conn.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise BudgetError(f"pool {pool} already exists in run {run_id}") from exc
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def adjust_budget(
    conn: sqlite3.Connection,
    *,
    experiment_id: str,
    run_id: str,
    scope: str,
    target: str,
    delta_nusd: int,
    reason: str,
) -> Spend:
    """Change a budget during a run (e.g. a budget cut). Recorded as budget.adjusted."""
    if scope not in ("run", "agent", "pool"):
        raise BudgetError(f"unknown budget scope {scope!r}")
    conn.execute("BEGIN IMMEDIATE")
    try:
        before = _scoped_spend(conn, run_id, scope, target)
        conn.execute(
            "INSERT INTO budget_adjustments (run_id, scope, target, delta_nusd, reason, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, scope, target, delta_nusd, reason, utc_now()),
        )
        after = _scoped_spend(conn, run_id, scope, target)
        append_event(
            conn,
            experiment_id=experiment_id,
            run_id=run_id,
            agent_id=target if scope == "agent" else None,
            source="system",
            type="budget.adjusted",
            payload={
                "scope": scope,
                "target": target,
                "reason": reason,
                "delta_usd": nusd_to_usd(delta_nusd),
                "budget_before_usd": nusd_to_usd(before.budget_nusd),
                "budget_after_usd": nusd_to_usd(after.budget_nusd),
                "remaining_after_usd": nusd_to_usd(after.remaining_nusd),
            },  # fmt: skip
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return after


def _scoped_spend(conn: sqlite3.Connection, run_id: str, scope: str, target: str) -> Spend:
    if scope == "run":
        return spend(conn, run_id)
    if scope == "agent":
        return spend(conn, run_id, target)
    return spend(conn, run_id, pool=target)


def pools_of(conn: sqlite3.Connection, run_id: str, agent_id: str) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT pool FROM budget_pool_members WHERE run_id = ? AND agent_id = ? ORDER BY pool",
            (run_id, agent_id),
        )
    ]


def issue_credential(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    agent_id: str,
    budget_usd: float,
    allowed_models: list[str],
    max_output_tokens: int = 4096,
    rate_per_min: int = 10,
    max_calls: int | None = None,
) -> str:
    """Create an agent's gateway token. Returns the token; only its hash is stored.
    `max_calls`: the model calls it may make in the run (None: any number)."""
    if not allowed_models:
        raise BudgetError("allowed_models must not be empty")
    if max_output_tokens <= 0 or rate_per_min <= 0:
        raise BudgetError("max_output_tokens and rate_per_min must be > 0")
    if max_calls is not None and (not isinstance(max_calls, int) or max_calls <= 0):
        raise BudgetError("max_calls must be a whole number > 0")
    nusd = usd_to_nusd(budget_usd)
    if nusd < 0:
        raise BudgetError("budget must be >= 0")
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    conn.execute("BEGIN IMMEDIATE")
    try:
        run = conn.execute(
            "SELECT experiment_id FROM run_budgets WHERE run_id = ?", (run_id,)
        ).fetchone()
        if run is None:
            raise BudgetError(f"run {run_id} has no budget; allocate one first")
        conn.execute(
            "INSERT INTO agent_credentials (token_sha256, experiment_id, run_id, agent_id,"
            " budget_nusd, allowed_models, max_output_tokens, rate_per_min, max_calls,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                hash_token(token),
                run["experiment_id"],
                run_id,
                agent_id,
                nusd,
                json.dumps(sorted(set(allowed_models))),
                max_output_tokens,
                rate_per_min,
                max_calls,
                utc_now(),
            ),
        )
        append_event(
            conn,
            experiment_id=run["experiment_id"],
            run_id=run_id,
            agent_id=agent_id,
            source="system",
            type="budget.allocated",
            payload={
                "scope": "agent",
                "budget_usd": nusd_to_usd(nusd),
                "allowed_models": sorted(set(allowed_models)),
                "max_output_tokens": max_output_tokens,
                "rate_per_min": rate_per_min,
            },
        )
        conn.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise BudgetError(f"agent {agent_id} in run {run_id} already has a credential") from exc
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return token


def revoke_credential(conn: sqlite3.Connection, *, run_id: str, agent_id: str) -> bool:
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT experiment_id FROM agent_credentials"
            " WHERE run_id = ? AND agent_id = ? AND revoked_at IS NULL",
            (run_id, agent_id),
        ).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE agent_credentials SET revoked_at = ? WHERE run_id = ? AND agent_id = ?",
                (utc_now(), run_id, agent_id),
            )
            append_event(
                conn,
                experiment_id=row["experiment_id"],
                run_id=run_id,
                agent_id=agent_id,
                source="system",
                type="agent.credential_revoked",
                payload={},
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return row is not None


def lookup_credential(conn: sqlite3.Connection, token: str) -> Credential | None:
    if not token.startswith(TOKEN_PREFIX):
        return None
    row = conn.execute(
        "SELECT * FROM agent_credentials WHERE token_sha256 = ? AND revoked_at IS NULL",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    return Credential(
        experiment_id=row["experiment_id"],
        run_id=row["run_id"],
        agent_id=row["agent_id"],
        budget_nusd=row["budget_nusd"],
        allowed_models=tuple(json.loads(row["allowed_models"])),
        max_output_tokens=row["max_output_tokens"],
        rate_per_min=row["rate_per_min"],
        max_calls=row["max_calls"],
    )


# --- accounting -------------------------------------------------------------


_COMMITTED_SQL = """
SELECT
  COALESCE(SUM(CASE WHEN l.kind = 'settle' THEN l.amount_nusd END), 0)
  + COALESCE(SUM(CASE WHEN l.kind = 'reserve' AND s.id IS NULL THEN l.amount_nusd END), 0)
    AS committed,
  COALESCE(SUM(CASE WHEN l.kind = 'reserve' AND s.id IS NULL THEN l.amount_nusd END), 0)
    AS open_reserved,
  COALESCE(SUM(CASE WHEN l.kind = 'settle' THEN l.amount_nusd END), 0) AS settled
FROM budget_ledger l
LEFT JOIN budget_ledger s ON s.settles = l.id
WHERE l.run_id = ? {agent_filter}
"""


@dataclass(frozen=True)
class Spend:
    budget_nusd: int
    settled_nusd: int
    open_reserved_nusd: int

    @property
    def committed_nusd(self) -> int:
        return self.settled_nusd + self.open_reserved_nusd

    @property
    def remaining_nusd(self) -> int:
        return self.budget_nusd - self.committed_nusd

    def to_dict(self) -> dict[str, float]:
        return {
            "budget_usd": nusd_to_usd(self.budget_nusd),
            "spent_usd": nusd_to_usd(self.settled_nusd),
            "reserved_usd": nusd_to_usd(self.open_reserved_nusd),
            "remaining_usd": nusd_to_usd(self.remaining_nusd),
        }


def _adjustment(conn: sqlite3.Connection, run_id: str, scope: str, target: str) -> int:
    return conn.execute(
        "SELECT COALESCE(SUM(delta_nusd), 0) FROM budget_adjustments"
        " WHERE run_id = ? AND scope = ? AND target = ?",
        (run_id, scope, target),
    ).fetchone()[0]


def spend(
    conn: sqlite3.Connection, run_id: str, agent_id: str | None = None, pool: str | None = None
) -> Spend:
    """A budget (its allocation plus any adjustments) and what has been committed
    against it: the run's, one agent's, or a shared pool's (all its members' calls)."""
    if pool is not None:
        budget_row = conn.execute(
            "SELECT budget_nusd FROM budget_pools WHERE run_id = ? AND pool = ?", (run_id, pool)
        ).fetchone()
        if budget_row is None:
            raise BudgetError(f"no pool {pool} in run {run_id}")
        sql = _COMMITTED_SQL.format(
            agent_filter="AND l.agent_id IN (SELECT agent_id FROM budget_pool_members"
            " WHERE run_id = ? AND pool = ?)"
        )
        row = conn.execute(sql, (run_id, run_id, pool)).fetchone()
        return Spend(
            budget_nusd=max(0, budget_row["budget_nusd"] + _adjustment(conn, run_id, "pool", pool)),
            settled_nusd=row["settled"],
            open_reserved_nusd=row["open_reserved"],
        )
    if agent_id is None:
        budget_row = conn.execute(
            "SELECT budget_nusd FROM run_budgets WHERE run_id = ?", (run_id,)
        ).fetchone()
        sql, params = _COMMITTED_SQL.format(agent_filter=""), (run_id,)
        scope, target = "run", run_id
    else:
        budget_row = conn.execute(
            "SELECT budget_nusd FROM agent_credentials WHERE run_id = ? AND agent_id = ?",
            (run_id, agent_id),
        ).fetchone()
        sql = _COMMITTED_SQL.format(agent_filter="AND l.agent_id = ?")
        params = (run_id, agent_id)
        scope, target = "agent", agent_id
    if budget_row is None:
        raise BudgetError(
            f"no budget for run {run_id}" + (f" agent {agent_id}" if agent_id else "")
        )
    row = conn.execute(sql, params).fetchone()
    return Spend(
        budget_nusd=max(0, budget_row["budget_nusd"] + _adjustment(conn, run_id, scope, target)),
        settled_nusd=row["settled"],
        open_reserved_nusd=row["open_reserved"],
    )


def _call_limits(conn: sqlite3.Connection, cred: Credential) -> list[tuple[str, int, int]]:
    """(scope, limit, calls made) for each call limit this agent's calls count against:
    its own, and each of its pools that has one. A call counts once it is reserved."""
    out = []
    if cred.max_calls:
        used = conn.execute(
            "SELECT COUNT(*) FROM budget_ledger WHERE run_id = ? AND agent_id = ?"
            " AND kind = 'reserve'",
            (cred.run_id, cred.agent_id),
        ).fetchone()[0]
        out.append(("agent", cred.max_calls, used))
    for row in conn.execute(
        "SELECT p.pool, p.max_calls FROM budget_pools p JOIN budget_pool_members m"
        " ON m.run_id = p.run_id AND m.pool = p.pool"
        " WHERE p.run_id = ? AND m.agent_id = ? AND p.max_calls IS NOT NULL",
        (cred.run_id, cred.agent_id),
    ).fetchall():
        used = conn.execute(
            "SELECT COUNT(*) FROM budget_ledger WHERE run_id = ? AND kind = 'reserve'"
            " AND agent_id IN (SELECT agent_id FROM budget_pool_members"
            " WHERE run_id = ? AND pool = ?)",
            (cred.run_id, cred.run_id, row["pool"]),
        ).fetchone()[0]
        out.append((f"pool:{row['pool']}", row["max_calls"], used))
    return out


def calls_left(conn: sqlite3.Connection, cred: Credential) -> int | None:
    """The fewest model calls left under any limit this agent has (None: no limit)."""
    limits = _call_limits(conn, cred)
    return min((limit - used for _, limit, used in limits), default=None)


def reserve(
    conn: sqlite3.Connection,
    cred: Credential,
    *,
    request_id: str,
    amount_nusd: int,
    event_payload: dict,
) -> int:
    """Atomically check the rate limit and both budgets, then reserve.

    Writes `budget.reserved` and `llm.request` events in the same transaction.
    Returns the reservation id. Raises RateLimited, BudgetBusy (it would fit once calls
    in flight settle: wait) or BudgetExceeded (it would not fit even then).
    """
    now_ms = int(time.time() * 1000)
    conn.execute("BEGIN IMMEDIATE")
    try:
        window = conn.execute(
            "SELECT created_ms FROM budget_ledger WHERE run_id = ? AND agent_id = ?"
            " AND kind = 'reserve' AND created_ms > ? ORDER BY created_ms",
            (cred.run_id, cred.agent_id, now_ms - 60_000),
        ).fetchall()
        if len(window) >= cred.rate_per_min:
            # A slot frees when the oldest call that still counts leaves the 60 s window.
            frees_at = window[len(window) - cred.rate_per_min][0] + 60_000
            retry_after = max(1, -(-(frees_at - now_ms) // 1000))  # ceil, seconds
            raise RateLimited(
                f"rate limit: {cred.rate_per_min} calls per minute; retry in {retry_after}s",
                retry_after,
            )
        for scope, limit, used in _call_limits(conn, cred):
            if used >= limit:
                raise CallsExhausted(scope, limit)
        checks = [
            ("agent", spend(conn, cred.run_id, cred.agent_id)),
            ("run", spend(conn, cred.run_id)),
        ]
        for (pool,) in conn.execute(
            "SELECT pool FROM budget_pool_members WHERE run_id = ? AND agent_id = ?",
            (cred.run_id, cred.agent_id),
        ).fetchall():
            checks.append((f"pool:{pool}", spend(conn, cred.run_id, pool=pool)))
        for scope, current in checks:
            if amount_nusd > current.remaining_nusd:
                if (
                    current.open_reserved_nusd > 0
                    and amount_nusd <= current.budget_nusd - current.settled_nusd
                ):
                    raise BudgetBusy(scope, amount_nusd, current)
                raise BudgetExceeded(scope, amount_nusd, current.remaining_nusd)
        cur = conn.execute(
            "INSERT INTO budget_ledger (created_ms, run_id, agent_id, request_id, kind,"
            " amount_nusd) VALUES (?, ?, ?, ?, 'reserve', ?)",
            (now_ms, cred.run_id, cred.agent_id, request_id, amount_nusd),
        )
        reservation_id = cur.lastrowid
        after = spend(conn, cred.run_id, cred.agent_id)
        _event(
            conn,
            cred,
            "budget.reserved",
            {
                "request_id": request_id,
                "reserved_usd": nusd_to_usd(amount_nusd),
                "agent_remaining_usd": nusd_to_usd(after.remaining_nusd),
            },
        )
        _event(conn, cred, "llm.request", {"request_id": request_id, **event_payload})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return reservation_id


def settle(
    conn: sqlite3.Connection,
    cred: Credential,
    *,
    reservation_id: int,
    request_id: str,
    amount_nusd: int,
    event_type: str,
    event_payload: dict,
) -> Spend:
    """Record the actual cost of a reserved call and its outcome event."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        reserved = conn.execute(
            "SELECT amount_nusd FROM budget_ledger WHERE id = ? AND kind = 'reserve'",
            (reservation_id,),
        ).fetchone()
        if reserved is None:
            raise BudgetError(f"no reservation {reservation_id}")
        conn.execute(
            "INSERT INTO budget_ledger (created_ms, run_id, agent_id, request_id, kind,"
            " amount_nusd, settles) VALUES (?, ?, ?, ?, 'settle', ?, ?)",
            (
                int(time.time() * 1000),
                cred.run_id,
                cred.agent_id,
                request_id,
                amount_nusd,
                reservation_id,
            ),
        )
        after = spend(conn, cred.run_id, cred.agent_id)
        settled_payload = {
            "request_id": request_id,
            "reserved_usd": nusd_to_usd(reserved["amount_nusd"]),
            "actual_usd": nusd_to_usd(amount_nusd),
            "agent_remaining_usd": nusd_to_usd(after.remaining_nusd),
        }
        if amount_nusd > reserved["amount_nusd"]:
            settled_payload["overrun"] = True  # should not happen; recorded if it does
        _event(conn, cred, "budget.settled", settled_payload)
        _event(conn, cred, event_type, {"request_id": request_id, **event_payload})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return after


def record_rejection(conn: sqlite3.Connection, cred: Credential, payload: dict) -> None:
    _event(conn, cred, "llm.rejected", payload)


def _event(conn: sqlite3.Connection, cred: Credential, type_: str, payload: dict) -> None:
    append_event(
        conn,
        experiment_id=cred.experiment_id,
        run_id=cred.run_id,
        agent_id=cred.agent_id,
        source="gateway",
        type=type_,
        payload=payload,
    )
