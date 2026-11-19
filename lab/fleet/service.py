"""The fleet: cloud workers created for runs and deleted after them (PLAN.md, stage 11).

It runs as a service of its own (lab/fleet/app.py). It is the only holder of the cloud
token, and it checks every request against two layers of bounds:

- **ceilings**, set at install in the control server's `.env` (FISHBOWL_FLEET_MAX_*):
  the UI cannot set anything above them, so a compromised admin service cannot either;
- **limits**, set in the UI (Settings → Workers) up to the ceilings, kept in the fleet's
  own volume and recorded as `fleet.limits_changed` events.

A worker goes requested → booting → preparing → ready → busy → idle → deleting →
destroyed (or failed → deleting → destroyed). The admin service prepares and checks a
worker (images, relay, escape checks) and reports `ready` or `failed`; everything else
happens here. The reaper (every tick) deletes:
- whatever is past its deadline;
- idle workers after the idle timeout;
- failed workers;
- any machine tagged as a Fishbowl worker that the table does not know.

Each worker's cost (its lifetime times the provider's hourly price) is recorded when it
is destroyed.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lab.fleet.certs import make_worker_keys, write_files
from lab.fleet.providers import DigitalOcean, Provider, ProviderError
from lab.fleet.worker_init import render
from lab.store import append_event, connect

logger = logging.getLogger("fishbowl.fleet")

ACTIVE = ("requested", "booting", "preparing", "ready", "busy", "idle", "deleting", "failed")
LIVE = ("booting", "preparing", "ready", "busy", "idle")  # count against the limits
PORTS = [2376, 7443]
TOKEN_FILE = "digitalocean.token"
LIMITS_FILE = "limits.json"


class FleetError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class FleetBusy(FleetError):
    """No worker can be made now (a limit is reached): the run waits."""


@dataclass
class Limits:
    max_workers: int = 1
    max_price_hourly: float = 0.25  # USD/hour for one worker (the largest size allowed)
    max_hours: float = 6  # a worker's lifetime, at most
    max_usd_per_experiment: float = 2  # machine cost of all of an experiment's workers
    max_usd_per_month: float = 20  # machine cost of all workers this month
    default_size: str = "s-4vcpu-8gb"
    region: str = "fra1"
    idle_minutes: float = 10  # an idle worker is kept this long for the next run


CEILING_ENV = {
    "max_workers": "FISHBOWL_FLEET_MAX_WORKERS",
    "max_price_hourly": "FISHBOWL_FLEET_MAX_PRICE_HOURLY",
    "max_hours": "FISHBOWL_FLEET_MAX_HOURS",
    "max_usd_per_experiment": "FISHBOWL_FLEET_MAX_USD_PER_EXPERIMENT",
    "max_usd_per_month": "FISHBOWL_FLEET_MAX_USD_PER_MONTH",
}
CEILING_DEFAULTS = {
    "max_workers": 2,
    "max_price_hourly": 0.5,
    "max_hours": 12,
    "max_usd_per_experiment": 5,
    "max_usd_per_month": 30,
}


def ceilings_from_env() -> dict[str, float]:
    out = {}
    for key, var in CEILING_ENV.items():
        raw = os.environ.get(var)
        out[key] = float(raw) if raw else float(CEILING_DEFAULTS[key])
    return out


def _now_iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def _ts(iso: str | None) -> float | None:
    return datetime.fromisoformat(iso).timestamp() if iso else None


class Fleet:
    def __init__(
        self,
        *,
        state_dir: str | os.PathLike[str],
        docker_certs_dir: str | os.PathLike[str],
        uplink_certs_dir: str | os.PathLike[str],
        control_ip: str | None,
        db_path=None,
        ceilings: dict[str, float] | None = None,
        provider_factory: Callable[[str], Provider] = DigitalOcean,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.docker_certs_dir = Path(docker_certs_dir)
        self.uplink_certs_dir = Path(uplink_certs_dir)
        self.control_ip = control_ip
        self.db_path = db_path
        self.ceilings = ceilings or ceilings_from_env()
        self.provider_factory = provider_factory
        self.clock = clock
        self.lock = threading.RLock()
        self._provider: Provider | None = None
        self._firewall_for: str | None = None
        self._sizes: tuple[float, list] | None = None

    # --- the token -------------------------------------------------------------------

    def _token_path(self) -> Path:
        return self.state_dir / TOKEN_FILE

    def set_token(self, token: str) -> dict[str, Any]:
        token = token.strip()
        if not (20 <= len(token) <= 200) or not token.isprintable() or " " in token:
            raise FleetError("that does not look like an API token", 422)
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self._token_path().with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(token)
        os.replace(tmp, self._token_path())
        self._provider = None
        self._sizes = None
        self._event("fleet", "fleet.token_set", {})  # never the token, not even a hint
        return self.token_status()

    def remove_token(self) -> bool:
        removed = self._token_path().exists()
        self._token_path().unlink(missing_ok=True)
        self._provider = None
        if removed:
            self._event("fleet", "fleet.token_removed", {})
        return removed

    def token_status(self) -> dict[str, Any]:
        path = self._token_path()
        if not path.exists():
            return {"set": False}
        token = path.read_text()
        return {"set": True, "hint": "…" + token[-4:], "set_at": int(path.stat().st_mtime)}

    def provider(self) -> Provider:
        if self._provider is None:
            if not self._token_path().exists():
                raise FleetError("no cloud token: set one in Settings → Workers", 409)
            self._provider = self.provider_factory(self._token_path().read_text().strip())
        return self._provider

    # --- limits -----------------------------------------------------------------------

    def limits(self) -> Limits:
        path = self.state_dir / LIMITS_FILE
        data = json.loads(path.read_text()) if path.exists() else {}
        limits = Limits(**{k: v for k, v in data.items() if k in Limits.__dataclass_fields__})
        for key, ceiling in self.ceilings.items():  # a lowered ceiling wins over a stored limit
            if getattr(limits, key) > ceiling:
                setattr(limits, key, type(getattr(limits, key))(ceiling))
        return limits

    def set_limits(self, changes: dict[str, Any]) -> Limits:
        with self.lock:
            limits = self.limits()
            for key, value in changes.items():
                if key not in Limits.__dataclass_fields__:
                    raise FleetError(f"unknown limit {key!r}", 422)
                kind = type(getattr(Limits(), key))
                try:
                    value = kind(value)
                except (TypeError, ValueError) as exc:
                    raise FleetError(f"{key}: not a {kind.__name__}", 422) from exc
                if kind in (int, float):
                    if value < 0:
                        raise FleetError(f"{key} cannot be negative", 422)
                    ceiling = self.ceilings.get(key)
                    if ceiling is not None and value > ceiling:
                        raise FleetError(
                            f"{key} = {value} is above its ceiling ({ceiling}), set at install"
                            " in the control server's .env",
                            422,
                        )
                setattr(limits, key, value)
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            (self.state_dir / LIMITS_FILE).write_text(json.dumps(asdict(limits), indent=2))
            self._event(
                "fleet",
                "fleet.limits_changed",
                {"limits": asdict(limits), "changed": sorted(changes)},
            )
            return limits

    def sizes(self) -> list[dict[str, Any]]:
        if self._sizes and self.clock() - self._sizes[0] < 3600:
            sizes = self._sizes[1]
        else:
            sizes = self.provider().sizes()
            self._sizes = (self.clock(), sizes)
        limits = self.limits()
        return [
            {
                **asdict(s),
                "allowed": s.available
                and s.price_hourly <= limits.max_price_hourly
                and limits.region in s.regions,
            }
            for s in sizes
        ]

    # --- spending ---------------------------------------------------------------------

    def cost(self, row) -> float:
        if not row["provider_id"]:  # never created at the provider: nothing was billed
            return 0.0
        start = _ts(row["created_at"])
        end = _ts(row["destroyed_at"]) or self.clock()
        return round(max(0.0, end - start) / 3600 * row["price_hourly"], 4)

    def spent(self, experiment_id: str | None = None, month: bool = False) -> float:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM workers").fetchall()
        finally:
            conn.close()
        now = datetime.fromtimestamp(self.clock(), UTC)
        total = 0.0
        for r in rows:
            if experiment_id and r["experiment_id"] != experiment_id:
                continue
            if month:
                created = datetime.fromisoformat(r["created_at"])
                if (created.year, created.month) != (now.year, now.month):
                    continue
            total += self.cost(r)
        return round(total, 4)

    # --- workers ------------------------------------------------------------------------

    def _event(self, worker_id: str, type_: str, payload: dict[str, Any], row=None) -> None:
        conn = connect(self.db_path)
        try:
            append_event(
                conn,
                experiment_id=(row and row["experiment_id"]) or "fleet",
                run_id=(row and row["run_id"]) or "fleet",
                source="system",
                type=type_,
                payload={"worker_id": worker_id, **payload},
            )
        finally:
            conn.close()

    def _set(self, worker_id: str, **fields) -> None:
        conn = connect(self.db_path)
        try:
            cols = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE workers SET {cols} WHERE id = ?", (*fields.values(), worker_id))
            conn.commit()
        finally:
            conn.close()

    def get(self, worker_id: str):
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise FleetError(f"no worker {worker_id}", 404)
        return row

    def describe(self, row) -> dict[str, Any]:
        out = dict(row)
        out["cost_usd"] = self.cost(row)
        return out

    def list_workers(self, include_destroyed: bool = True) -> list[dict[str, Any]]:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM workers ORDER BY created_at DESC").fetchall()
        finally:
            conn.close()
        return [self.describe(r) for r in rows if include_destroyed or r["state"] != "destroyed"]

    def _live_rows(self):
        conn = connect(self.db_path)
        try:
            marks = ",".join("?" * len(LIVE))
            return conn.execute(f"SELECT * FROM workers WHERE state IN ({marks})", LIVE).fetchall()
        finally:
            conn.close()

    def request(
        self,
        *,
        run_id: str,
        experiment_id: str,
        size: str | None = None,
        hours: float | None = None,
    ) -> dict[str, Any]:
        """A worker for a run: an idle one of that size, or a new one if the limits allow."""
        with self.lock:
            limits = self.limits()
            size = size or limits.default_size
            for row in self._live_rows():
                if row["state"] == "idle" and row["size"] == size:
                    self._set(
                        row["id"],
                        state="busy",
                        run_id=run_id,
                        experiment_id=experiment_id,
                        released_at=None,
                    )
                    self._event(row["id"], "worker.reused", {"run_id": run_id})
                    return self.describe(self.get(row["id"]))
            if not self.control_ip:
                raise FleetError("FISHBOWL_CONTROL_IP is not set on the control server", 409)
            if len(self._live_rows()) >= limits.max_workers:
                # At the limit, an idle worker beats waiting for it to be deleted and a new
                # one to boot (an analysis queued after a big run did): taken if it is at
                # least as big as the size asked for; a smaller one is deleted now, to make
                # room for the right size.
                catalog = {s["slug"]: s for s in self.sizes()}
                want = catalog.get(size)

                def fits(row) -> bool:
                    have = catalog.get(row["size"])
                    return bool(want and have and have["vcpus"] >= want["vcpus"]
                                and have["memory_mb"] >= want["memory_mb"])  # fmt: skip

                idle = [r for r in self._live_rows() if r["state"] == "idle"]
                bigger = [r for r in idle if fits(r)]
                if bigger:
                    row = min(bigger, key=lambda r: r["price_hourly"])  # the cheapest that fits
                    self._set(row["id"], state="busy", run_id=run_id, experiment_id=experiment_id,
                              released_at=None)  # fmt: skip
                    reuse = {"run_id": run_id, "asked_size": size, "size": row["size"]}
                    self._event(row["id"], "worker.reused", reuse)
                    return self.describe(self.get(row["id"]))
                for row in idle:  # too small for this run: make room for the right one
                    self.delete(row["id"], f"too small for {run_id} ({size})")
                if len(self._live_rows()) >= limits.max_workers:
                    raise FleetBusy(f"the most workers at once ({limits.max_workers}) are in use")
            sizes = {s["slug"]: s for s in self.sizes()}
            if size not in sizes:
                raise FleetError(f"unknown size {size!r}", 422)
            if not sizes[size]["allowed"]:
                raise FleetError(
                    f"size {size} is not allowed (over "
                    f"${limits.max_price_hourly}/h or not in {limits.region})",
                    422,
                )
            price = sizes[size]["price_hourly"]
            if hours and hours > limits.max_hours:  # never cut a run short: refuse it now
                raise FleetError(
                    f"the run needs a worker for {hours:g} h, over the limit of"
                    f" {limits.max_hours:g} h (Settings → Workers)",
                    422,
                )
            life_h = hours or limits.max_hours
            worst = round(price * life_h, 4)
            if self.spent(experiment_id) + worst > limits.max_usd_per_experiment:
                raise FleetError(
                    f"this experiment's machine cost could pass ${limits.max_usd_per_experiment}"
                    f" (spent ${self.spent(experiment_id)}, this worker up to ${worst})"
                )
            if self.spent(month=True) + worst > limits.max_usd_per_month:
                raise FleetError(
                    f"this month's machine cost could pass ${limits.max_usd_per_month}"
                    f" (spent ${self.spent(month=True)}, this worker up to ${worst})"
                )

            worker_id = f"wkr-{secrets.token_hex(4)}"
            keys = make_worker_keys(worker_id)
            write_files(self.docker_certs_dir / worker_id, keys.docker.control_files())
            write_files(self.uplink_certs_dir / worker_id, keys.uplink.control_files())
            write_files(self.state_dir / "relay" / worker_id, keys.relay_files())
            now = self.clock()
            deadline = int(now + life_h * 3600)
            provider = self.provider()
            conn = connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO workers (id, provider, size, region, state, price_hourly,"
                    " run_id, experiment_id, created_at, deadline)"
                    " VALUES (?, ?, ?, ?, 'requested', ?, ?, ?, ?, ?)",
                    (
                        worker_id,
                        provider.name,
                        size,
                        limits.region,
                        price,
                        run_id,
                        experiment_id,
                        _now_iso(now),
                        deadline,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            self._event(
                worker_id,
                "worker.requested",
                {
                    "size": size,
                    "region": limits.region,
                    "price_hourly": price,
                    "deadline": deadline,
                    "run_id": run_id,
                },
                self.get(worker_id),
            )
            try:
                if self._firewall_for != self.control_ip:
                    provider.ensure_firewall(self.control_ip, PORTS)
                    self._firewall_for = self.control_ip
                user_data = render(
                    control_ip=self.control_ip,
                    max_minutes=int(life_h * 60) + 10,
                    worker_files=keys.docker.worker_files(),
                )
                machine = provider.create(
                    name=worker_id, size=size, region=limits.region, user_data=user_data
                )
            except (ProviderError, ValueError) as exc:
                self._fail(worker_id, f"create failed: {exc}")
                raise FleetError(f"the provider refused: {exc}", 502) from exc
            except Exception as exc:  # a fault of ours: say what it was, leave nothing hanging
                logger.exception("requesting worker %s failed", worker_id)
                self._fail(worker_id, f"create failed: {type(exc).__name__}: {exc}")
                raise FleetError(f"could not create the worker: {type(exc).__name__}: {exc}",
                                 500) from exc  # fmt: skip
            self._set(worker_id, state="booting", provider_id=machine.provider_id)
            return self.describe(self.get(worker_id))

    def relay_files(self, worker_id: str) -> dict[str, bytes]:
        base = self.state_dir / "relay" / worker_id
        return {p.name: p.read_bytes() for p in base.iterdir()} if base.exists() else {}

    def mark_ready(self, worker_id: str, checks: dict[str, Any] | None = None) -> dict[str, Any]:
        row = self.get(worker_id)
        if row["state"] != "preparing":
            raise FleetError(f"worker {worker_id} is {row['state']}, not preparing")
        self._set(
            worker_id, state="busy" if row["run_id"] else "ready", ready_at=_now_iso(self.clock())
        )
        self._event(worker_id, "worker.ready", {"checks": checks or {}}, row)
        return self.describe(self.get(worker_id))

    def mark_failed(self, worker_id: str, detail: str) -> dict[str, Any]:
        self._fail(worker_id, detail)
        return self.describe(self.get(worker_id))

    def _fail(self, worker_id: str, detail: str) -> None:
        row = self.get(worker_id)
        self._set(worker_id, state="failed", detail=detail[:1000])
        self._event(worker_id, "worker.failed", {"detail": detail[:1000]}, row)

    def release(self, worker_id: str) -> dict[str, Any]:
        """Its run no longer needs it: kept idle for the next run, or deleted now."""
        with self.lock:
            row = self.get(worker_id)
            if row["state"] in ("deleting", "destroyed"):
                return self.describe(row)
            if row["state"] not in ("busy", "ready", "preparing", "booting", "requested"):
                return self.delete(worker_id, "released")
            if self.limits().idle_minutes <= 0 or row["state"] != "busy":
                return self.delete(worker_id, "released")
            self._set(worker_id, state="idle", released_at=_now_iso(self.clock()))
            self._event(worker_id, "worker.idle", {}, row)
            return self.describe(self.get(worker_id))

    def delete(self, worker_id: str, reason: str) -> dict[str, Any]:
        with self.lock:
            row = self.get(worker_id)
            if row["state"] == "destroyed":
                return self.describe(row)
            if row["provider_id"]:
                try:
                    self.provider().delete(row["provider_id"])
                except (ProviderError, FleetError) as exc:
                    logger.warning("deleting %s failed (will retry): %s", worker_id, exc)
                    self._set(worker_id, state="deleting", detail=f"{reason}; delete: {exc}"[:1000])
                    return self.describe(self.get(worker_id))
            self._set(worker_id, state="deleting", detail=row["detail"] or reason)
            self._event(worker_id, "worker.deleting", {"reason": reason}, row)
            if not row["provider_id"]:
                self._destroyed(worker_id)
            return self.describe(self.get(worker_id))

    def _destroyed(self, worker_id: str) -> None:
        self._set(worker_id, state="destroyed", destroyed_at=_now_iso(self.clock()))
        row = self.get(worker_id)
        for base in (self.docker_certs_dir, self.uplink_certs_dir, self.state_dir / "relay"):
            shutil.rmtree(base / worker_id, ignore_errors=True)
        hours = round((_ts(row["destroyed_at"]) - _ts(row["created_at"])) / 3600, 4)
        self._event(
            worker_id,
            "worker.destroyed",
            {
                "hours": hours,
                "cost_usd": self.cost(row),
                "price_hourly": row["price_hourly"],
                "size": row["size"],
            },
            row,
        )

    # --- the loop -----------------------------------------------------------------------

    def tick(self) -> None:
        """Boot progress, deletions, the reaper. Safe to call often."""
        with self.lock:
            try:
                provider = self.provider()
            except FleetError:
                return  # no token: nothing can exist at the provider
            now = self.clock()
            conn = connect(self.db_path)
            try:
                rows = conn.execute(
                    f"SELECT * FROM workers WHERE state IN ({','.join('?' * len(ACTIVE))})", ACTIVE
                ).fetchall()
            finally:
                conn.close()
            for row in rows:
                try:
                    self._tick_one(provider, row, now)
                except (ProviderError, FleetError) as exc:
                    logger.warning("worker %s: %s", row["id"], exc)
            self._reap_strays(provider)

    def _tick_one(self, provider: Provider, row, now: float) -> None:
        wid, state = row["id"], row["state"]
        if state == "deleting":
            if not row["provider_id"] or provider.get(row["provider_id"]) is None:
                self._destroyed(wid)
            else:
                provider.delete(row["provider_id"])
            return
        if now >= row["deadline"]:
            self.delete(wid, "deadline")
            return
        if state == "failed":
            self.delete(wid, "failed")
            return
        if state == "requested" and now - _ts(row["created_at"]) > 600:  # never got created
            self._fail(wid, "stuck as requested: never created at the provider")
            return
        if state == "idle":
            idle_s = now - (_ts(row["released_at"]) or now)
            if idle_s >= self.limits().idle_minutes * 60:
                self.delete(wid, "idle")
            return
        if state == "booting":
            machine = provider.get(row["provider_id"])
            if machine is None:
                self._fail(wid, "the machine disappeared while booting")
            elif machine.status == "active" and machine.address:
                self._set(wid, state="preparing", address=machine.address)
                self._event(wid, "worker.booted", {"address": machine.address}, row)
            elif now - _ts(row["created_at"]) > 900:
                self._fail(wid, "did not boot in 15 minutes")

    def _reap_strays(self, provider: Provider) -> None:
        conn = connect(self.db_path)
        try:
            known = {
                r["provider_id"]
                for r in conn.execute(
                    "SELECT provider_id FROM workers WHERE state != 'destroyed'"
                ).fetchall()
            }
        finally:
            conn.close()
        for machine in provider.list_tagged():
            if machine.provider_id not in known:
                logger.warning("deleting stray worker %s (%s)", machine.name, machine.provider_id)
                provider.delete(machine.provider_id)
                self._event(
                    machine.name, "worker.stray_deleted", {"provider_id": machine.provider_id}
                )

    def status(self) -> dict[str, Any]:
        return {
            "token": self.token_status(),
            "control_ip": self.control_ip,
            "limits": asdict(self.limits()),
            "ceilings": self.ceilings,
            "spent_month_usd": self.spent(month=True),
            "live": len(self._live_rows()),
        }
