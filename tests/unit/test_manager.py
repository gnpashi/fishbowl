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
from tests.fakes import FakeRunner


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
    [({"goal": "x", "colour": "red"}, "unknown spec fields"),
     ({"goal": "x", "limits": {"gpus": 1}}, "gpus")],
)  # fmt: skip
def test_bad_specs(manager, config, message):
    with pytest.raises((ManagerError, TypeError), match=message):
        manager.create_spec("worker", config)


def test_an_agent_needs_a_goal_or_a_world_brief(manager):
    """A spec may have no goal (an open world), but then the world must have a brief."""
    spec = manager.create_spec("open", {})["id"]
    agents = [{"agent_id": "a", "spec_id": spec}]
    with pytest.raises(ManagerError, match="has no goal"):
        manager.create_experiment("e", agents, 60, 1.0)
    exp = manager.create_experiment("e", agents, 60, 1.0, world={"brief": "An island."})
    assert exp["config"]["world"] == {"brief": "An island."}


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
    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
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
    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_app.state.manager = None
        assert client.get("/api/runs").status_code == 503


def test_long_run_settings_reach_the_agent(manager, runner):
    exp = make_experiment(manager, max_history_chars=60000, max_sleep_s=600, max_steps=100000,
                          system_prompt="be curious")  # fmt: skip
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()
    task = runner.containers[(run_id, "a")]["spec"].task
    assert task["max_history_chars"] == 60000 and task["max_sleep_s"] == 600
    assert task["max_steps"] == 100000 and task["system_prompt"] == "be curious"
    assert "max_idle_turns" not in task  # unset: the agent keeps its own default


def test_burn_rate(manager, runner, clock, db_file):
    spec_id = manager.create_spec("w", {"goal": "x", "budget_usd": 5.0})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec_id}], 24 * 3600, 5.0)
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()
    assert manager.get_run(run_id)["burn"] is None  # no meaningful pace yet
    conn = connect(db_file)
    cred = lookup_credential(conn, runner.token(run_id, "a"))
    rid = reserve(conn, cred, request_id="r", amount_nusd=500_000_000, event_payload={})
    settle(conn, cred, reservation_id=rid, request_id="r", amount_nusd=500_000_000,
           event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    clock.now += 3600  # $0.50 in the first hour
    burn = manager.get_run(run_id)["burn"]
    assert burn["usd_per_hour"] == pytest.approx(0.5)
    assert burn["budget_lasts_s"] == pytest.approx(9 * 3600, rel=0.01)  # $4.50 left
    assert burn["time_left_s"] == 23 * 3600
    assert burn["budget_runs_out_first"] is True


def test_export(api, manager, runner, db_file, tmp_path, monkeypatch):
    import io
    import json as _json
    import tarfile

    artifacts = tmp_path / "artifacts"
    (artifacts / "r").mkdir(parents=True)
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(artifacts))
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    manager.tick()
    workspace = artifacts / "r" / "a-workspace.tar"
    workspace.write_bytes(b"pretend tar")
    conn = connect(db_file)
    from lab.store import append_event

    append_event(conn, experiment_id="e", run_id=run_id, agent_id="a", source="runner",
                 type="agent.container_exited",
                 payload={"artifact": {"path": str(workspace)}})  # fmt: skip
    append_event(
        conn,
        experiment_id="e",
        run_id=run_id,
        agent_id="a",
        source="runner",
        type="agent.container_exited",
        payload={"artifact": {"path": "/etc/passwd"}},
    )  # outside: must be skipped
    conn.close()

    response = api.get(f"/api/runs/{run_id}/export")
    assert response.status_code == 200
    folder = f"exp-{run_id}"  # the experiment's name, then the run id
    disposition = response.headers["content-disposition"]
    assert f"fishbowl-{run_id}.tar.gz" in disposition and f"{folder}.tar.gz" in disposition
    with tarfile.open(fileobj=io.BytesIO(response.content)) as tar:
        names = tar.getnames()
        events = tar.extractfile(f"{folder}/events.jsonl").read().decode().splitlines()
        snapshot = _json.loads(tar.extractfile(f"{folder}/snapshot.json").read())
    assert f"{folder}/run.json" in names
    assert f"{folder}/workspaces/a-workspace.tar" in names
    assert f"{folder}/summary.json" in names
    assert not any("passwd" in n for n in names)
    assert any('"run.state_changed"' in line for line in events)
    assert "providers_sha256" in snapshot


def test_session_end_and_time_left_option_reach_the_agent(manager, runner, clock):
    exp = make_experiment(manager, duration_s=600, show_time_left=True)
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()
    task = runner.containers[(run_id, "a")]["spec"].task
    assert task["show_time_left"] is True
    assert task["ends_at"] == int(clock.now) + 600


def test_finished_run_reports_its_length_and_average_pace(manager, runner, clock, db_file):
    spec_id = manager.create_spec("w", {"goal": "x", "budget_usd": 1.0})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec_id}], 3600, 1.0)
    run_id = manager.create_run(exp["id"])["id"]
    manager.tick()
    conn = connect(db_file)
    cred = lookup_credential(conn, runner.token(run_id, "a"))
    rid = reserve(conn, cred, request_id="r", amount_nusd=100_000_000, event_payload={})
    settle(conn, cred, reservation_id=rid, request_id="r", amount_nusd=100_000_000,
           event_type="llm.response", event_payload={})  # fmt: skip
    conn.close()
    run = manager.stop(run_id)
    assert run["state"] == "finished"
    assert run["elapsed_s"] is not None and run["elapsed_s"] >= 0
    if run["elapsed_s"] > 0:
        assert run["burn"]["final"] is True and run["burn"]["usd_per_hour"] > 0


def test_export_name():
    from lab.admin.app import export_name

    assert export_name("Primes 2", "run-1") == "primes-2-run-1"
    assert export_name("ניסוי ראשון!", "run-1") == "ניסוי-ראשון-run-1"
    assert export_name("../../etc", "run-1") == "etc-run-1"
    assert export_name("???", "run-1") == "run-1"


def test_run_shows_experiment_and_group_names(manager):
    a = manager.create_spec("group A", {"goal": "x"})["id"]
    b = manager.create_spec("group B", {"goal": "y"})["id"]
    agents = [{"agent_id": "agent-1", "spec_id": a}, {"agent_id": "agent-2", "spec_id": b}]
    exp = manager.create_experiment("two groups", agents, 60, 1.0)
    run = manager.get_run(manager.create_run(exp["id"])["id"])
    assert run["experiment_name"] == "two groups"
    assert [x["spec_name"] for x in run["agents"]] == ["group A", "group B"]


def test_limits_endpoint(api, manager):
    limits = api.get("/api/limits").json()
    assert limits["max_concurrent_agents"] == manager.max_agents
    assert limits["agent_memory_mb"] > 0 and "available_mb" in limits["memory"]


def test_no_agent_limit(runner, db_file, clock):
    unlimited = Manager(runner, db_path=db_file, clock=clock, max_agents=0)
    spec_id = unlimited.create_spec("w", {"goal": "x"})["id"]
    agents = [{"agent_id": f"agent-{i}", "spec_id": spec_id} for i in range(1, 9)]
    first = unlimited.create_run(unlimited.create_experiment("big", agents, 60, 1.0)["id"])
    second = unlimited.create_run(unlimited.create_experiment("big2", agents, 60, 1.0)["id"])
    unlimited.tick()
    assert unlimited.get_run(first["id"])["state"] == "running"
    assert unlimited.get_run(second["id"])["state"] == "running"  # nothing queues


def test_series_clone_compare_and_summary_endpoints(api, manager):
    exp = make_experiment(manager)
    runs = api.post(f"/api/experiments/{exp['id']}/series", json={"repetitions": 2}).json()
    assert [r["series"]["index"] for r in runs] == [0, 1]
    none = api.post(f"/api/experiments/{exp['id']}/series", json={"repetitions": 0})
    assert none.status_code == 422
    clone = api.post(f"/api/experiments/{exp['id']}/clone",
                     json={"overrides": {"duration_s": 120}}).json()  # fmt: skip
    diff = api.get("/api/compare", params={"a": exp["id"], "b": clone["id"]}).json()
    assert diff["differences"] == [{"path": "duration_s", "a": 600, "b": 120}]
    bad = api.post(f"/api/experiments/{exp['id']}/clone", json={"overrides": {"name": "x"}})
    assert bad.status_code == 422
    summary = api.get(f"/api/runs/{runs[0]['id']}/summary").json()
    assert summary["run_id"] == runs[0]["id"] and "a" in summary["agents"]


def test_export_without_a_data_disk(api, manager, monkeypatch):
    """CI and dev machines have no writable /data: the export falls back to the system's
    temp directory (CI failed on this; root here could always create /data)."""
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", "/proc/no-such-dir/artifacts")
    run_id = manager.create_run(make_experiment(manager)["id"])["id"]
    response = api.get(f"/api/runs/{run_id}/export")
    assert response.status_code == 200 and len(response.content) > 0


def test_batch_export(api, manager, tmp_path, monkeypatch):
    import io
    import tarfile

    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    exp = make_experiment(manager)
    a = manager.create_run(exp["id"])["id"]
    b = manager.create_run(exp["id"])["id"]
    response = api.get("/api/export", params={"runs": f"{a},{b},{a}"})  # a duplicate is ignored
    assert response.status_code == 200
    assert "-2-runs-" in response.headers["content-disposition"]
    with tarfile.open(fileobj=io.BytesIO(response.content)) as tar:
        names = tar.getnames()
    top = names[0].split("/")[0]
    assert top.startswith("fishbowl-2-runs-")
    for run_id in (a, b):
        assert (
            f"{top}/exp-{run_id}/run.json" in names and f"{top}/exp-{run_id}/events.jsonl" in names
        )
    assert api.get("/api/export").status_code == 422
    assert api.get("/api/export", params={"runs": "run-nope"}).status_code == 404


def test_a_tick_asks_for_every_status_once_not_per_agent(db_file):
    """With many agents the manager used to ask Docker about each one, every 2 seconds,
    while holding its lock."""
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    agents = [{"agent_id": f"a{i}", "spec_id": spec} for i in range(1, 31)]
    exp = manager.create_experiment("many", agents, 60, 1.0)
    run = manager.create_run(exp["id"])
    manager.tick()  # starts it
    runner.calls.clear()
    manager.tick()
    manager.tick()
    asked = [c for c in runner.calls if c[0] == "statuses"]
    assert asked == [("statuses", run["id"])] * 2  # once per tick, whatever the agent count
    runner.exit(run["id"], "a7", 0)
    manager.tick()
    states = {a["agent_id"]: a["state"] for a in manager.get_run(run["id"])["agents"]}
    assert states["a7"] == "exited" and states["a8"] == "running"


def test_many_agents_start_together_not_one_by_one(db_file):
    """100 containers started one after another held the manager's lock for about a
    minute; they start several at a time now, and a failure still cleans up the rest."""
    import threading
    import time as _time

    class SlowRunner(FakeRunner):
        def __init__(self):
            super().__init__()
            self.now = 0
            self.peak = 0
            self.guard = threading.Lock()

        def start(self, spec):
            with self.guard:
                self.now += 1
                self.peak = max(self.peak, self.now)
            _time.sleep(0.02)  # a container takes time to start
            try:
                return super().start(spec)
            finally:
                with self.guard:
                    self.now -= 1

    runner = SlowRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    agents = [{"agent_id": f"a{i}", "spec_id": spec} for i in range(1, 41)]
    exp = manager.create_experiment("many", agents, 60, 1.0)
    run = manager.create_run(exp["id"])
    manager.tick()
    got = manager.get_run(run["id"])
    assert got["state"] == "running" and all(a["state"] == "running" for a in got["agents"])
    assert len(runner.containers) == 40 and runner.peak > 1  # several at once

    runner.fail_start_for = {"a17"}
    second = manager.create_run(exp["id"])
    manager.tick()
    failed = manager.get_run(second["id"])
    assert failed["state"] == "failed" and "docker said no" in failed["end_reason"]
    assert [k for k in runner.containers if k[0] == second["id"]] == []  # the others killed


def test_the_compact_run_list_agrees_with_the_full_one(db_file):
    """GET /api/runs?view=list: the fields a list shows, a handful of queries in all;
    ended runs whose evaluation is settled are kept and not recomputed."""
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    agents = [{"agent_id": a, "spec_id": spec} for a in ("a", "b")]
    exp = manager.create_experiment("compact", agents, 60, 1.0,
                                    evaluation={"suite": "smoke", "aggregate": "any"})  # fmt: skip
    runs = manager.create_runs(exp["id"], 2, "sequential")
    manager.tick()
    compact = {r["id"]: r for r in manager.list_runs_compact()}
    for full in manager.list_runs():
        row = compact[full["id"]]
        for key in ("experiment_id", "experiment_name", "state", "series", "seed", "duration_s"):
            assert row[key] == full[key], key
        assert row["agents"] == len(full["agents"])
        assert (row["budget"] or {}).get("budget_usd") == (full["budget"] or {}).get("budget_usd")
        assert row["evaluation"]["status"] == full["evaluation"]["status"]
    first = runs[0]["id"]
    assert compact[first]["agents_live"] == 2 and compact[runs[1]["id"]]["budget"] is None  # queued
    for agent in ("a", "b"):
        runner.exit(first, agent, 0)
    manager.tick()
    manager.tick()
    done = {r["id"]: r for r in manager.list_runs_compact()}[first]
    assert done["state"] == "finished" and done["evaluation"]["status"] == "done"
    assert first in manager._compact_cache  # ended and evaluated: kept
    manager.evaluate_run(first)
    assert first not in manager._compact_cache  # evaluated again: recomputed next time
