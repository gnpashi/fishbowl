"""Admin API for providers: keys set from the UI, their status, and the account balance
compared with what the lab recorded (see lab.provider_keys for how keys are kept)."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from lab import provider_keys
from lab.gateway.config import Model, extra_models, extra_models_path, load_providers
from lab.store import connect
from lab.store.budget import nusd_to_usd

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
    settled amounts in the budget ledger, by the model each agent's credential allows
    (one model per agent, so one provider). The ledger holds only small numbers, so this
    stays fast however long the conversations in the events are."""
    models = load_providers().models
    rows = conn.execute(
        "SELECT c.allowed_models, SUM(l.amount_nusd) FROM budget_ledger l"
        " JOIN agent_credentials c ON c.run_id = l.run_id AND c.agent_id = l.agent_id"
        " WHERE l.kind = 'settle' AND l.created_ms >= ? AND l.created_ms <= ?"
        " GROUP BY c.allowed_models",
        (int(since * 1000), int(until * 1000) + 1000),
    ).fetchall()
    total = 0
    for allowed, nusd in rows:
        names = json.loads(allowed)
        if names and names[0] in models and models[names[0]].provider == provider:
            total += nusd or 0
    return round(nusd_to_usd(total), 6)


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
            "has_catalog": bool(p.catalog_url),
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


# --- models added from a provider's catalog (stored on the data disk) -------------------

MODEL_NAME = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,99}$")
MAX_OUTPUT_CAP = 8192


@router.get("/api/providers/{name}/catalog")
def catalog(name: str, q: str = "", limit: int = 50) -> dict[str, Any]:
    """The provider's models that can call tools, as the gateway last fetched them."""
    if not _provider(name).catalog_url:
        raise HTTPException(422, f"provider {name!r} has no catalog")
    data = provider_keys.read_catalog(name) or {"fetched_at": None, "models": []}
    words = q.lower().split()
    models = [m for m in data["models"]
              if all(w in (m["id"] + " " + m["name"]).lower() for w in words)]  # fmt: skip
    models.sort(key=lambda m: (m["price_in_per_m"] + m["price_out_per_m"], m["id"]))
    added = {m["upstream"]: n for n, m in extra_models().items() if m.get("provider") == name}
    shown = models[: max(1, min(limit, 200))]
    return {"fetched_at": data["fetched_at"], "total": len(data["models"]), "matches": len(models),
            "models": [{**m, "added_as": added.get(m["id"])} for m in shown]}  # fmt: skip


@router.post("/api/providers/{name}/catalog/refresh")
def refresh_catalog(name: str) -> dict[str, Any]:
    if not _provider(name).catalog_url:
        raise HTTPException(422, f"provider {name!r} has no catalog")
    return {"provider": name, "requested_at": provider_keys.request_catalog(name)}


class ModelIn(BaseModel):
    provider: str
    upstream: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=100)


def _save_models(models: dict[str, Any]) -> None:
    path = extra_models_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(models, indent=2, sort_keys=True))
    tmp.replace(path)


@router.post("/api/models", status_code=201)
def add_model(body: ModelIn) -> dict[str, Any]:
    """Add one of a provider's catalog models, with the catalog's prices (the lab prices
    every call with them). Agents can be given it from the next run on."""
    provider = _provider(body.provider)
    entry = next((m for m in (provider_keys.read_catalog(body.provider) or {}).get("models", [])
                  if m["id"] == body.upstream), None)  # fmt: skip
    if not provider.catalog_url or entry is None:
        raise HTTPException(422, "not in the provider's catalog (refresh it, or check the id)")
    name = (body.name or f"{body.provider}/{body.upstream}").lower()
    if not MODEL_NAME.match(name):
        raise HTTPException(422, "a model name is lowercase letters, digits and . _ : / -")
    config = load_providers()
    if name in config.models:
        raise HTTPException(409, f"there is already a model {name!r}")
    model = {
        "provider": body.provider, "upstream": body.upstream,
        "price_in_per_m": entry["price_in_per_m"], "price_out_per_m": entry["price_out_per_m"],
        "price_in_cached_per_m": min(entry["price_in_cached_per_m"], entry["price_in_per_m"]),
        "max_output": min(entry.get("max_output") or MAX_OUTPUT_CAP, MAX_OUTPUT_CAP),
        "prices_checked": time.strftime("%Y-%m-%d", time.gmtime()) + f", {body.provider} catalog",
    }  # fmt: skip
    try:
        Model.model_validate(model)
    except ValueError as exc:
        raise HTTPException(422, f"the catalog entry is not usable: {exc}") from exc
    models = extra_models()
    models[name] = model
    _save_models(models)
    logger.info("model %s added from the %s catalog", name, body.provider)
    return {"name": name, **model}


@router.delete("/api/models/{name:path}")
def remove_model(name: str) -> dict[str, Any]:
    """Remove a model added here (models in providers.yaml cannot be removed here). Runs
    that used it keep its prices in their snapshot."""
    models = extra_models()
    if name not in models:
        raise HTTPException(404, f"{name!r} was not added here")
    del models[name]
    _save_models(models)
    return {"removed": name}
