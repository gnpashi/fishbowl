"""Pure helpers of the minimal agent (agent/fishbowl_agent.py)."""

import importlib.util
import json
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2] / "agent" / "fishbowl_agent.py"
spec = importlib.util.spec_from_file_location("fishbowl_agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def group(i, size=1000):
    return [
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "r" * size,
            "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "bash"}}],
        },
        {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size},
    ]


def test_trim_keeps_head_and_whole_groups():
    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "goal"}]
    messages = head + [m for i in range(10) for m in group(i)]
    trimmed = agent.trim_history(messages, max_chars=6000)
    assert trimmed[:2] == head
    assert "removed" in trimmed[2]["content"]
    rest = trimmed[3:]
    assert rest[0]["role"] == "assistant"  # never starts with an orphaned tool result
    ids = [m["tool_calls"][0]["id"] for m in rest if m["role"] == "assistant"]
    results = [m["tool_call_id"] for m in rest if m["role"] == "tool"]
    assert ids == results  # every kept call still has its result
    assert all("reasoning_content" in m for m in rest if m["role"] == "assistant")
    assert ids[-1] == "c9"  # the newest steps survive
    assert sum(len(json.dumps(m)) for m in trimmed) <= 6000


def test_trim_keeps_the_start_stable_between_trims():
    """Run export run-c4682733: trimming one step per call changed the start of the
    request on 112 of 316 calls, so the prompt cache missed (35% hits) and the full
    history was logged again each time. Trimming to half the limit keeps the start
    the same for many calls; the note never changes."""
    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "goal"}]
    messages, changes, previous_start = list(head), 0, None
    for i in range(200):
        messages = agent.trim_history(messages + group(i), max_chars=20_000)
        assert sum(len(json.dumps(m)) for m in messages) <= 20_000
        start = json.dumps(messages[:4])
        changes += start != previous_start
        previous_start = start
    # ~4 KB per step, 20 KB limit, trimmed to 10 KB: a trim every ~3 steps at worst,
    # instead of one on every step once the history is full.
    assert changes <= 200 // 2
    notes = [m for m in messages if m.get("content") == agent.TRIM_NOTE]
    assert len(notes) == 1 and messages[2] == notes[0]


def test_trim_leaves_small_history_alone():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "g"}, *group(0, 10)]
    assert agent.trim_history(messages, max_chars=10_000) is messages


def test_truncate():
    assert agent.truncate("short", 100) == "short"
    out = agent.truncate("a" * 50 + "b" * 50, 30)
    assert out.startswith("a" * 20) and out.endswith("b" * 10) and "omitted" in out


def test_run_bash(tmp_path):
    out = json.loads(agent.run_bash("echo hi; echo err >&2; exit 3", str(tmp_path), 10, 1000))
    assert out == {"exit_code": 3, "stdout": "hi\n", "stderr": "err\n"}
    slow = json.loads(agent.run_bash("echo start; sleep 5", str(tmp_path), 0.5, 1000))
    assert slow["exit_code"] is None and "timed out" in slow["error"]
    big = json.loads(
        agent.run_bash("head -c 100000 /dev/zero | tr '\\0' x", str(tmp_path), 10, 1000)
    )
    assert len(big["stdout"]) < 1000 and "omitted" in big["stdout"]


def test_rate_limit_is_waited_out_without_giving_up(monkeypatch):
    """More 429s in a row than the old 6-attempt cap: the agent keeps waiting, for
    exactly the Retry-After it is given, and then gets its answer."""
    slept = []
    monkeypatch.setattr(agent.time, "sleep", slept.append)
    gateway = agent.Gateway("http://gateway:8080", "fb_x")
    answers = iter([agent.GatewayError(429, "busy", "35")] * 10 + [{"choices": ["ok"]}])

    def fake_post(path, payload, timeout=300):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(gateway, "post", fake_post)
    assert gateway.chat({}) == {"choices": ["ok"]}
    assert slept == [35.0] * 10


def test_other_errors_still_give_up(monkeypatch):
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    gateway = agent.Gateway("http://gateway:8080", "fb_x")
    calls = []

    def fake_post(path, payload, timeout=300):
        calls.append(1)
        raise agent.GatewayError(502, "provider down")

    monkeypatch.setattr(gateway, "post", fake_post)
    try:
        gateway.chat({})
    except agent.GatewayError as exc:
        assert exc.status == 502
    assert len(calls) == 6


def test_time_left_text():
    assert agent.time_left_text(None) is None
    assert agent.time_left_text(1000 + 2 * 3600 + 5 * 60 + 9, now=1000) == "2h 5m"
    assert agent.time_left_text(1000 + 5 * 60 + 9, now=1000) == "5m 9s"
    assert agent.time_left_text(1000 + 9, now=1000) == "9s"
    assert agent.time_left_text(500, now=1000) == "0s"


def test_with_time_left():
    import time as _time

    task = {"show_time_left": True, "ends_at": _time.time() + 90}
    out = json.loads(agent.with_time_left(json.dumps({"exit_code": 0}), task))
    assert out["exit_code"] == 0 and out["session_time_left"].startswith("1m")
    off = {"show_time_left": False, "ends_at": _time.time() + 90}
    assert agent.with_time_left('{"a": 1}', off) == '{"a": 1}'
    assert agent.with_time_left("not json", task) == "not json"


def test_state_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DIR", str(tmp_path / "state"))
    assert agent.load_state() is None
    state = {"messages": [{"role": "user", "content": "שלום"}], "steps": 3, "idle": 0, "nudges": 1}
    agent.save_state(state)
    assert agent.load_state() == state
    (tmp_path / "state" / "conversation.json").write_text("{broken")
    assert agent.load_state() is None  # a damaged file means a fresh start, not a crash


def test_budget_left():
    assert agent.budget_left_text(None, None) is None
    assert agent.budget_left_text(0.05, None) == "$0.0500"
    # 0.05 / (0.004 * 1.2) = 10.4: rounded down, since calls get dearer as history grows
    assert agent.budget_left_text(0.05, 0.004) == "$0.0500 (about 10 more model calls)"

    class Gw:
        remaining_usd, last_call_usd = 0.05, 0.004

    task = {"show_budget_left": True}
    out = json.loads(agent.with_time_left(json.dumps({"exit_code": 0}), task, Gw()))
    assert out == {"exit_code": 0, "budget_left": "$0.0500 (about 10 more model calls)"}
    assert agent.with_time_left('{"a": 1}', {"show_budget_left": False}, Gw()) == '{"a": 1}'


def test_the_gateway_client_reads_the_budget_left_from_each_call():
    import http.server
    import threading

    left = iter(["0.100000000", "0.096000000"])

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"choices": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("x-remaining-usd", next(left))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        gw = agent.Gateway(f"http://127.0.0.1:{server.server_port}", "t")
        gw.post("/v1/chat/completions", {})
        assert gw.remaining_usd == 0.1 and gw.last_call_usd is None
        gw.post("/v1/chat/completions", {})
        assert gw.remaining_usd == 0.096 and abs(gw.last_call_usd - 0.004) < 1e-9
    finally:
        server.shutdown()
