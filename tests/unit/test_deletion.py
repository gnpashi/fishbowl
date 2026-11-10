"""Deleting runs and experiments hides them (events stay: they are append-only), only
once they have ended; more runs of an experiment get new seeds."""

import pytest

from lab.admin.manager import Manager, ManagerError
from lab.store import connect, read_events
from tests.fakes import FakeRunner


@pytest.fixture
def lab(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec}], 60, 1.0, seed=100)
    return manager, runner, exp, db_file


def end(manager, runner, run_id):
    runner.exit(run_id, "a", 0)
    manager.tick()
    manager.tick()


def test_more_runs_join_the_experiment_with_new_seeds(lab):
    manager, _, exp, _ = lab
    first = manager.create_runs(exp["id"], 3, "sequential")
    more = manager.create_runs(exp["id"], 2, "sequential")
    single = manager.create_runs(exp["id"], 1)
    runs = manager.list_runs()
    assert {r["experiment_id"] for r in runs} == {exp["id"]} and len(runs) == 6
    seeds = [r["seed"] for r in first + more + single]
    assert seeds == [100, 101, 102, 103, 104, 105]


def test_delete_a_run(lab):
    manager, runner, exp, db_file = lab
    [run] = manager.create_runs(exp["id"], 1)
    manager.tick()
    with pytest.raises(ManagerError, match="stop it first") as err:
        manager.delete_run(run["id"])
    assert err.value.status == 409
    end(manager, runner, run["id"])
    assert manager.delete_run(run["id"])["deleted_runs"] == [run["id"]]
    assert manager.list_runs() == []
    with pytest.raises(ManagerError) as gone:
        manager.get_run(run["id"])
    assert gone.value.status == 404
    with pytest.raises(ManagerError):
        manager.delete_run(run["id"])
    assert manager.get_experiment(exp["id"])  # the experiment stays, without runs
    conn = connect(db_file)
    assert read_events(conn, run_id=run["id"]).events  # the record is kept
    conn.close()


def test_delete_an_experiment_and_its_runs(lab):
    manager, runner, exp, _ = lab
    other = manager.create_experiment("other", exp["config"]["agents"], 60, 1.0)
    runs = manager.create_runs(exp["id"], 2, "sequential")
    [keep] = manager.create_runs(other["id"], 1)
    manager.tick()
    with pytest.raises(ManagerError, match="stop it first"):
        manager.delete_experiment(exp["id"])
    manager.stop(runs[0]["id"])
    manager.stop(runs[1]["id"])
    for _ in range(3):
        manager.tick()
    manager.delete_experiment(exp["id"])
    assert [e["id"] for e in manager.list_experiments()] == [other["id"]]
    assert [r["id"] for r in manager.list_runs()] == [keep["id"]]
    with pytest.raises(ManagerError):
        manager.get_experiment(exp["id"])
    with pytest.raises(ManagerError):
        manager.create_runs(exp["id"], 1)


def test_deleting_a_run_deletes_its_analyses(lab, tmp_path):
    manager, runner, exp, _ = lab
    [run] = manager.create_runs(exp["id"], 1)
    manager.tick()
    end(manager, runner, run["id"])
    analysis = manager.create_analysis(run["id"], model="mock-model")
    with pytest.raises(ManagerError, match="stop it first"):
        manager.delete_run(run["id"])  # its analysis is still queued
    manager.stop(analysis["id"])
    manager.tick()
    done = manager.delete_run(run["id"])
    assert set(done["deleted_runs"]) == {run["id"], analysis["id"]}
    assert manager.list_runs() == []
    assert [e["id"] for e in manager.list_experiments()] == [exp["id"]]  # not the analysis's
