"""Admin API for providers: keys set from the UI, their status, and the account balance
compared with what the lab recorded (see lab.provider_keys for how keys are kept)."""

from __future__ import annotations

import logging
import sqlite3
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from lab import provider_keys
from lab.gateway.config import load_providers
from lab.store import connect

logger = logging.getLogger("fishbowl.admin.providers")
router = APIRouter()


def _db():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


Db = Annotated[sqlite3.Connection, Depends(_db)]


def _provider(name: str):
    config = load_providers()
    if name not in config.providers:
        raise HTTPException(404, f"no provider {name!r}")
    return config.providers[name]


def lab_recorded_usd(conn: sqlite3.Connection, provider: str, since: float, until: float) -> float:
    """What the lab recorded as spent on one provider's calls between two times: the
    settled cost of each call (llm.response / llm.error) whose request went to it."""
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
    until_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until + 1))
    row = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(json_extract(r.payload, '$.actual_usd'),"
        " json_extract(r.payload, '$.charged_usd'), 0)), 0)"
        " FROM events r JOIN events q ON q.run_id = r.run_id AND q.type = 'llm.request'"
        " AND json_extract(q.payload, '$.request_id') = json_extract(r.payload, '$.request_id')"
        " WHERE r.type IN ('llm.response', 'llm.error') AND r.ts >= ? AND r.ts < ?"
        " AND json_extract(q.payload, '$.provider') = ?",
        (since_iso, until_iso, provider),
    ).fetchone()
    return round(row[0] or 0.0, 6)


def spending(conn: sqlite3.Connection, provider: str, hours: float | None = 24) -> dict | None:
    """The provider's balance change between two readings, next to what the lab recorded
    in the same span. Top-ups make the provider's figure meaningless; that is flagged."""
    history = provider_keys.balance_history(provider)
    if hours is not None:
        history = [h for h in history if h["at"] >= time.time() - hours * 3600] or history[-1:]
    if len(history) < 2:
        return None
    first, last = history[0], history[-1]
    provider_spent = round(first["total"] - last["total"], 6)
    topped_up = any(
        b["total"] > a["total"] + 1e-9 for a, b in zip(history, history[1:], strict=False)
    )
    return {
        "since": first["at"], "until": last["at"], "currency": last.get("currency"),
        "provider_spent": provider_spent,
        "lab_recorded": lab_recorded_usd(conn, provider, first["at"], last["at"]),
        "topped_up": topped_up, "readings": len(history),
    }  # fmt: skip


@router.get("/api/providers")
def list_providers(conn: Db) -> list[dict[str, Any]]:
    """Each provider: where its key comes from (never the key: only a hint for one set
    here), the last check, the balance, and the lab's recorded spending beside it."""
    config = load_providers()
    out = []
    for name, p in config.providers.items():
        status = provider_keys.read_status(name)
        out.append({
            "name": name, "kind": p.kind, "key_env": p.key_env,
            "ui_key": provider_keys.key_info(name),
            "status": status,
            "has_balance": bool(p.balance_url),
            "spending_24h": spending(conn, name, 24) if p.kind == "openai" else None,
            "spending_all": spending(conn, name, None) if p.kind == "openai" else None,
        })  # fmt: skip
    return out


class KeyIn(BaseModel):
    key: str = Field(min_length=8, max_length=300)


@router.put("/api/providers/{name}/key")
def set_key(name: str, body: KeyIn) -> dict[str, Any]:
    """Set a provider's API key. It is never returned, logged or put in an event; the
    gateway uses it from its next call, and is asked to check it now."""
    provider = _provider(name)
    if provider.kind != "openai":
        raise HTTPException(422, f"provider {name!r} takes no key")
    try:
        info = provider_keys.set_key(name, body.key.strip())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(503, f"cannot store the key: {exc.strerror}") from exc
    requested = provider_keys.request_check(name)
    logger.info("API key for %s set from the UI (%s)", name, info["hint"])
    return {"provider": name, **info, "check_requested_at": requested}


@router.delete("/api/providers/{name}/key")
def remove_key(name: str) -> dict[str, Any]:
    """Remove a key set here; the gateway falls back to the one in .env, if any."""
    _provider(name)
    removed = provider_keys.remove_key(name)
    provider_keys.request_check(name)
    logger.info("API key for %s removed from the UI", name)
    return {"provider": name, "removed": removed}


@router.post("/api/providers/{name}/check")
def check(name: str) -> dict[str, Any]:
    """Ask the gateway to check the key and read the balance now (within seconds)."""
    if _provider(name).kind != "openai":
        raise HTTPException(422, f"provider {name!r} has nothing to check")
    return {"provider": name, "check_requested_at": provider_keys.request_check(name)}
