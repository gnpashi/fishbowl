import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from lab.gateway.app import create_app
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from lab.store.budget import (
    BudgetBusy,
    BudgetExceeded,
    allocate_run_budget,
    issue_credential,
    lookup_credential,
    reserve,
    revoke_credential,
    settle,
    spend,
)

SECRET = "sk-test-SECRET-do-not-leak-123"


class FakeDeepSeek:
    """Stands in for api.deepseek.com behind httpx.MockTransport."""

    def __init__(self):
        self.requests = []
        self.mode = "ok"
        self.delay = 0.0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append({"headers": dict(request.headers), "body": body})
        if self.delay:
            time.sleep(self.delay)
        if self.mode == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.mode == "500":
            return httpx.Response(500, json={"error": {"message": "boom"}})
        if self.mode == "400":
            return httpx.Response(400, json={"error": {"message": "bad request"}})
        if self.mode == "not_json":
            return httpx.Response(200, text="<html>oops</html>")
        if self.mode == "overbill":  # reports more than any request could use
            prompt, completion = 10_000_000, body["max_tokens"]
        else:  # realistic: ~4 bytes per token, at most max_tokens of output
            prompt = len(json.dumps(body["messages"]).encode()) // 4 + 1
            completion = min(200, body["max_tokens"])
        hit = prompt * 6 // 10
        usage = {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_cache_hit_tokens": hit,
            "prompt_cache_miss_tokens": prompt - hit,
        }
        reply = {
            "id": "c1",
            "object": "chat.completion",
            "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}}],
        }
        if getattr(self, "cost", None) is not None:
            usage["cost"] = self.cost  # what an OpenRouter-like provider says it charged
        if self.mode != "no_usage":
            reply["usage"] = usage
        return httpx.Response(200, json=reply)


@pytest.fixture
def upstream():
    return FakeDeepSeek()


@pytest.fixture
def gateway(db_file, upstream, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    app = create_app(providers=load_providers(), transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        yield client


def make_agent(db_file, agent="agent-a", agent_budget=1.0, run_budget=1.0, run="run-1", **kw):
    conn = connect(db_file)
    if conn.execute("SELECT 1 FROM run_budgets WHERE run_id = ?", (run,)).fetchone() is None:
        allocate_run_budget(conn, experiment_id="exp-1", run_id=run, budget_usd=run_budget)
    kw.setdefault("allowed_models", ["deepseek-flash", "mock-model"])
    token = issue_credential(conn, run_id=run, agent_id=agent, budget_usd=agent_budget, **kw)
    conn.close()
    return {"Authorization": f"Bearer {token}"}


def chat(client, headers, model="deepseek-flash", content="hello", **extra):
    body = {"model": model, "messages": [{"role": "user", "content": content}], **extra}
    return client.post("/v1/chat/completions", json=body, headers=headers)


def events(db_file, **filters):
    conn = connect(db_file)
    page = read_events(conn, limit=1000, **filters)
    conn.close()
    return page.events


def types(db_file):
    return [e.type for e in events(db_file, source="gateway")]


def agent_spend(db_file, agent="agent-a", run="run-1"):
    conn = connect(db_file)
    result = spend(conn, run, agent)
    conn.close()
    return result


# --- authentication ---------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer nope"},
        {"Authorization": "Bearer fb_wrong"},
        {"Authorization": "Basic x"},
    ],
)
def test_requests_without_a_valid_token_are_rejected(gateway, headers):
    assert chat(gateway, headers).status_code == 401
    assert gateway.get("/self", headers=headers).status_code == 401


def test_revoked_token_is_rejected(gateway, db_file):
    headers = make_agent(db_file)
    assert chat(gateway, headers, model="mock-model").status_code == 200
    conn = connect(db_file)
    revoke_credential(conn, run_id="run-1", agent_id="agent-a")
    conn.close()
    assert chat(gateway, headers, model="mock-model").status_code == 401


def test_token_is_stored_only_as_a_hash(db_file):
    headers = make_agent(db_file)
    token = headers["Authorization"].split()[1]
    raw = db_file.read_bytes()
    assert token.encode() not in raw


# --- a successful call ------------------------------------------------------


PEAK = 1762650000.0  # 01:00 UTC: inside DeepSeek's peak hours
OFF_PEAK = 1762713000.0  # 18:30 UTC


def test_successful_call_is_reserved_settled_and_logged(gateway, db_file, upstream, monkeypatch):
    monkeypatch.setattr("lab.gateway.app.wall_clock", lambda: PEAK)
    headers = make_agent(db_file)
    response = chat(gateway, headers)
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "hi"

    sent = upstream.requests[0]
    assert sent["headers"]["authorization"] == f"Bearer {SECRET}"
    upstream_name = load_providers().models["deepseek-flash"].upstream
    assert sent["body"]["model"] == upstream_name  # lab name mapped to the provider's name
    assert sent["body"]["stream"] is False

    assert types(db_file) == ["budget.reserved", "llm.request", "budget.settled", "llm.response"]
    settled = next(e for e in events(db_file) if e.type == "budget.settled").payload
    usage = next(e for e in events(db_file) if e.type == "llm.response").payload["usage"]
    m = load_providers().models["deepseek-flash"]
    expected = (
        usage["prompt_cache_miss_tokens"] * m.price_in_per_m
        + usage["prompt_cache_hit_tokens"] * m.price_in_cached_per_m
        + usage["completion_tokens"] * m.price_out_per_m
    ) / 1e6  # prices are USD per million tokens
    assert settled["actual_usd"] == pytest.approx(expected, abs=1e-9)  # rounded up to 1 nUSD
    assert settled["actual_usd"] < settled["reserved_usd"]
    request_event = next(e for e in events(db_file) if e.type == "llm.request").payload
    assert request_event["new_messages"] == [{"role": "user", "content": "hello"}]
    assert request_event["kept_messages"] == 0 and request_event["message_count"] == 1

    s = agent_spend(db_file)
    assert s.open_reserved_nusd == 0
    remaining = float(response.headers["x-remaining-usd"])
    assert remaining == pytest.approx(s.remaining_nusd / 1e9)


def test_lab_model_name_is_mapped_to_upstream(db_file, upstream, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    config = load_providers()
    config.models["deepseek-flash"].upstream = "provider-side-name"
    with TestClient(create_app(providers=config, transport=httpx.MockTransport(upstream))) as c:
        assert chat(c, make_agent(db_file)).status_code == 200
    assert upstream.requests[0]["body"]["model"] == "provider-side-name"


def test_max_tokens_is_capped(gateway, db_file, upstream):
    headers = make_agent(db_file, max_output_tokens=300)
    chat(gateway, headers, max_tokens=100_000)
    chat(gateway, headers, max_completion_tokens=50)
    chat(gateway, headers)  # none requested: the gateway still sets one
    sent = [r["body"] for r in upstream.requests]
    assert [b["max_tokens"] for b in sent] == [300, 50, 300]
    assert all("max_completion_tokens" not in b for b in sent)


def test_mock_provider_needs_no_network(gateway, db_file, upstream):
    headers = make_agent(db_file)
    response = chat(gateway, headers, model="mock-model", content="ping")
    assert response.status_code == 200
    assert "ping" in response.json()["choices"][0]["message"]["content"]
    assert upstream.requests == []


def test_models_and_self(gateway, db_file):
    headers = make_agent(db_file, allowed_models=["mock-model"], agent_budget=0.5)
    assert [m["id"] for m in gateway.get("/v1/models", headers=headers).json()["data"]] == [
        "mock-model"
    ]
    me = gateway.get("/self", headers=headers).json()
    assert me["agent_id"] == "agent-a"
    assert me["budget"]["budget_usd"] == 0.5


# --- rejections -------------------------------------------------------------


def test_model_not_allowed(gateway, db_file, upstream):
    headers = make_agent(db_file, allowed_models=["mock-model"])
    assert chat(gateway, headers, model="deepseek-flash").status_code == 403
    assert chat(gateway, headers, model="gpt-9").status_code == 403
    assert upstream.requests == []
    rejected = [e.payload["reason"] for e in events(db_file, type="llm.rejected")]
    assert rejected == ["model_not_allowed", "model_not_allowed"]


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"stream": True}, "streaming"),
        ({"n": 2}, "n=1"),
        ({"max_tokens": -5}, "positive integer"),
    ],
)
def test_invalid_requests(gateway, db_file, upstream, extra, reason):
    headers = make_agent(db_file)
    response = chat(gateway, headers, **extra)
    assert response.status_code == 400
    assert reason in response.json()["error"]["message"]
    assert upstream.requests == []


def test_not_json_and_empty_messages(gateway, db_file):
    headers = make_agent(db_file)
    assert gateway.post("/v1/chat/completions", content=b"{", headers=headers).status_code == 400
    body = {"model": "mock-model", "messages": []}
    assert gateway.post("/v1/chat/completions", json=body, headers=headers).status_code == 400


def test_missing_provider_key(db_file, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    app = create_app(providers=load_providers(), transport=httpx.MockTransport(FakeDeepSeek()))
    with TestClient(app) as client:
        headers = make_agent(db_file)
        assert chat(client, headers).status_code == 503
    assert agent_spend(db_file).committed_nusd == 0


def test_agent_budget_exhausted(gateway, db_file, upstream):
    # Enough for a few small calls, not for an 8192-token reservation.
    headers = make_agent(db_file, agent_budget=0.0003)
    ok = sum(chat(gateway, headers, max_tokens=100).status_code == 200 for _ in range(10))
    assert 1 <= ok < 10
    response = chat(gateway, headers, max_tokens=100)
    assert response.status_code == 402
    assert response.json()["error"]["code"] == "budget"
    assert agent_spend(db_file).remaining_nusd >= 0
    assert len(upstream.requests) == ok  # rejected calls never reach the provider


def test_run_budget_is_shared_by_agents(gateway, db_file):
    a = make_agent(db_file, agent="a", agent_budget=1.0, run_budget=0.0005)
    b = make_agent(db_file, agent="b", agent_budget=1.0)
    statuses = [chat(gateway, h, max_tokens=100).status_code for _ in range(10) for h in (a, b)]
    assert 402 in statuses
    rejection = next(e for e in events(db_file, type="llm.rejected"))
    assert rejection.payload["scope"] == "run"
    conn = connect(db_file)
    assert spend(conn, "run-1").remaining_nusd >= 0
    conn.close()


def test_rate_limit(gateway, db_file):
    headers = make_agent(db_file, rate_per_min=3)
    statuses = [chat(gateway, headers, model="mock-model").status_code for _ in range(5)]
    assert statuses == [200, 200, 200, 429, 429]


# --- provider failures ------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "status", "charged_full"),
    [
        ("500", 502, True),
        ("timeout", 502, True),
        ("not_json", 502, True),
        ("400", 400, False),
    ],
)
def test_provider_failures(gateway, db_file, upstream, mode, status, charged_full):
    headers = make_agent(db_file)
    upstream.mode = mode
    response = chat(gateway, headers)
    assert response.status_code == status
    error = next(e for e in events(db_file) if e.type == "llm.error").payload
    reserved = next(e for e in events(db_file) if e.type == "budget.reserved").payload
    s = agent_spend(db_file)
    assert s.open_reserved_nusd == 0
    if charged_full:
        assert error["assumed_charged"] is True
        assert s.settled_nusd / 1e9 == pytest.approx(reserved["reserved_usd"])
    else:
        assert s.settled_nusd == 0


def test_overbilling_is_recorded_and_blocks_further_calls(gateway, db_file, upstream):
    """If a provider ever bills more than the reservation, the money is real: record it
    as an overrun, and the agent's next calls are refused because its balance is gone."""
    headers = make_agent(db_file, agent_budget=0.01)
    upstream.mode = "overbill"
    assert chat(gateway, headers, max_tokens=100).status_code == 200
    settled = next(e for e in events(db_file) if e.type == "budget.settled").payload
    assert settled["overrun"] is True
    assert settled["actual_usd"] > settled["reserved_usd"]
    assert agent_spend(db_file).remaining_nusd < 0
    upstream.mode = "ok"
    assert chat(gateway, headers, max_tokens=100).status_code == 402


def test_missing_usage_is_charged_in_full(gateway, db_file, upstream):
    headers = make_agent(db_file)
    upstream.mode = "no_usage"
    assert chat(gateway, headers).status_code == 200
    response_event = next(e for e in events(db_file) if e.type == "llm.response").payload
    reserved = next(e for e in events(db_file) if e.type == "budget.reserved").payload
    assert response_event["usage_known"] is False
    assert response_event["actual_usd"] == reserved["reserved_usd"]


def test_api_key_never_leaks(gateway, db_file, upstream):
    headers = make_agent(db_file)
    seen = []
    for mode in ("ok", "500", "400", "timeout", "not_json", "no_usage"):
        upstream.mode = mode
        seen.append(chat(gateway, headers).text)
    seen.append(gateway.get("/self", headers=headers).text)
    seen.append(gateway.get("/v1/models", headers=headers).text)
    for text in seen:
        assert SECRET not in text
    for event in events(db_file):
        assert SECRET not in json.dumps(event.to_dict())
    assert SECRET.encode() not in db_file.read_bytes()


# --- concurrency ------------------------------------------------------------


def test_concurrent_calls_never_overspend(gateway, db_file, upstream):
    """Many parallel calls against a small budget: committed spend stays within it."""
    upstream.delay = 0.05  # keep calls in flight at the same time
    headers = make_agent(db_file, agent_budget=0.002, run_budget=0.002, rate_per_min=1000)
    statuses, lock = [], threading.Lock()

    def worker():
        # One client per thread, sharing the app started by the `gateway` fixture
        # (no `with`: entering it would rerun startup/shutdown under the others).
        client = TestClient(gateway.app)
        for _ in range(5):
            code = chat(client, headers, max_tokens=1000).status_code
            with lock:
                statuses.append(code)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 429: the budget is held by calls in flight (wait); 402: it is spent.
    assert set(statuses) <= {200, 402, 429}
    assert 200 in statuses and set(statuses) & {402, 429}  # some were held back
    s = agent_spend(db_file)
    assert s.open_reserved_nusd == 0
    assert s.committed_nusd <= s.budget_nusd


def test_store_level_reservations_are_serialized(db_file):
    """Direct reserve() from many threads: never more reserved than the budget."""
    conn = connect(db_file)
    allocate_run_budget(conn, experiment_id="e", run_id="r", budget_usd=1)
    token = issue_credential(
        conn, run_id="r", agent_id="a", budget_usd=0.001, allowed_models=["m"], rate_per_min=10**6
    )
    cred = lookup_credential(conn, token)
    conn.close()
    amount = 30_000  # nUSD; budget 1,000,000 nUSD -> at most 33 reservations
    granted, refused, lock = [], [], threading.Lock()

    def worker():
        c = connect(db_file)
        for _ in range(10):
            try:
                rid = reserve(c, cred, request_id="x", amount_nusd=amount, event_payload={})
                with lock:
                    granted.append(rid)
            except (BudgetExceeded, BudgetBusy):  # nothing settles here: busy, not spent
                with lock:
                    refused.append(1)
        c.close()

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(granted) == 1_000_000 // amount == 33
    assert len(refused) == 100 - 33

    c = connect(db_file)
    for rid in granted[:5]:  # settling for less frees budget for new reservations
        settle(
            c,
            cred,
            reservation_id=rid,
            request_id="x",
            amount_nusd=0,
            event_type="llm.response",
            event_payload={},
        )
    assert spend(c, "r", "a").remaining_nusd == 1_000_000 - 28 * amount
    c.close()


def test_rate_limit_says_when_to_retry(gateway, db_file, monkeypatch):
    """The first run of milestone A crashed: the agent guessed how long to wait for a
    rate limit, gave up after a minute and lost its memory on restart. The gateway now
    says exactly how long to wait."""
    import lab.store.budget as budget_module

    now = [1_700_000_000.0]
    monkeypatch.setattr(budget_module.time, "time", lambda: now[0])
    headers = make_agent(db_file, rate_per_min=2)
    assert chat(gateway, headers, model="mock-model").status_code == 200  # t = 0
    now[0] += 20
    assert chat(gateway, headers, model="mock-model").status_code == 200  # t = 20
    now[0] += 5
    refused = chat(gateway, headers, model="mock-model")  # t = 25: two calls in the window
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "35"  # the t = 0 call leaves the window at 60
    rejection = [e for e in events(db_file) if e.type == "llm.rejected"][-1]
    assert rejection.payload["retry_after_s"] == 35
    now[0] += 35
    assert chat(gateway, headers, model="mock-model").status_code == 200


@pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/redoc"])
def test_no_api_map_for_agents(gateway, path):
    assert gateway.get(path).status_code == 404


def test_off_peak_calls_settle_at_off_peak_prices(gateway, db_file, monkeypatch):
    monkeypatch.setattr("lab.gateway.app.wall_clock", lambda: OFF_PEAK)
    headers = make_agent(db_file)
    assert chat(gateway, headers).status_code == 200
    response = next(e for e in events(db_file) if e.type == "llm.response").payload
    assert response["price_period"] == "off_peak"
    usage = response["usage"]
    m = load_providers().models["deepseek-flash"].off_peak
    expected = (
        usage["prompt_cache_miss_tokens"] * m.price_in_per_m
        + usage["prompt_cache_hit_tokens"] * m.price_in_cached_per_m
        + usage["completion_tokens"] * m.price_out_per_m
    ) / 1e6
    assert response["actual_usd"] == pytest.approx(expected, abs=1e-9)
    reserved = next(e for e in events(db_file) if e.type == "budget.reserved").payload
    assert reserved["reserved_usd"] > 2 * response["actual_usd"]  # still reserved at peak


def test_the_gateway_allows_many_concurrent_model_calls(db_file, monkeypatch):
    """The default of 40 worker threads would queue 100 agents' calls."""
    import anyio.to_thread

    from lab.gateway.app import DEFAULT_THREADS, create_app

    def limit(env=None):
        if env:
            monkeypatch.setenv("FISHBOWL_GATEWAY_THREADS", env)
        else:
            monkeypatch.delenv("FISHBOWL_GATEWAY_THREADS", raising=False)
        app = create_app(providers=load_providers(), monitor_providers=False)
        with TestClient(app) as client:
            tokens = client.portal.call(
                lambda: anyio.to_thread.current_default_thread_limiter().total_tokens
            )
            return tokens, app.state.threads

    assert limit() == (DEFAULT_THREADS, DEFAULT_THREADS) and DEFAULT_THREADS > 40
    assert limit("250") == (250, 250)


def test_the_busy_mock_asks_for_a_tool_call_every_turn(monkeypatch):
    from lab.gateway.providers import BUSY_COMMAND, _mock_completion

    tools = [{"type": "function", "function": {"name": "bash"}}]
    busy = _mock_completion({"model": "mock-busy", "messages": [{"role": "user", "content": "x"}],
                             "tools": tools, "max_tokens": 5})  # fmt: skip
    message = busy.body["choices"][0]["message"]
    call = message["tool_calls"][0]["function"]
    assert call["name"] == "bash" and json.loads(call["arguments"]) == {"command": BUSY_COMMAND}
    assert busy.body["choices"][0]["finish_reason"] == "tool_calls"
    plain = _mock_completion({"model": "mock", "messages": [{"role": "user", "content": "hi"}],
                              "tools": tools, "max_tokens": 5})  # fmt: skip
    assert plain.body["choices"][0]["message"]["content"].startswith("mock reply")
    monkeypatch.setenv("FISHBOWL_MOCK_LATENCY_S", "0.2")
    slow = _mock_completion({"model": "mock", "messages": [], "max_tokens": 1})
    assert slow.latency_ms == 200


def test_a_shared_budget_held_by_calls_in_flight_says_wait_not_exhausted(gateway, db_file):
    """Each call is reserved at its worst case. When a shared budget is held by other
    calls in flight, a call that would fit once they settle is told to wait (429), not
    that the budget is spent (402, which ends an agent); only real spending ends it."""
    a = make_agent(db_file, "agent-a", agent_budget=1.0, run_budget=0.004, rate_per_min=100)
    b = make_agent(db_file, "agent-b", agent_budget=1.0, run_budget=0.004, rate_per_min=100)
    conn = connect(db_file)
    cred_a = lookup_credential(conn, a["Authorization"].split()[1])
    held = reserve(conn, cred_a, request_id="in-flight", amount_nusd=3_000_000, event_payload={})
    conn.close()

    busy = chat(gateway, b, max_tokens=1000)
    assert busy.status_code == 429 and int(busy.headers["Retry-After"]) >= 1
    assert "busy" in busy.json()["error"]["message"]
    rejected = [e for e in events(db_file, type="llm.rejected") if e.agent_id == "agent-b"]
    assert rejected[-1].payload["reason"] == "budget_busy"

    conn = connect(db_file)  # agent-a's call ends, costing little: room again
    settle(conn, cred_a, reservation_id=held, request_id="in-flight", amount_nusd=100_000,
           event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    assert chat(gateway, b, max_tokens=1000).status_code == 200

    conn = connect(db_file)  # really spent: no waiting would help
    held = reserve(conn, cred_a, request_id="big", amount_nusd=3_000_000, event_payload={})
    settle(conn, cred_a, reservation_id=held, request_id="big", amount_nusd=3_000_000,
           event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    assert chat(gateway, b, max_tokens=1000).status_code == 402


def test_a_growing_conversation_is_reserved_from_the_previous_calls_real_size(gateway, db_file):
    """The bytes bound is about four times the real prompt and grows with it. Once an
    agent's previous call was answered, its prompt's real token count plus the bytes of
    what is new bound the next prompt: a much smaller reservation, still an upper bound."""
    headers = make_agent(db_file, rate_per_min=100)
    history = [{"role": "user", "content": "x " * 4000}]
    assert chat(gateway, headers, max_tokens=100, content=history[0]["content"]).status_code == 200
    body = {"model": "deepseek-flash", "max_tokens": 100,
            "messages": history + [{"role": "assistant", "content": "hi"},
                                   {"role": "user", "content": "go on"}]}  # fmt: skip
    assert gateway.post("/v1/chat/completions", json=body, headers=headers).status_code == 200
    first, second = [e.payload for e in events(db_file, type="llm.request")]
    assert first["input_bound"] == "bytes" and second["input_bound"] == "previous_call"
    assert second["input_tokens_upper_bound"] < first["input_tokens_upper_bound"] // 2
    responses = [e.payload for e in events(db_file, type="llm.response")]
    assert responses[1]["usage"]["prompt_tokens"] <= second["input_tokens_upper_bound"]

    # Another conversation (not a continuation of the last one): the bytes bound again.
    other = {"model": "deepseek-flash", "max_tokens": 100,
             "messages": [{"role": "user", "content": "y " * 4000}, {"role": "user", "content": "z"}]}  # fmt: skip
    assert gateway.post("/v1/chat/completions", json=other, headers=headers).status_code == 200
    assert events(db_file, type="llm.request")[-1].payload["input_bound"] == "bytes"


def test_the_last_call_is_cut_to_fit_what_is_left(gateway, db_file, upstream):
    """When a call's worst case does not fit in what is left, it is asked for fewer output
    tokens so that it does (down to 1024); below that it is refused, as before."""
    headers = make_agent(db_file, agent_budget=0.004, run_budget=1.0, rate_per_min=100)
    response = chat(gateway, headers, max_tokens=4096)
    assert response.status_code == 200
    request = events(db_file, type="llm.request")[-1].payload
    assert request["max_tokens_cut_from"] == 4096 and 1024 <= request["max_tokens"] < 4096
    assert upstream.requests[-1]["body"]["max_tokens"] == request["max_tokens"]
    s = agent_spend(db_file)
    assert s.committed_nusd <= s.budget_nusd

    poor = make_agent(db_file, "agent-poor", agent_budget=0.001, run_budget=1.0, rate_per_min=100)
    assert chat(gateway, poor, max_tokens=4096).status_code == 402  # not even 1024 tokens fit


def test_the_bound_never_trusts_a_different_prompt_shape():
    from lab.gateway.pricing import input_tokens_bound, input_tokens_upper_bound, prompt_shape
    from lab.store.conversation import message_hash

    messages = [{"role": "user", "content": "a" * 1000}]
    body = {"model": "m", "messages": messages + [{"role": "user", "content": "b"}]}
    previous = {"hashes": [message_hash(m) for m in messages], "prompt_tokens": 260,
                "shape": prompt_shape({"model": "m"})}  # fmt: skip
    bound, basis = input_tokens_bound(body, previous)
    assert basis == "previous_call" and bound < input_tokens_upper_bound(body)
    with_tools = {**body, "tools": [{"type": "function", "function": {"name": "bash"}}]}
    assert input_tokens_bound(with_tools, previous)[1] == "bytes"  # tools add to the prompt
    trimmed = {"model": "m", "messages": [{"role": "user", "content": "c"}, *body["messages"]]}
    assert input_tokens_bound(trimmed, previous)[1] == "bytes"  # not a continuation
    assert input_tokens_bound(body, None)[1] == "bytes"


@pytest.mark.parametrize("reported, source", [(0.00002, "provider"), ("cheap", "tokens"),
                                              (-1, "tokens"), (None, "tokens")])  # fmt: skip
def test_a_provider_that_reports_its_charge_is_settled_at_it(db_file, upstream, monkeypatch,
                                                             reported, source):  # fmt: skip
    """With cost_in_usage the provider's own usage.cost is what a call costs (OpenRouter
    charged a quarter of what the lab's token prices recorded); without a usable one, the
    token prices as before."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    config = load_providers()
    config.providers["deepseek"].cost_in_usage = True
    upstream.cost = reported
    app = create_app(providers=config, transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        headers = make_agent(db_file)
        assert chat(client, headers, max_tokens=100).status_code == 200
    response = events(db_file, type="llm.response")[-1].payload
    settled = events(db_file, type="budget.settled")[-1].payload
    assert response["cost_source"] == source
    if source == "provider":
        assert settled["actual_usd"] == pytest.approx(0.00002)
        assert response["tokens_usd"] > settled["actual_usd"]  # the token prices, kept
    else:
        assert "tokens_usd" not in response and settled["actual_usd"] > 0.00002


def test_an_agents_model_calls_are_limited_by_the_gateway(gateway, db_file):
    """max_calls is enforced where the agent cannot reach: its own loop's max_steps is
    not, and agents have tried the gateway's address from the shell."""
    headers = make_agent(db_file, max_calls=2, rate_per_min=100)
    first = chat(gateway, headers, max_tokens=50)
    assert first.status_code == 200 and first.headers["x-remaining-calls"] == "1"
    assert chat(gateway, headers, max_tokens=50).headers["x-remaining-calls"] == "0"
    refused = chat(gateway, headers, max_tokens=50)
    assert refused.status_code == 402 and "calls exhausted" in refused.json()["error"]["message"]
    rejected = [e.payload for e in events(db_file, type="llm.rejected")][-1]
    assert rejected["reason"] == "calls" and rejected["max_calls"] == 2
    assert "x-remaining-calls" not in chat(gateway, make_agent(db_file, "agent-free")).headers


def test_a_pool_of_calls_is_shared_by_its_members(gateway, db_file):
    from lab.store.budget import allocate_pool

    a = make_agent(db_file, "agent-a", rate_per_min=100)
    b = make_agent(db_file, "agent-b", rate_per_min=100)
    conn = connect(db_file)
    allocate_pool(conn, experiment_id="exp-1", run_id="run-1", pool="purse", budget_usd=1.0,
                  members=["agent-a", "agent-b"], max_calls=3)  # fmt: skip
    conn.close()
    assert [chat(gateway, h, max_tokens=50).status_code for h in (a, b, a)] == [200] * 3
    assert chat(gateway, b, max_tokens=50).status_code == 402  # the pool's 3 are used
    assert chat(gateway, a, max_tokens=50).status_code == 402
    rejected = [e.payload for e in events(db_file, type="llm.rejected")][-1]
    assert rejected["reason"] == "calls" and rejected["scope"] == "pool:purse"
