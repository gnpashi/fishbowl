"""The gateway's provider monitor: checks keys and reads balances, for the admin service.

Runs in a thread of the gateway (the only service that can reach providers). Every few
seconds it looks for check requests (written by the Admin API's "Test" button); every
CHECK_EVERY_S it checks every real provider that has a key. Results go to the data disk
(lab.provider_keys): never the key, only whether it worked and the balance.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import httpx

from lab import provider_keys
from lab.gateway.config import ProvidersConfig

logger = logging.getLogger("fishbowl.gateway.monitor")

CHECK_EVERY_S = 600
POLL_S = 3


def check(http: httpx.Client, name: str, provider, key: str | None = None) -> dict[str, Any]:
    """Check one provider's key and read its balance (DeepSeek's format), if it has a
    balance endpoint; otherwise list its models."""
    key = key if key is not None else provider_keys.provider_key(name, provider.key_env)
    status: dict[str, Any] = {"checked_at": time.time(), "key_source": _source(name, provider)}
    if not key:
        return {**status, "ok": False, "error": "no key"}
    url = provider.balance_url or provider.base_url.rstrip("/") + "/models"
    try:
        r = http.get(url, headers={"Authorization": f"Bearer {key}"}, timeout=20)
    except httpx.HTTPError as exc:
        return {**status, "ok": False, "error": f"{type(exc).__name__} contacting {name}"}
    status["http_status"] = r.status_code
    if r.status_code != 200:
        return {**status, "ok": False,
                "error": "the provider refused the key" if r.status_code in (401, 403)
                else f"HTTP {r.status_code}"}  # fmt: skip
    status["ok"] = True
    if provider.balance_url:
        try:
            infos = r.json().get("balance_infos") or []
            usd = next(
                (b for b in infos if b.get("currency") == "USD"), infos[0] if infos else None
            )
            if usd:
                status["balance"] = {"currency": usd.get("currency"),
                                     "total": float(usd.get("total_balance"))}  # fmt: skip
        except (ValueError, TypeError, AttributeError):
            status["balance_error"] = "unexpected balance format"
    return status


def _source(name: str, provider) -> str:
    if provider_keys.key_info(name):
        return "ui"
    import os

    return "env" if provider.key_env and os.environ.get(provider.key_env) else "none"


def run_check(http: httpx.Client, config: ProvidersConfig, name: str) -> dict[str, Any]:
    status = check(http, name, config.providers[name])
    provider_keys.write_status(name, status)
    if "balance" in status:
        provider_keys.append_balance(name, {"at": status["checked_at"], **status["balance"]})
    return status


def start(http: httpx.Client, config: ProvidersConfig, stop: threading.Event) -> threading.Thread:
    real = [n for n, p in config.providers.items() if p.kind == "openai"]

    def loop() -> None:
        last: dict[str, float] = {}
        while not stop.is_set():
            try:
                wanted = set(provider_keys.pending_checks()) & set(real)
                for name in real:
                    if time.time() - last.get(
                        name, 0
                    ) >= CHECK_EVERY_S and provider_keys.provider_key(
                        name, config.providers[name].key_env
                    ):
                        wanted.add(name)
                for name in sorted(wanted):
                    provider_keys.clear_check(name)
                    run_check(http, config, name)
                    last[name] = time.time()
                for name in set(provider_keys.pending_checks()) - set(real):
                    provider_keys.clear_check(name)  # e.g. the mock: nothing to check
            except Exception:  # never let the monitor take the gateway down
                logger.exception("provider monitor failed")
            stop.wait(POLL_S)

    thread = threading.Thread(target=loop, name="provider-monitor", daemon=True)
    thread.start()
    return thread
