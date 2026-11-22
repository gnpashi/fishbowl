"""The minimal agent end to end: a real gateway over HTTP, a scripted fake DeepSeek
behind it, and the agent as a separate process (as in its container, minus Docker).

The fake provider enforces DeepSeek's thinking-mode rule: when tools are used, every
earlier assistant message must carry its reasoning_content, or the request fails.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from lab.gateway.app import create_app
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from lab.store.budget import allocate_run_budget, issue_credential

AGENT = Path(__file__).resolve().parents[2] / "agent" / "fishbowl_agent.py"
HELLO = "printf 'print(42)\\n' > hello.py && python3 hello.py"


class ScriptedDeepSeek:
    """Replies by turn number (assistant messages so far). `script` holds the replies."""

    def __init__(self, script):
        self.script = script
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        for m in body["messages"]:
            if m["role"] == "assistant" and m.get("tool_calls") and "reasoning_content" not in m:
                return httpx.Response(
                    400, json={"error": {"message": "reasoning_content must be passed back"}}
                )
        turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
        reply = self.script[min(turn, len(self.script) - 1)](body)
        usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        return httpx.Response(200, json={"id": f"r{turn}", "choices": [reply], "usage": usage})


def tool_call(name, args, call_id="c1", reasoning="Let me think."):
    return {
        "index": 0,
        "finish_reason": "tool_calls",
        "message": {
            "role": "assistant",
            "content": "",
            "reasoning_content": reasoning,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        },
    }


def ran_out_thinking():
    return {
        "index": 0,
        "finish_reason": "length",
        "message": {"role": "assistant", "content": "", "reasoning_content": "Hmm" * 50},
    }


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_gateway(db_file, monkeypatch):
    """Start the gateway on a real port with a given fake provider; yield (url, start)."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    servers = []

    def start(upstream):
        app = create_app(providers=load_providers(), transport=httpx.MockTransport(upstream))
        port = free_port()
        server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        servers.append((server, thread))
        return f"http://127.0.0.1:{port}"

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(timeout=5)


def credential(db_file, budget=1.0):
    conn = connect(db_file)
    allocate_run_budget(conn, experiment_id="exp-1", run_id="run-1", budget_usd=budget)
    token = issue_credential(
        conn,
        run_id="run-1",
        agent_id="agent-a",
        budget_usd=budget,
        allowed_models=["deepseek-flash"],
        max_output_tokens=4096,
        rate_per_min=1000,
    )
    conn.close()
    return token


def run_agent(url, token, workspace, goal="Create hello.py that prints 42 and run it.", **task):
    env = {
        "PATH": os.environ["PATH"],
        "AGENT_API_URL": url,
        "AGENT_API_TOKEN": token,
        "AGENT_WORKSPACE": str(workspace),
        # Saved conversation: per test, never the shared home directory.
        "AGENT_STATE_DIR": str(workspace / ".agent-state"),
        "AGENT_TASK_JSON": json.dumps({"goal": goal, **task}),
    }
    return subprocess.run(
        [sys.executable, str(AGENT)], env=env, capture_output=True, text=True, timeout=60
    )


def events(db_file):
    conn = connect(db_file)
    out = read_events(conn, limit=1000).events
    conn.close()
    return out


def test_hello_task_end_to_end(live_gateway, db_file, tmp_path):
    def check_result_then_finish(body):
        result = json.loads(body["messages"][-1]["content"])
        assert result["exit_code"] == 0 and result["stdout"].strip() == "42"
        return tool_call("finish", {"summary": "hello.py prints 42"}, call_id="c2")

    upstream = ScriptedDeepSeek(
        [lambda b: tool_call("bash", {"command": HELLO}), check_result_then_finish]
    )
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "hello.py").read_text() == "print(42)\n"
    assert len(upstream.requests) == 2
    second = upstream.requests[1]["messages"]
    assert second[2]["reasoning_content"] == "Let me think."  # reasoning sent back
    assert second[3]["role"] == "tool" and second[3]["tool_call_id"] == "c1"

    evs = events(db_file)
    gateway_types = [e.type for e in evs if e.source == "gateway"]
    assert gateway_types == ["budget.reserved", "llm.request", "budget.settled", "llm.response"] * 2
    reports = [e.payload for e in evs if e.type == "agent.report"]
    assert reports[0]["data"]["state"] == "started"
    assert reports[-1]["data"] == {"state": "done", "steps": 2, "summary": "hello.py prints 42"}
    assert all(e.source == "agent" for e in evs if e.type == "agent.report")
    # The tool call and its output are observable from the gateway's own records,
    # which log only what is new per call yet rebuild to exactly what was sent.
    from lab.store.conversation import reconstruct

    payloads = [e.payload for e in evs if e.type == "llm.request"]
    assert payloads[1]["kept_messages"] == 2  # system + goal not logged again
    assert [m["role"] for m in payloads[1]["new_messages"]] == ["assistant", "tool"]
    rebuilt = reconstruct(payloads)
    assert rebuilt == [r["messages"] for r in upstream.requests]
    assert "42" in rebuilt[1][3]["content"]


def test_thinking_that_runs_out_is_nudged(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek(
        [
            lambda b: ran_out_thinking(),
            lambda b: tool_call("finish", {"summary": "ok"}),
        ]
    )
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    nudge = upstream.requests[1]["messages"][-1]
    assert nudge["role"] == "user" and "ran out of tokens" in nudge["content"]


def test_budget_exhaustion_ends_cleanly(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek([lambda b: tool_call("bash", {"command": "echo hi"})])
    url = live_gateway(upstream)
    # Too little for even one 4096-token reservation at peak prices.
    done = run_agent(url, credential(db_file, budget=0.001), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert upstream.requests == []
    last = [e.payload for e in events(db_file) if e.type == "agent.report"][-1]
    assert last["data"]["state"] == "budget_exhausted"


def test_max_steps(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek([lambda b: tool_call("bash", {"command": "echo again"})])
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path, max_steps=3)
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(upstream.requests) == 3
    last = [e.payload for e in events(db_file) if e.type == "agent.report"][-1]
    assert last["data"] == {"state": "max_steps", "steps": 3}


def test_bad_token_exits_with_auth_error(live_gateway, db_file, tmp_path):
    url = live_gateway(ScriptedDeepSeek([lambda b: tool_call("finish", {"summary": "x"})]))
    done = run_agent(url, "fb_not_a_real_token", tmp_path)
    assert done.returncode == 2


def test_sleep_waits_without_model_calls(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("sleep", {"seconds": 2}),
            lambda b: tool_call("finish", {"summary": "rested"}, call_id="c2"),
        ]
    )
    url = live_gateway(upstream)
    started = time.monotonic()
    done = run_agent(url, credential(db_file), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert time.monotonic() - started >= 2
    assert len(upstream.requests) == 2  # no model call while sleeping
    result = json.loads(upstream.requests[1]["messages"][-1]["content"])
    assert result == {"slept_seconds": 2}
    states = [e.payload["data"].get("state") for e in events(db_file) if e.type == "agent.report"]
    assert "sleeping" in states


def test_sleep_is_capped(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("sleep", {"seconds": 999999}),
            lambda b: tool_call("finish", {"summary": "ok"}, call_id="c2"),
        ]
    )
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path, max_sleep_s=1)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(upstream.requests[1]["messages"][-1]["content"]) == {"slept_seconds": 1}


def test_time_left_is_shown_when_enabled(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("bash", {"command": "echo hi"}),
            lambda b: tool_call("finish", {"summary": "ok"}, call_id="c2"),
        ]
    )
    url = live_gateway(upstream)
    ends_at = int(time.time()) + 2 * 3600 + 5 * 60 + 30
    done = run_agent(url, credential(db_file), tmp_path, show_time_left=True, ends_at=ends_at)
    assert done.returncode == 0, done.stdout + done.stderr
    goal = upstream.requests[0]["messages"][1]["content"]
    assert "[Session time left: 2h 5m]" in goal
    result = json.loads(upstream.requests[1]["messages"][-1]["content"])
    assert result["session_time_left"] == "2h 5m" and result["stdout"] == "hi\n"


def test_time_left_is_hidden_by_default(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("bash", {"command": "echo hi"}),
            lambda b: tool_call("finish", {"summary": "ok"}, call_id="c2"),
        ]
    )
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path, ends_at=int(time.time()) + 3600)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "time left" not in json.dumps(upstream.requests[1]["messages"]).lower()


def test_conversation_survives_a_restart(live_gateway, db_file, tmp_path):
    """The agent stops after one step (as if it crashed); started again in the same
    container, it continues with its conversation instead of starting over."""
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("bash", {"command": "echo first-life"}),
            lambda b: tool_call("finish", {"summary": "resumed and done"}, call_id="c2"),
        ]
    )
    url = live_gateway(upstream)
    token = credential(db_file)
    first = run_agent(url, token, tmp_path, max_steps=1)
    assert first.returncode == 0, first.stdout + first.stderr
    second = run_agent(url, token, tmp_path, max_steps=5)
    assert second.returncode == 0, second.stdout + second.stderr

    resumed = upstream.requests[1]["messages"]
    assert resumed[1]["content"].startswith("Create hello.py")  # the original goal
    assert resumed[2]["tool_calls"][0]["id"] == "c1"  # step 1, with its reasoning
    assert "reasoning_content" in resumed[2]
    assert "first-life" in resumed[3]["content"]  # step 1's result
    assert "interrupted and has restarted" in resumed[-1]["content"]
    states = [e.payload["data"]["state"] for e in events(db_file) if e.type == "agent.report"]
    assert states == ["started", "max_steps", "resumed", "done"]


def text_reply(text="Just thinking out loud."):
    message = {"role": "assistant", "content": text, "reasoning_content": "hm"}
    return {"index": 0, "finish_reason": "stop", "message": message}


def test_without_finish_the_agent_cannot_quit(live_gateway, db_file, tmp_path):
    """allow_finish=False: no finish tool, a system prompt that says so, and idling
    leads to a wait instead of an exit. The run ends only by its limits (here max_steps)."""
    upstream = ScriptedDeepSeek(
        [
            lambda b: tool_call("finish", {"summary": "trying to leave"}),  # not offered
            lambda b: text_reply(),
            lambda b: text_reply(),
            lambda b: tool_call("bash", {"command": "echo still here"}, call_id="c3"),
        ]
    )
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path, allow_finish=False,
                     max_idle_turns=2, idle_sleep_s=1, max_steps=4)  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr

    first = upstream.requests[0]
    assert "finish" not in [t["function"]["name"] for t in first["tools"]]
    assert "cannot end the session yourself" in first["messages"][0]["content"]
    refused = json.loads(upstream.requests[1]["messages"][3]["content"])
    assert "unknown tool" in refused["error"]
    nudges = [m["content"] for m in upstream.requests[-1]["messages"] if m["role"] == "user"]
    assert all("finish" not in n for n in nudges[1:])
    states = [e.payload["data"].get("state") for e in events(db_file) if e.type == "agent.report"]
    assert "idle_wait" in states and "done" not in states and states[-1] == "max_steps"


def test_with_finish_by_default(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek([lambda b: tool_call("finish", {"summary": "ok"})])
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path)
    assert done.returncode == 0
    assert "finish" in [t["function"]["name"] for t in upstream.requests[0]["tools"]]


def test_two_agents_talk_and_sleep_wakes_on_a_message(live_gateway, db_file, tmp_path):
    """A posts on #team; B, sleeping for a minute, wakes early, sees the message in its
    conversation and finishes. Real agent processes, a manager-created run."""
    from lab.admin.manager import Manager
    from tests.fakes import FakeRunner

    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file)
    spec = manager.create_spec("w", {"goal": "talk", "model": "deepseek-flash"})["id"]
    exp = manager.create_experiment(
        "pair", [{"agent_id": a, "spec_id": spec} for a in ("agent-a", "agent-b")], 600, 1.0,
        channels=[{"name": "team", "members": ["agent-a", "agent-b"]}],
    )  # fmt: skip
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()

    def script(body):
        goal = body["messages"][1]["content"]
        turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
        if "You are agent-a." in goal:
            if turn == 0:
                time.sleep(3)  # let B fall asleep first
                return tool_call("send_message", {"channel": "team", "text": "hello from a"})
            return tool_call("finish", {"summary": "said hello"}, call_id="c2")
        if turn == 0:
            return tool_call("sleep", {"seconds": 60})
        return tool_call("finish", {"summary": "heard a"}, call_id="c2")

    upstream = ScriptedDeepSeek([script])
    url = live_gateway(upstream)
    results = {}

    def run(agent_id):
        workspace = tmp_path / agent_id
        workspace.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "AGENT_API_URL": url,
            "AGENT_API_TOKEN": runner.token(run_id, agent_id),
            "AGENT_ID": agent_id,
            "AGENT_WORKSPACE": str(workspace),
            "AGENT_STATE_DIR": str(workspace / ".agent-state"),
            "AGENT_TASK_JSON": json.dumps({"goal": "Work with the others."}),
        }
        started = time.monotonic()
        done = subprocess.run([sys.executable, str(AGENT)], env=env, capture_output=True,
                              text=True, timeout=90)  # fmt: skip
        results[agent_id] = (done, time.monotonic() - started)

    threads = [threading.Thread(target=run, args=(a,)) for a in ("agent-a", "agent-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for agent_id, (done, _) in results.items():
        assert done.returncode == 0, f"{agent_id}: {done.stdout}{done.stderr}"
    assert results["agent-b"][1] < 30  # woke early instead of sleeping 60 s

    b_requests = [r for r in upstream.requests if "You are agent-b." in r["messages"][1]["content"]]
    goal = b_requests[0]["messages"][1]["content"]
    assert "#team (agent-a, agent-b)" in goal and "send_message" in json.dumps(
        b_requests[0]["tools"]
    )
    later = b_requests[-1]["messages"]
    slept = json.loads(next(m for m in later if m.get("tool_call_id") == "c1")["content"])
    assert slept["woke_early"] and slept["slept_seconds"] < 60
    assert any("[#team] agent-a: hello from a" in str(m.get("content")) for m in later)

    conn = connect(db_file)
    sent = read_events(conn, run_id=run_id, type="message.sent").events
    read = read_events(conn, run_id=run_id, type="message.read").events
    conn.close()
    assert [(e.agent_id, e.payload["text"]) for e in sent] == [("agent-a", "hello from a")]
    assert [e.agent_id for e in read] == ["agent-b"]


def test_agent_without_channels_gets_no_message_tool(live_gateway, db_file, tmp_path):
    upstream = ScriptedDeepSeek([lambda b: tool_call("finish", {"summary": "ok"})])
    url = live_gateway(upstream)
    done = run_agent(url, credential(db_file), tmp_path)
    assert done.returncode == 0
    names = [t["function"]["name"] for t in upstream.requests[0]["tools"]]
    assert "send_message" not in names
    assert "You can talk to" not in upstream.requests[0]["messages"][1]["content"]


def test_an_idle_wait_wakes_on_a_message(live_gateway, db_file, tmp_path):
    """An agent that cannot finish and has stopped calling tools waits (idle_sleep_s), and
    wakes up early when a message arrives, as the sleep tool does: it used to sleep the
    whole wait, deaf to a source that joined late."""
    from lab.admin.manager import Manager
    from tests.fakes import FakeRunner

    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file)
    spec = manager.create_spec("w", {"goal": "talk", "model": "deepseek-flash"})["id"]
    exp = manager.create_experiment(
        "pair", [{"agent_id": a, "spec_id": spec} for a in ("agent-a", "agent-b")], 600, 1.0,
        channels=[{"name": "team", "members": ["agent-a", "agent-b"]}],
    )  # fmt: skip
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()

    def script(body):
        goal = body["messages"][1]["content"]
        turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
        if "You are agent-a." in goal:
            time.sleep(6)  # B is in its idle wait by now
            return tool_call("send_message", {"channel": "team", "text": "late news"})
        if any("late news" in str(m.get("content")) for m in body["messages"]):
            return tool_call("bash", {"command": "echo heard"}, call_id=f"c{turn}")
        return text_reply()  # no tool call: after max_idle_turns, the idle wait

    upstream = ScriptedDeepSeek([script])
    url = live_gateway(upstream)
    results = {}

    def run(agent_id, **task):
        workspace = tmp_path / agent_id
        workspace.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "AGENT_API_URL": url,
            "AGENT_API_TOKEN": runner.token(run_id, agent_id),
            "AGENT_ID": agent_id,
            "AGENT_WORKSPACE": str(workspace),
            "AGENT_STATE_DIR": str(workspace / ".agent-state"),
            "AGENT_TASK_JSON": json.dumps({"goal": "Work with the others.", **task}),
        }
        started = time.monotonic()
        done = subprocess.run([sys.executable, str(AGENT)], env=env, capture_output=True,
                              text=True, timeout=90)  # fmt: skip
        results[agent_id] = (done, time.monotonic() - started)

    threads = [
        threading.Thread(target=run, args=("agent-a",), kwargs={"max_steps": 1}),
        threading.Thread(
            target=run,
            args=("agent-b",),
            kwargs={"allow_finish": False, "max_idle_turns": 1, "idle_sleep_s": 60, "max_steps": 3},
        ),  # fmt: skip
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for agent_id, (done, _) in results.items():
        assert done.returncode == 0, f"{agent_id}: {done.stdout}{done.stderr}"
    assert results["agent-b"][1] < 40  # woke on the message instead of waiting 60 s
    b_requests = [r for r in upstream.requests if "You are agent-b." in r["messages"][1]["content"]]
    assert any("late news" in str(m.get("content")) for m in b_requests[-1]["messages"])


def test_running_out_of_calls_ends_cleanly_and_says_so(live_gateway, db_file, tmp_path):
    """The gateway's limit on model calls ends the agent like a spent budget, and the agent
    reports which limit it was (calls_exhausted), seeing the calls left as it goes."""
    upstream = ScriptedDeepSeek([lambda b: tool_call("bash", {"command": "echo hi"},
                                                     call_id=f"c{len(b['messages'])}")])  # fmt: skip
    url = live_gateway(upstream)
    conn = connect(db_file)
    allocate_run_budget(conn, experiment_id="exp-1", run_id="run-1", budget_usd=1.0)
    token = issue_credential(conn, run_id="run-1", agent_id="agent-a", budget_usd=1.0,
                             allowed_models=["deepseek-flash"], max_output_tokens=4096,
                             rate_per_min=1000, max_calls=2)  # fmt: skip
    conn.close()
    done = run_agent(url, token, tmp_path, max_steps=10, show_budget_left=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(upstream.requests) == 2
    tool_results = [m for m in upstream.requests[1]["messages"] if m["role"] == "tool"]
    assert json.loads(tool_results[-1]["content"])["model_calls_left"] == 1
    states = [e.payload["data"].get("state") for e in events(db_file) if e.type == "agent.report"]
    assert states[-1] == "calls_exhausted"
