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
            body = r.json()
            if provider.balance_format == "openrouter":  # {"data": {total_credits, total_usage}}
                d = body["data"]
                total = float(d["total_credits"]) - float(d["total_usage"])
                status["balance"] = {"currency": "USD", "total": round(total, 6)}
            else:  # DeepSeek: {"balance_infos": [{currency, total_balance}]}
                infos = body.get("balance_infos") or []
                usd = next(
                    (b for b in infos if b.get("currency") == "USD"), infos[0] if infos else None
                )
                if usd:
                    status["balance"] = {"currency": usd.get("currency"),
                                         "total": float(usd.get("total_balance"))}  # fmt: skip
        except (ValueError, TypeError, AttributeError, KeyError):
            status["balance_error"] = "unexpected balance format"
    return status


def fetch_catalog(http: httpx.Client, name: str, provider) -> dict[str, Any]:
    """The provider's public model list (OpenRouter format), only models that can call
    tools (the agent needs them), with prices per million tokens."""
    r = http.get(provider.catalog_url, timeout=30)
    r.raise_for_status()
    models = []
    for m in r.json().get("data") or []:
        try:
            params = m.get("supported_parameters") or []
            if "tools" not in params:
                continue
            pricing = m.get("pricing") or {}
            prompt = float(pricing.get("prompt") or 0) * 1e6
            completion = float(pricing.get("completion") or 0) * 1e6
            cached = pricing.get("input_cache_read")
            top = m.get("top_provider") or {}
            models.append({
                "id": m["id"], "name": m.get("name") or m["id"],
                "price_in_per_m": round(prompt, 6), "price_out_per_m": round(completion, 6),
                "price_in_cached_per_m": round(float(cached) * 1e6 if cached else prompt, 6),
                "context_length": m.get("context_length"),
                "max_output": top.get("max_completion_tokens"),
                "reasoning": "reasoning" in params,
            })  # fmt: skip
        except (KeyError, TypeError, ValueError):
            continue
    catalog = {"fetched_at": time.time(), "models": models}
    provider_keys.write_catalog(name, catalog)
    return catalog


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
                for name in provider_keys.pending_catalogs():
                    provider_keys.clear_catalog_request(name)
                    provider = config.providers.get(name)
                    if provider is not None and provider.catalog_url:
                        try:
                            fetch_catalog(http, name, provider)
                        except (httpx.HTTPError, ValueError):
                            logger.exception("fetching the %s catalog failed", name)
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
