"""OpenRouter: its balance format, its model catalog, and models added from the UI
(priced from the catalog, used by the gateway without a restart, recorded in runs)."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from lab import provider_keys
from lab.gateway import monitor
from lab.gateway.config import extra_models, extra_models_path, load_providers

SECRET = "sk-or-test-0123456789abcdef"

CATALOG = {"data": [
    {"id": "qwen/qwen3-coder", "name": "Qwen3 Coder",
     "pricing": {"prompt": "0.0000002", "completion": "0.0000008", "input_cache_read": "0.00000005"},
     "context_length": 262144, "top_provider": {"max_completion_tokens": 65536},
     "supported_parameters": ["tools", "temperature", "reasoning"]},
    {"id": "meta/llama-chat", "name": "Llama Chat",  # no tools: the agent cannot use it
     "pricing": {"prompt": "0.0000001", "completion": "0.0000001"},
     "supported_parameters": ["temperature"]},
    {"id": "cheap/tiny", "name": "Tiny", "pricing": {"prompt": "0", "completion": "0.0000001"},
     "supported_parameters": ["tools"]},
    {"name": "broken: no id", "supported_parameters": ["tools"]},
]}  # fmt: skip


@pytest.fixture(autouse=True)
def secrets_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path / "secrets"


@pytest.fixture
def admin(db_file):
    from lab.admin.app import app as admin_app

    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        yield client


def fetched():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=CATALOG)))
    return monitor.fetch_catalog(http, "openrouter", load_providers().providers["openrouter"])


def test_openrouter_balance():
    provider_keys.set_key("openrouter", SECRET)

    def handler(request):
        assert request.url.path == "/api/v1/credits"
        return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 2.25}})

    config = load_providers()
    status = monitor.run_check(httpx.Client(transport=httpx.MockTransport(handler)), config,
                               "openrouter")  # fmt: skip
    assert status["ok"] and status["balance"] == {"currency": "USD", "total": 7.75}


def test_catalog_keeps_tool_models_with_prices_per_million():
    models = {m["id"]: m for m in fetched()["models"]}
    assert set(models) == {"qwen/qwen3-coder", "cheap/tiny"}
    qwen = models["qwen/qwen3-coder"]
    assert qwen["price_in_per_m"] == 0.2 and qwen["price_out_per_m"] == 0.8
    assert qwen["price_in_cached_per_m"] == 0.05 and qwen["reasoning"] is True
    assert models["cheap/tiny"]["price_in_cached_per_m"] == 0  # no cache price: the input one
    assert provider_keys.read_catalog("openrouter")["models"]


def test_catalog_api_search_and_refresh(admin):
    assert admin.get("/api/providers/openrouter/catalog").json()["fetched_at"] is None
    assert admin.get("/api/providers/deepseek/catalog").status_code == 422
    requested = admin.post("/api/providers/openrouter/catalog/refresh").json()
    assert provider_keys.pending_catalogs() == ["openrouter"] and requested["requested_at"]
    fetched()
    listing = admin.get("/api/providers/openrouter/catalog").json()
    assert [m["id"] for m in listing["models"]] == ["cheap/tiny", "qwen/qwen3-coder"]  # cheapest
    assert listing["total"] == 2
    found = admin.get("/api/providers/openrouter/catalog", params={"q": "QWEN coder"}).json()
    assert [m["id"] for m in found["models"]] == ["qwen/qwen3-coder"]


def test_add_and_remove_a_model(admin):
    fetched()
    assert admin.post("/api/models", json={"provider": "openrouter", "upstream": "no/such"}
                      ).status_code == 422  # fmt: skip
    r = admin.post("/api/models", json={"provider": "openrouter", "upstream": "qwen/qwen3-coder",
                                        "name": "qwen-coder"})  # fmt: skip
    assert r.status_code == 201, r.text
    added = extra_models()["qwen-coder"]
    assert added["upstream"] == "qwen/qwen3-coder" and added["price_out_per_m"] == 0.8
    assert added["max_output"] == 8192  # capped
    assert "openrouter catalog" in added["prices_checked"]
    assert load_providers().models["qwen-coder"].price_in_per_m == 0.2
    models = {m["name"]: m for m in admin.get("/api/models").json()}
    assert models["qwen-coder"]["added"] and not models["deepseek-flash"]["added"]
    listing = admin.get("/api/providers/openrouter/catalog", params={"q": "qwen"}).json()
    assert listing["models"][0]["added_as"] == "qwen-coder"
    again = {"provider": "openrouter", "upstream": "qwen/qwen3-coder", "name": "qwen-coder"}
    assert admin.post("/api/models", json=again).status_code == 409
    assert admin.post("/api/models", json={**again, "name": "deepseek-flash"}).status_code == 409
    assert admin.post("/api/models", json={**again, "name": "Bad Name!"}).status_code == 422
    default = admin.post("/api/models", json={"provider": "openrouter", "upstream": "cheap/tiny"})
    assert default.json()["name"] == "openrouter/cheap/tiny"
    assert admin.delete("/api/models/openrouter/cheap/tiny").json() == {
        "removed": "openrouter/cheap/tiny"
    }
    assert admin.delete("/api/models/deepseek-flash").status_code == 404  # providers.yaml's
    assert set(extra_models()) == {"qwen-coder"}


def test_a_bad_added_model_does_not_break_the_config():
    extra_models_path().write_text(json.dumps({"bad": {"provider": "nowhere", "upstream": "x"}}))
    assert "bad" not in load_providers().models and "deepseek-flash" in load_providers().models


def test_gateway_picks_up_an_added_model_without_restart(db_file):
    from lab.gateway.app import create_app
    from tests.unit.test_gateway import FakeDeepSeek, chat, make_agent

    provider_keys.set_key("openrouter", SECRET)
    upstream = FakeDeepSeek()
    app = create_app(transport=httpx.MockTransport(upstream), monitor_providers=False)
    headers = make_agent(db_file, allowed_models=["qwen-coder"])
    with TestClient(app) as client:
        assert chat(client, headers, model="qwen-coder").status_code != 200  # not there yet
        fetched()
        entry = next(m for m in provider_keys.read_catalog("openrouter")["models"]
                     if m["id"] == "qwen/qwen3-coder")  # fmt: skip
        extra_models_path().write_text(json.dumps({"qwen-coder": {
            "provider": "openrouter", "upstream": "qwen/qwen3-coder",
            "price_in_per_m": entry["price_in_per_m"], "price_out_per_m": entry["price_out_per_m"],
            "price_in_cached_per_m": entry["price_in_cached_per_m"], "max_output": 4096}}))  # fmt: skip
        assert chat(client, headers, model="qwen-coder").status_code == 200
    sent = upstream.requests[-1]
    assert sent["body"]["model"] == "qwen/qwen3-coder"
    assert sent["headers"]["authorization"] == f"Bearer {SECRET}"


def test_the_run_snapshot_records_added_models(db_file):
    from lab.admin.manager import Manager

    extra_models_path().write_text(json.dumps({"qwen-coder": {
        "provider": "openrouter", "upstream": "qwen/qwen3-coder", "price_in_per_m": 0.2,
        "price_out_per_m": 0.8, "price_in_cached_per_m": 0.05, "max_output": 4096}}))  # fmt: skip
    text = Manager.__new__(Manager)
    text.providers_path = None
    snapshot = text._providers_text()
    assert "added_models" in snapshot and "qwen/qwen3-coder" in snapshot
