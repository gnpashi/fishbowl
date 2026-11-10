"""Generations (stage 11): each run of the series starts from the files the one before
it left; with inherit "best", from the workspace of the agent that scored highest."""

import pytest

from lab.admin.manager import INHERIT_NOTE, Manager, ManagerError
from lab.store import append_event, connect, read_events
from tests.fakes import FakeRunner

AGENTS = ("agent-1", "agent-2")


@pytest.fixture
def lab(db_file, tmp_path):
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)

    def experiment(**kw):
        spec = manager.create_spec("w", {"goal": "improve it", "model": "mock-model"})["id"]
        agents = [{"agent_id": a, "spec_id": spec} for a in AGENTS]
        return manager.create_experiment("gen", agents, 60, 1.0, **kw)

    def finish(run_id, scores=None):
        """The agents exit, leaving a workspace each; the run ends (and is evaluated)."""
        runner.eval_results = scores or {}
        conn = connect(db_file)
        for a in AGENTS:
            ws = tmp_path / f"{run_id}-{a}-workspace.tar"
            ws.write_bytes(b"tar")
            runner.exit(run_id, a, 0)
            append_event(conn, experiment_id="e", run_id=run_id, agent_id=a, source="runner",
                         type="agent.container_exited",
                         payload={"artifacts": {"workspace": {"path": str(ws)}}})  # fmt: skip
        conn.close()
        manager.tick()
        manager.tick()

    return manager, runner, experiment, finish, tmp_path


def inputs(runner, run_id, agent):
    return runner.containers[(run_id, agent)]["spec"].inputs


def test_each_generation_starts_from_its_predecessors_files(lab, db_file):
    manager, runner, experiment, finish, tmp = lab
    exp = experiment(world={"spaces": [{"name": "team", "members": ["*"]}]})
    runs = [r["id"] for r in manager.create_runs(exp["id"], 3, "generations")]
    assert [manager.get_run(r)["series"]["parent"] for r in runs] == [None, runs[0], runs[1]]
    manager.tick()
    assert [manager.get_run(r)["state"] for r in runs] == ["running", "queued", "queued"]
    assert inputs(runner, runs[0], "agent-1") == ()
    assert INHERIT_NOTE not in runner.containers[(runs[0], "agent-1")]["spec"].task["goal"]
    conn = connect(db_file)
    conn.execute("INSERT INTO shared_files (run_id, space, path, version, content, size, sha256,"
                 " agent_id, created_at) VALUES (?, 'team', 'notes.md', 1, ?, 2, 'x', 'agent-2', 'now')",
                 (runs[0], b"hi"))  # fmt: skip
    conn.close()
    finish(runs[0])
    assert manager.get_run(runs[1])["state"] == "running"
    for a in AGENTS:  # "same": each agent gets its own predecessor's workspace, at /
        assert inputs(runner, runs[1], a) == (("/", str(tmp / f"{runs[0]}-{a}-workspace.tar")),)
        assert runner.containers[(runs[1], a)]["spec"].task["goal"].endswith(INHERIT_NOTE)
    conn = connect(db_file)
    copied = conn.execute("SELECT path, content, agent_id FROM shared_files WHERE run_id = ?",
                          (runs[1],)).fetchall()  # fmt: skip
    event = read_events(conn, run_id=runs[1], type="run.inherited").events[0].payload
    conn.close()
    assert [(r["path"], bytes(r["content"]), r["agent_id"]) for r in copied] == [
        ("notes.md", b"hi", "agent-2")
    ]
    assert event["from"] == runs[0] and event["generation"] == 2 and event["shared_files"] == 1
    assert event["workspaces"] == {"agent-1": "agent-1", "agent-2": "agent-2"}


def test_selection_everyone_inherits_from_the_best(lab, db_file):
    manager, runner, experiment, finish, tmp = lab
    exp = experiment(evaluation={"suite": "intervals", "aggregate": "any"})
    first, second = (r["id"] for r in manager.create_runs(exp["id"], 2, "generations", "best"))
    manager.tick()
    finish(first, {"agent-1": (3, 14), "agent-2": (11, 14)})
    assert manager.get_run(second)["state"] == "running"  # started only after the evaluation
    best = str(tmp / f"{first}-agent-2-workspace.tar")
    assert inputs(runner, second, "agent-1") == inputs(runner, second, "agent-2") == (("/", best),)
    conn = connect(db_file)
    event = read_events(conn, run_id=second, type="run.inherited").events[0].payload
    conn.close()
    assert event["selected"] == "agent-2" and event["inherit"] == "best"


def test_validation(lab):
    manager, runner, experiment, finish, tmp = lab
    with pytest.raises(ManagerError, match="inherit"):
        manager.create_runs(experiment()["id"], 2, "generations", "richest")
