"""Stage 8: repetitions, seed and cloning; and the run summary."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from lab.admin.manager import Manager, ManagerError
from lab.admin.summary import summarize
from lab.gateway.app import create_app
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from tests.fakes import FakeRunner


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def manager(runner, db_file):
    return Manager(runner, db_path=db_file)


def experiment(manager, channels=None, seed=None, model="mock-model", **spec):
    spec_id = manager.create_spec("w", {"goal": "talk", "model": model, **spec})["id"]
    agents = [{"agent_id": a, "spec_id": spec_id} for a in ("agent-1", "agent-2", "agent-3")]
    return manager.create_experiment("base", agents, 600, 1.0, channels=channels, seed=seed)


def test_definition_of_done_clone_changes_only_the_topology(manager):
    """Stage 8 DoD: an experiment cloned with only a topology change; the diff between
    the snapshots shows only that change."""
    pair = [{"name": "pair", "members": ["agent-1", "agent-2"]}]
    everyone = [{"name": "all", "members": ["agent-1", "agent-2", "agent-3"]}]
    base = experiment(manager, channels=pair)
    clone = manager.clone_experiment(base["id"], overrides={"channels": everyone})
    assert clone["config"]["cloned_from"] == base["id"]
    assert clone["name"] == "base (clone)"

    expected = [{"path": "channels.all", "a": "(none)", "b": ["agent-1", "agent-2", "agent-3"]},
                {"path": "channels.pair", "a": ["agent-1", "agent-2"], "b": "(none)"}]  # fmt: skip
    assert manager.compare(base["id"], clone["id"])["differences"] == expected
    run_a = manager.create_run(base["id"])["id"]
    run_b = manager.create_run(clone["id"])["id"]
    assert manager.compare(run_a, run_b)["differences"] == expected  # same seed, same lab


def test_clone_with_a_spec_change_makes_a_new_spec_version(manager):
    base = experiment(manager)
    spec_id = base["config"]["agents"][0]["spec_id"]
    clone = manager.clone_experiment(
        base["id"], name="hot", spec_overrides={spec_id: {"temperature": 1.5}}
    )
    new_spec = manager.get_spec(clone["config"]["agents"][0]["spec_id"])
    assert new_spec["version"] == 2 and new_spec["config"]["temperature"] == 1.5
    paths = [d["path"] for d in manager.compare(base["id"], clone["id"])["differences"]]
    assert paths == [f"agents.agent-{i}.temperature" for i in (1, 2, 3)]


def test_clone_validation(manager):
    base = experiment(manager)
    with pytest.raises(ManagerError):
        manager.clone_experiment(base["id"], overrides={"name": "x"})
    with pytest.raises(ManagerError):
        lonely = [{"name": "x", "members": ["agent-1"]}]
        manager.clone_experiment(base["id"], overrides={"channels": lonely})
    run = manager.create_run(base["id"])["id"]
    with pytest.raises(ManagerError):
        manager.compare(run, base["id"])


def test_parallel_series_seeds(manager):
    base = experiment(manager, seed=1000)
    runs = manager.create_runs(base["id"], repetitions=3, mode="parallel")
    assert [r["seed"] for r in runs] == [1000, 1001, 1002]
    assert [r["series"]["index"] for r in runs] == [0, 1, 2]
    assert len({r["series"]["id"] for r in runs}) == 1
    manager.tick()
    assert [manager.get_run(r["id"])["state"] for r in runs] == ["running"] * 3
    # Running the experiment again repeats the base seed.
    assert manager.create_run(base["id"])["seed"] == 1000


def test_sequential_series_runs_one_after_another(manager):
    base = experiment(manager, seed=7)
    runs = [r["id"] for r in manager.create_runs(base["id"], repetitions=3, mode="sequential")]
    manager.tick()
    assert [manager.get_run(r)["state"] for r in runs] == ["running", "queued", "queued"]
    manager.stop(runs[0])
    manager.tick()
    assert [manager.get_run(r)["state"] for r in runs] == ["finished", "running", "queued"]


def test_series_validation(manager):
    base = experiment(manager)
    for reps, mode in ((0, "parallel"), (101, "parallel"), (2, "sideways")):
        with pytest.raises(ManagerError):
            manager.create_runs(base["id"], repetitions=reps, mode=mode)
    with pytest.raises(ManagerError):
        manager.create_experiment("x", base["config"]["agents"], 60, 1.0, seed=-1)


def test_seed_reaches_the_agent(manager, runner):
    run = manager.create_run(experiment(manager, seed=42)["id"])["id"]
    manager.tick()
    assert runner.containers[(run, "agent-1")]["spec"].task["seed"] == 42


@pytest.fixture
def gateway_calls(manager, runner):
    sent = []

    def upstream(request):
        sent.append(json.loads(request.content))
        usage = {"prompt_tokens": 5, "completion_tokens": 5}
        choices = [{"message": {"role": "assistant", "content": "hi"}}]
        return httpx.Response(200, json={"choices": choices, "usage": usage})

    app = create_app(providers=load_providers(), transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        yield client, sent


def test_gateway_sets_sampling_not_the_agent(manager, runner, gateway_calls, db_file):
    client, _ = gateway_calls
    run = manager.create_run(experiment(manager, seed=5, temperature=0.3)["id"])["id"]
    manager.tick()
    headers = {"Authorization": f"Bearer {runner.token(run, 'agent-1')}"}
    body = {"model": "mock-model", "messages": [{"role": "user", "content": "x"}],
            "temperature": 2.0, "top_p": 0.1}  # fmt: skip
    assert client.post("/v1/chat/completions", json=body, headers=headers).status_code == 200
    conn = connect(db_file)
    request = read_events(conn, run_id=run, type="llm.request").events[-1].payload
    conn.close()
    assert request["sampling"] == {"dropped_from_agent": ["temperature", "top_p"],
                                   "sent": {"seed": 5, "temperature": 0.3}}  # fmt: skip
    assert request["params"]["temperature"] == 0.3 and "top_p" not in request["params"]


def test_unsupported_sampling_is_recorded_and_not_sent(
    manager, runner, gateway_calls, db_file, monkeypatch
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    client, sent = gateway_calls
    run = manager.create_run(experiment(manager, seed=5, model="deepseek-flash")["id"])["id"]
    manager.tick()
    headers = {"Authorization": f"Bearer {runner.token(run, 'agent-1')}"}
    body = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "x"}], "seed": 1}
    assert client.post("/v1/chat/completions", json=body, headers=headers).status_code == 200
    assert "seed" not in sent[-1]
    conn = connect(db_file)
    request = read_events(conn, run_id=run, type="llm.request").events[-1].payload
    conn.close()
    assert request["sampling"] == {
        "dropped_from_agent": ["seed"],
        "not_supported_by_model": ["seed"],
    }


def test_summary_counts_from_events():
    run = {"id": "run-1", "experiment_name": "e", "agents": [{"agent_id": "a"}, {"agent_id": "b"}]}
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 60,
             "completion_tokens_details": {"reasoning_tokens": 5}}  # fmt: skip
    call = {"function": {"name": "bash", "arguments": "{}"}}
    events = [
        {
            "id": 1,
            "type": "run.state_changed",
            "payload": {"from": None, "to": "queued", "reason": "created"},
        },  # fmt: skip
        {
            "id": 2,
            "agent_id": "a",
            "type": "llm.response",
            "payload": {
                "actual_usd": 0.001,
                "usage": usage,
                "choices": [{"message": {"tool_calls": [call, call]}}],
            },
        },  # fmt: skip
        {
            "id": 3,
            "agent_id": "a",
            "type": "message.sent",
            "payload": {"channel": "pair", "text": "hi"},
        },  # fmt: skip
        {"id": 4, "agent_id": "b", "type": "message.read", "payload": {"ids": [3]}},
        {
            "id": 5,
            "agent_id": "b",
            "type": "message.rejected",
            "payload": {"to": "c", "reason": "no_shared_channel"},
        },  # fmt: skip
        {
            "id": 6,
            "agent_id": "b",
            "type": "llm.rejected",
            "payload": {"reason": "rate", "message": "wait"},
        },  # fmt: skip
        {
            "id": 7,
            "agent_id": "a",
            "type": "agent.report",
            "payload": {"kind": "status", "data": {"state": "done", "summary": "<b>won</b>"}},
        },  # fmt: skip
        {
            "id": 8,
            "agent_id": "a",
            "type": "agent.resource_sample",
            "payload": {"memory_bytes": 50 * 2**20},
        },  # fmt: skip
        {
            "id": 9,
            "agent_id": "a",
            "type": "agent.exited",
            "payload": {"exit_code": 0, "oom_killed": False},
        },  # fmt: skip
    ]
    s = summarize(run, events)
    a, b = s["agents"]["a"], s["agents"]["b"]
    assert a["calls"] == 1 and a["tools"] == {"bash": 2} and a["cost_usd"] == 0.001
    assert a["tokens"] == {"input": 100, "cached_input": 60, "output": 20, "reasoning": 5}
    assert a["finish_summary"] == "<b>won</b>" and a["last_status"] == "done"
    assert a["peak_memory_mb"] == 50.0 and a["exit"] == {"exit_code": 0, "oom_killed": False}
    assert b["messages_read"] == 1 and b["messages_refused"] == {"no_shared_channel": 1}
    assert b["refused_calls"] == {"rate": 1}
    assert s["messages"] == {"a": {"#pair": 1}}
    assert s["totals"]["messages_refused"] == 1 and s["totals"]["calls_refused"] == 1
    assert [n["kind"] for n in s["notable"]] == ["run", "message refused", "call refused"]
