"""End-to-end check of the gateway against a real provider.

Run inside the gateway container (it has the DB and the provider key):

    docker compose exec gateway python -m lab.tools.smoke_llm --list-upstream-models
    docker compose exec gateway python -m lab.tools.smoke_llm --model deepseek-flash

The second command creates a throwaway run with a tiny budget, sends one real
request through the gateway's own HTTP endpoint, and checks the recorded cost,
the events, and that the provider key appears nowhere in the response or events.
"""

import argparse
import json
import os
import sys
import uuid

import httpx

from lab.gateway.config import load_providers
from lab.store import connect, migrate, read_events
from lab.store.budget import allocate_run_budget, issue_credential, spend

GATEWAY_URL = os.environ.get("FISHBOWL_GATEWAY_URL", "http://127.0.0.1:8080")


def list_upstream_models(provider_name: str) -> int:
    config = load_providers()
    provider = config.providers[provider_name]
    key = os.environ.get(provider.key_env, "")
    if not key:
        print(f"FAIL  {provider.key_env} is not set in the gateway's environment (.env)")
        return 1
    response = httpx.get(
        provider.base_url.rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {key}"},
        timeout=30,
    )
    if response.status_code != 200:
        print(f"FAIL  {provider_name} /models returned HTTP {response.status_code}")
        return 1
    ids = sorted(m["id"] for m in response.json().get("data", []))
    print(f"Models offered by {provider_name}:")
    for model_id in ids:
        print(f"  {model_id}")
    configured = {
        name: m.upstream for name, m in config.models.items() if m.provider == provider_name
    }
    for name, upstream in configured.items():
        mark = "ok  " if upstream in ids else "FAIL"
        print(f"{mark}  providers.yaml: {name} -> {upstream}")
    return 0 if all(u in ids for u in configured.values()) else 1


def smoke(model: str, budget_usd: float) -> int:
    config = load_providers()
    if model not in config.models:
        print(f"FAIL  unknown model {model!r}; known: {sorted(config.models)}")
        return 1
    provider = config.providers[config.models[model].provider]
    secret = os.environ.get(provider.key_env, "") if provider.key_env else ""

    run_id = f"smoke-{uuid.uuid4().hex[:8]}"
    conn = connect()
    migrate(conn)
    allocate_run_budget(conn, experiment_id="smoke", run_id=run_id, budget_usd=budget_usd)
    token = issue_credential(
        conn,
        run_id=run_id,
        agent_id="smoke-agent",
        budget_usd=budget_usd,
        allowed_models=[model],
        max_output_tokens=64,
    )
    print(f"Run {run_id}: budget {budget_usd} USD, model {model}")

    response = httpx.post(
        f"{GATEWAY_URL}/v1/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": "Reply with exactly: fishbowl ok"}],
            "max_tokens": 16,
        },
        timeout=180,
    )
    failures = 0

    def check(ok: bool, text: str) -> None:
        nonlocal failures
        print(("ok    " if ok else "FAIL  ") + text)
        failures += 0 if ok else 1

    check(response.status_code == 200, f"gateway answered HTTP {response.status_code}")
    if response.status_code == 200:
        reply = response.json()["choices"][0]["message"]["content"]
        print(f"      model said: {reply!r}")
        print(f"      usage: {json.dumps(response.json().get('usage'))}")
    else:
        print(f"      body: {response.text[:500]}")

    events = read_events(conn, run_id=run_id, limit=100).events
    kinds = [e.type for e in events if e.source == "gateway"]
    expected = ["budget.reserved", "llm.request", "budget.settled", "llm.response"]
    check(kinds == expected, f"events {kinds}")
    settled = next((e.payload for e in events if e.type == "budget.settled"), None)
    if settled:
        print(
            f"      reserved {settled['reserved_usd']:.9f} USD,"
            f" actual {settled['actual_usd']:.9f} USD"
        )
        check(
            0 < settled["actual_usd"] <= settled["reserved_usd"], "actual cost within reservation"
        )
    s = spend(conn, run_id, "smoke-agent")
    check(s.open_reserved_nusd == 0, "no open reservations left")
    check(s.remaining_nusd >= 0, f"remaining budget {s.remaining_nusd / 1e9:.9f} USD")
    if secret:
        blob = response.text + json.dumps([e.to_dict() for e in events])
        check(secret not in blob, "provider key absent from the response and the events")
    conn.close()
    print("Smoke test passed." if failures == 0 else f"{failures} check(s) failed.")
    return 0 if failures == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--budget", type=float, default=0.01, help="USD for the throwaway run")
    parser.add_argument("--list-upstream-models", action="store_true")
    parser.add_argument("--provider", default="deepseek")
    args = parser.parse_args()
    if args.list_upstream_models:
        return list_upstream_models(args.provider)
    return smoke(args.model, args.budget)


if __name__ == "__main__":
    sys.exit(main())
