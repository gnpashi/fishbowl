"""API keys set from the UI and the provider monitor (keys, balances): the key reaches
the gateway, is never returned or recorded, and the balance is compared with the lab's
recorded spending."""

import json
import os
import stat

import httpx
import pytest
from fastapi.testclient import TestClient

from lab import provider_keys
from lab.gateway import monitor
from lab.gateway.config import load_providers

SECRET = "sk-test-0123456789abcdef"


@pytest.fixture(autouse=True)
def secrets_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return tmp_path / "secrets"


@pytest.fixture
def admin(db_file):
    from lab.admin.app import app as admin_app

    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        yield client


def test_key_is_kept_private_and_never_returned(admin, secrets_dir):
    response = admin.put("/api/providers/deepseek/key", json={"key": SECRET})
    assert response.status_code == 200
    assert SECRET not in response.text and response.json()["hint"] == "…cdef"
    key_file = secrets_dir / "deepseek.key"
    assert key_file.read_text() == SECRET
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
    listing = admin.get("/api/providers")
    assert SECRET not in listing.text
    deepseek = next(p for p in listing.json() if p["name"] == "deepseek")
    assert deepseek["ui_key"]["hint"] == "…cdef"
    assert (secrets_dir / "check-deepseek").exists()  # the gateway is asked to check it
    assert provider_keys.provider_key("deepseek", "DEEPSEEK_API_KEY") == SECRET
    assert admin.delete("/api/providers/deepseek/key").json()["removed"] is True
    assert provider_keys.provider_key("deepseek", "DEEPSEEK_API_KEY") == ""


def test_key_validation(admin):
    assert admin.put("/api/providers/deepseek/key", json={"key": "short"}).status_code == 422
    assert (
        admin.put("/api/providers/deepseek/key", json={"key": "has a space in it"}).status_code
        == 422
    )
    assert admin.put("/api/providers/mock/key", json={"key": SECRET}).status_code == 422
    assert admin.put("/api/providers/nope/key", json={"key": SECRET}).status_code == 404
    assert admin.put("/api/providers/deepseek/key", json={"key": SECRET},
                     headers={"X-Fishbowl-Request": ""}).status_code == 403  # fmt: skip


def test_ui_key_wins_over_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env-0000")
    assert provider_keys.provider_key("deepseek", "DEEPSEEK_API_KEY") == "sk-from-env-0000"
    provider_keys.set_key("deepseek", SECRET)
    assert provider_keys.provider_key("deepseek", "DEEPSEEK_API_KEY") == SECRET


def test_gateway_uses_the_ui_key(db_file):
    """A key set in the UI is what the gateway sends upstream."""
    from lab.gateway.app import create_app
    from tests.unit.test_gateway import FakeDeepSeek, chat, make_agent

    provider_keys.set_key("deepseek", SECRET)
    upstream = FakeDeepSeek()
    app = create_app(providers=load_providers(), transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        assert chat(client, make_agent(db_file)).status_code == 200
    assert upstream.requests[0]["headers"]["authorization"] == f"Bearer {SECRET}"


def balance_transport(total, status=200):
    def handler(request):
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        if status != 200:
            return httpx.Response(status, json={"error": "no"})
        return httpx.Response(200, json={"is_available": True, "balance_infos": [
            {"currency": "USD", "total_balance": str(total), "granted_balance": "0",
             "topped_up_balance": str(total)}]})  # fmt: skip

    return httpx.MockTransport(handler)


def test_monitor_checks_and_reads_the_balance(secrets_dir):
    config = load_providers()
    provider_keys.set_key("deepseek", SECRET)
    status = monitor.run_check(httpx.Client(transport=balance_transport(9.5)), config, "deepseek")
    assert status["ok"] and status["balance"] == {"currency": "USD", "total": 9.5}
    assert status["key_source"] == "ui"
    assert provider_keys.read_status("deepseek")["balance"]["total"] == 9.5
    assert provider_keys.balance_history("deepseek")[0]["total"] == 9.5
    refused = monitor.run_check(
        httpx.Client(transport=balance_transport(0, 401)), config, "deepseek"
    )
    assert refused["ok"] is False and "refused" in refused["error"]
    assert (
        SECRET not in json.dumps(refused)
        and SECRET not in (secrets_dir / "status-deepseek.json").read_text()
    )


def test_spending_reconciliation(admin, db_file):
    """Provider balance change vs. the lab's recorded cost of that provider's calls."""
    import time

    from lab.store import connect
    from lab.store.budget import (
        allocate_run_budget,
        issue_credential,
        lookup_credential,
        reserve,  # fmt: skip
        settle,
        usd_to_nusd,
    )

    now = time.time()
    provider_keys.append_balance("deepseek", {"at": now - 3600, "currency": "USD", "total": 10.0})
    conn = connect(db_file)
    allocate_run_budget(conn, experiment_id="e", run_id="r", budget_usd=10.0)
    for agent, model, cost in (("a", "deepseek-flash", 0.25), ("b", "mock-model", 5.0)):
        token = issue_credential(conn, run_id="r", agent_id=agent, budget_usd=6.0,
                                 allowed_models=[model])  # fmt: skip
        cred = lookup_credential(conn, token)
        rid = reserve(conn, cred, request_id=agent, amount_nusd=usd_to_nusd(cost),
                      event_payload={})  # fmt: skip
        settle(conn, cred, reservation_id=rid, request_id=agent, amount_nusd=usd_to_nusd(cost),
               event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    provider_keys.append_balance(
        "deepseek", {"at": time.time() + 1, "currency": "USD", "total": 9.8}
    )
    deepseek = next(p for p in admin.get("/api/providers").json() if p["name"] == "deepseek")
    s = deepseek["spending_24h"]
    assert s["provider_spent"] == pytest.approx(0.2) and s["lab_recorded"] == pytest.approx(0.25)
    assert s["topped_up"] is False
