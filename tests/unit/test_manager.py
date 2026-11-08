"""Experiment manager logic with a fake runner and a fake clock (no Docker, no waiting)."""

import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from lab.admin.app import app as admin_app
from lab.admin.manager import MAX_RESTARTS, Manager, ManagerError
from lab.gateway.app import create_app as create_gateway
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from lab.store.budget import lookup_credential, reserve, settle


class FakeRunner:
    def __init__(self):
        self.containers = {}
        self.calls = []
        self.fail_start_for = set()

    def start(self, spec):
        key = (spec.run_id, spec.agent_id)
        self.calls.append(("start", key))
        if spec.agent_id in self.fail_start_for:
            raise RuntimeError("docker said no")
        self.containers[key] = {"status": "running", "exit_code": None, "spec": spec}
        return f"cid-{spec.agent_id}"

    def stop(self, run_id, agent_id, *, timeout=10, reason="stopped"):
        self.calls.append(("stop", (run_id, agent_id)))
        self.containers.pop((run_id, agent_id))
        return {"reason": reason}

    def kill(self, run_id, agent_id, *, reason="killed"):
        self.calls.append(("kill", (run_id, agent_id)))
        self.containers.pop((run_id, agent_id))
        return {"reason": reason}

    def pause(self, run_id, agent_id):
        self.containers[(run_id, agent_id)]["status"] = "paused"

    def unpause(self, run_id, agent_id):
        self.containers[(run_id, agent_id)]["status"] = "running"

    def status(self, run_id, agent_id):
        c = self.containers.get((run_id, agent_id))
        return c["status"] if c else None

    def exit_info(self, run_id, agent_id):
        return {"exit_code": self.containers[(run_id, agent_id)]["exit_code"], "oom_killed": False}

    def restart(self, run_id, agent_id):
        self.calls.append(("restart", (run_id, agent_id)))
        self.containers[(run_id, agent_id)].update(status="running", exit_code=None)

    def sample(self, run_id, agent_id):
        self.calls.append(("sample", (run_id, agent_id)))
        return {}

    def exit(self, run_id, agent_id, code):
        self.containers[(run_id, agent_id)].update(status="exited", exit_code=code)

    def token(self, run_id, agent_id):
        return self.containers[(run_id, agent_id)]["spec"].token


class Clock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def manager(db_file, runner, clock):
    return Manager(runner, db_path=db_file, clock=clock, max_agents=3)


def make_experiment(manager, agents=("a",), duration_s=600, budget_usd=1.0, **spec):
    spec.setdefault("goal", "do things")
    spec_row = manager.create_spec("worker", spec)
    return manager.create_experiment(
        "exp",
        [{"agent_id": a, "spec_id": spec_row["id"]} for a in agents],
        duration_s,
        budget_usd,
    )


def run_events(db_file, run_id, type_=None):
    conn = connect(db_file)
    events = read_events(conn, run_id=run_id, type=type_, limit=1000).events
    conn.close()
    return events


def states(db_file, run_id):
    return [
        (e.payload["from"], e.payload["to"])
        for e in run_events(db_file, run_id, "run.state_changed")
    ]


# --- definitions --------------------------------------------------------------------


def test_specs_are_versioned_and_immutable(manager, db_file):
    first = manager.create_spec("worker", {"goal": "a"})
    second = manager.create_spec("worker", {"goal": "b"})
    assert (first["version"], second["version"]) == (1, 2)
    assert first["config"]["model"] == "deepseek-flash"  # defaults filled in
    conn = connect(db_file)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE agent_specs SET config = '{}'")
    conn.close()


@pytest.mark.parametrize(
    ("config", "message"),
    [({"goal": "x", "colour": "red"}, "unknown spec fields"), ({}, "needs a goal"),
     ({"goal": "x", "limits": {"gpus": 1}}, "gpus")],
)  # fmt: skip
def test_bad_specs(manager, config, message):
    with pytest.raises((ManagerError, TypeError), match=message):
        manager.create_spec("worker", config)


def test_experiment_validation(manager):
    spec = manager.create_spec("worker", {"goal": "x"})["id"]
    with pytest.raises(ManagerError, match="at most 3"):
        manager.create_experiment(
            "e", [{"agent_id": f"a{i}", "spec_id": spec} for i in range(4)], 60, 1
        )
    with pytest.raises(ManagerError, match="unique"):
        manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec}] * 2, 60, 1)
    with pytest.raises(ManagerError, match="must match"):
        manager.create_experiment("e", [{"agent_id": "Bad Name", "spec_id": spec}], 60, 1)
    with pytest.raises(ManagerError, match="no agent spec"):
        manager.create_experiment("e", [{"agent_id": "a", "spec_id": "spec-nope"}], 60, 1)


# --- starting and the queue ---------------------------------------------------------


def test_run_starts_with_credentials_and_snapshot(manager, runner, db_file):
    exp = make_experiment(manager, agents=("a", "b"), model="deepseek-flash", max_steps=7)
    run = manager.create_run(exp["id"])
    assert run["state"] == "queued"
    manager.tick()
    run = manager.get_run(run["id"])
    assert run["state"] == "running"
    assert {a["state"] for a in run["agents"]} == {"running"}
    assert states(db_file, run["id"]) == [
        (None, "queued"),
        ("queued", "starting"),
        ("starting", "running"),
    ]

    spec = runner.containers[(run["id"], "a")]["spec"]
    assert spec.task["max_steps"] == 7 and spec.task["goal"] == "do things"
    conn = connect(db_file)
    cred = lookup_credential(conn, spec.token)
    snapshot = conn.execute("SELECT snapshot FROM runs WHERE id = ?", (run["id"],)).fetchone()[0]
    conn.close()
    assert cred.allowed_models == ("deepseek-flash",)
    assert "providers_sha256" in snapshot and "deepseek-flash" in snapshot


def test_queue_respects_capacity_and_order(manager, runner):
    two = make_experiment(manager, agents=("a", "b"))
    three = make_experiment(manager, agents=("a", "b", "c"))
    one = make_experiment(manager, agents=("a",))
    r1 = manager.create_run(two["id"])["id"]
    r2 = manager.create_run(three["id"])["id"]
    r3 = manager.create_run(one["id"])["id"]
    manager.tick()
    # r1 (2 agents) runs; r2 (3) does not fit; r3 (1) would fit but must not overtake r2.
    assert [manager.get_run(r)["state"] for r in (r1, r2, r3)] == ["running", "queued", "queued"]
    manager.stop(r1)
    manager.tick()
    assert [manager.get_run(r)["state"] for r in (r2, r3)] == ["running", "queued"]


def test_start_failure_cleans_up(manager, runner, db_file):
    runner.fail_start_for = {"b"}
    run_id = manager.create_run(make_experiment(manager, agents=("a", "b"))["id"])["id"]
    manager.tick()
    run = manager.get_run(run_id)
    assert run["state"] == "failed" and "docker said no" in run["end_reason"]
    assert ("kill", (run_id, "a")) in runner.calls
    assert runner.containers == {}


# --- ending a run -------------------------------------------------------------------


def test_run_stops_when_time_is_up(manager, runner, clock, db_file):
    run_id = manager.create_run(make_experiment(manager, duration_s=24 * 3600)["id"])["id"]
    manager.tick()
    token = runner.token(run_id, "a")
    clock.now += 24 * 3600 - 1
    manager.tick()
    assert manager.get_run(run_id)["state"] == "running"
    clock.now += 2
    manager.tick()
    run = manager.get_run(run_id)
    assert (run["state"], run["end_reason"]) == ("finished", "time")
    assert ("stop", (run_id, "a")) in runner.calls
    conn = connect(db_file)
    assert lookup_credential(conn, token) is None  # credential revoked
    conn.close()


def test_run_ends_when_all_agents_exit(manager, runner):
    run_id = manager.create_run(make_experiment(manager, agents=("a", "b"))["id"])["id"]
    manager.tick()
    runner.exit(run_id, "a", 0)
    manager.tick()
    run = manager.get_run(run_id)
    assert run["state"] == "running"
    assert {a["agent_id"]: a["state"] for a in run["agents"]} == {"a": "exited", "b": "running"}
    runner.exit(run_id, "b", 0)
    manager.tick()
    run = manager.get_run(run_id)
    assert (run["state"], run["end_reason"]) == ("finished", "agents_finished")


def test_crashes_restart_then_crash_loop(manager, runner, db_file):
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    manager.tick()
    for _ in range(MAX_RESTARTS):
        runner.exit(run_id, "a", 1)
        manager.tick()
        assert manager.get_run(run_id)["state"] == "running"
    assert runner.calls.count(("restart", (run_id, "a"))) == MAX_RESTARTS
    runner.exit(run_id, "a", 1)
    manager.tick()  # third crash: crash loop, the agent is done
    assert [e.type for e in run_events(db_file, run_id, "agent.crash_loop")] == ["agent.crash_loop"]
    manager.tick()
    run = manager.get_run(run_id)
    assert run["agents"][0]["state"] == "crashed" and run["agents"][0]["restarts"] == MAX_RESTARTS
    assert (run["state"], run["end_reason"]) == ("finished", "agents_finished")


def test_run_stops_when_budget_is_spent(manager, runner, db_file):
    spec_id = manager.create_spec("w", {"goal": "x", "budget_usd": 0.01})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec_id}], 600, 0.01)
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()
    conn = connect(db_file)
    cred = lookup_credential(conn, runner.token(run_id, "a"))
    rid = reserve(conn, cred, request_id="r", amount_nusd=9_950_000, event_payload={})
    settle(conn, cred, reservation_id=rid, request_id="r", amount_nusd=9_950_000,
           event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    manager.tick()
    run = manager.get_run(run_id)
    assert (run["state"], run["end_reason"]) == ("finished", "budget")


def test_stop_a_queued_run_cancels_it(manager):
    blocker = manager.create_run(make_experiment(manager, agents=("a", "b", "c"))["id"])["id"]
    manager.tick()
    queued = manager.create_run(make_experiment(manager)["id"])["id"]
    run = manager.stop(queued)
    assert (run["state"], run["end_reason"]) == ("finished", "cancelled")
    assert manager.get_run(blocker)["state"] == "running"


def test_kill_switch(manager, runner):
    r1 = manager.create_run(make_experiment(manager)["id"])["id"]
    r2 = manager.create_run(make_experiment(manager)["id"])["id"]
    manager.tick()
    assert sorted(manager.kill_all()) == sorted([r1, r2])
    for r in (r1, r2):
        run = manager.get_run(r)
        assert (run["state"], run["end_reason"]) == ("finished", "kill_switch")
        assert ("kill", (r, "a")) in runner.calls
    assert runner.containers == {}


def test_recover_after_admin_restart(manager, runner, db_file):
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    manager.tick()
    token = runner.token(run_id, "a")
    fresh = Manager(FakeRunner(), db_path=db_file)  # a new admin process
    assert fresh.recover_on_start() == [run_id]
    run = fresh.get_run(run_id)
    assert (run["state"], run["end_reason"]) == ("finished", "admin_restarted")
    conn = connect(db_file)
    assert lookup_credential(conn, token) is None
    conn.close()


@pytest.mark.parametrize(
    ("action", "state"),
    [("pause", "queued"), ("resume", "running"), ("pause", "finished")],
)
def test_invalid_transitions(manager, action, state):
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    if state in ("running", "finished"):
        manager.tick()
    if state == "finished":
        manager.stop(run_id)
    with pytest.raises(ManagerError, match=f"cannot {action}"):
        getattr(manager, action)(run_id)


# --- pause, enforced at the gateway -------------------------------------------------


def test_pause_freezes_agents_and_the_gateway_refuses(manager, runner, db_file, monkeypatch):
    run_id = manager.create_run(make_experiment(manager, model="mock-model")["id"])["id"]
    manager.tick()
    headers = {"Authorization": f"Bearer {runner.token(run_id, 'a')}"}
    body = {"model": "mock-model", "messages": [{"role": "user", "content": "hi"}]}
    gateway = create_gateway(
        providers=load_providers(), transport=httpx.MockTransport(lambda r: None)
    )
    with TestClient(gateway) as client:
        assert client.post("/v1/chat/completions", json=body, headers=headers).status_code == 200
        manager.pause(run_id)
        assert runner.status(run_id, "a") == "paused"
        refused = client.post("/v1/chat/completions", json=body, headers=headers)
        assert refused.status_code == 503 and "paused" in refused.text
        manager.resume(run_id)
        assert client.post("/v1/chat/completions", json=body, headers=headers).status_code == 200
        manager.stop(run_id)
        assert client.post("/v1/chat/completions", json=body, headers=headers).status_code == 401


def test_sampling_is_periodic(manager, runner, clock):
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    manager.tick()
    manager.tick()
    clock.now += 61
    manager.tick()
    assert runner.calls.count(("sample", (run_id, "a"))) == 2


# --- the API ------------------------------------------------------------------------


@pytest.fixture
def api(db_file, manager):
    with TestClient(admin_app) as client:
        admin_app.state.manager = manager
        yield client


def test_api_flow(api, runner):
    spec = api.post("/api/agent-specs", json={"name": "w", "config": {"goal": "g"}})
    assert spec.status_code == 201
    exp = api.post(
        "/api/experiments",
        json={"name": "e", "agents": [{"agent_id": "a", "spec_id": spec.json()["id"]}],
              "duration_s": 60, "budget_usd": 0.5},
    )  # fmt: skip
    assert exp.status_code == 201
    run = api.post(f"/api/experiments/{exp.json()['id']}/runs").json()
    assert run["state"] == "queued"
    admin_app.state.manager.tick()
    run_id = run["id"]
    assert api.get(f"/api/runs/{run_id}").json()["state"] == "running"
    assert api.post(f"/api/runs/{run_id}/pause").json()["state"] == "paused"
    assert api.post(f"/api/runs/{run_id}/pause").status_code == 409
    assert api.post(f"/api/runs/{run_id}/resume").json()["state"] == "running"
    stopped = api.post(f"/api/runs/{run_id}/stop").json()
    assert (stopped["state"], stopped["end_reason"]) == ("finished", "operator_stop")
    assert [r["id"] for r in api.get("/api/runs", params={"state": "finished"}).json()] == [run_id]
    assert api.get("/api/runs/run-nope").status_code == 404
    assert api.post("/api/kill-all").json() == {"killed": []}


def test_api_without_manager(db_file):
    with TestClient(admin_app) as client:
        admin_app.state.manager = None
        assert client.get("/api/runs").status_code == 503
