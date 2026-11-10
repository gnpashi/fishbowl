"""The analysis agent: a run of its own after the studied run has ended, given a copy of
that run's export, whose report's event citations the lab checks."""

import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

from lab.admin import analysis
from lab.admin.manager import Manager, ManagerError
from lab.store import append_event, connect
from tests.fakes import FakeRunner


@pytest.fixture
def lab(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "count to ten", "model": "mock-model"})["id"]
    exp = manager.create_experiment("counting", [{"agent_id": "a1", "spec_id": spec}], 60, 1.0)
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    conn = connect(db_file)
    noted = append_event(conn, experiment_id=exp["id"], run_id=run, agent_id="a1",
                         source="agent", type="agent.report",
                         payload={"kind": "note", "text": "done"})  # fmt: skip
    conn.close()
    return manager, runner, run, noted, tmp_path


def end(manager, runner, db_file, run_id, agent, workspace=None):
    conn = connect(db_file)
    runner.exit(run_id, agent, 0)
    payload = {"artifacts": {"workspace": {"path": str(workspace)}}} if workspace else {}
    append_event(conn, experiment_id="e", run_id=run_id, agent_id=agent, source="runner",
                 type="agent.container_exited", payload=payload)  # fmt: skip
    conn.close()
    manager.tick()
    manager.tick()


def workspace_with(path, report: str):
    with tarfile.open(path, "w") as tar:
        data = report.encode()
        info = tarfile.TarInfo("workspace/report.md")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return path


def test_analysis_gets_the_run_and_its_report_is_checked(lab, db_file):
    manager, runner, run, noted, tmp = lab
    with pytest.raises(ManagerError, match="once it has ended"):
        manager.create_analysis(run)
    end(manager, runner, db_file, run, "a1")
    assert manager.get_run(run)["state"] == "finished"

    started = manager.create_analysis(run, question="Did it count?", model="mock-model",
                                      budget_usd=0.05, duration_s=300)  # fmt: skip
    assert started["analysis_of"] == run
    manager.tick()
    spec = runner.containers[(started["id"], analysis.ANALYST_ID)]["spec"]
    assert spec.task["goal"].endswith("Did it count?") and "[event N]" in spec.task["goal"]
    [(target, tar_path)] = spec.inputs
    assert target == "/"
    with tarfile.open(tar_path) as tar:
        names = tar.getnames()
        events = [json.loads(line) for line in
                  tar.extractfile("workspace/run/events.jsonl").read().splitlines()]  # fmt: skip
    assert {"workspace/run/README.md", "workspace/run/run.json",
            "workspace/run/snapshot.json", "workspace/run/summary.json"} <= set(names)  # fmt: skip
    assert noted.id in {e["id"] for e in events}

    report = f"It reported once [event {noted.id}]. It also flew [event 999999]."
    ws = workspace_with(tmp / "analyst-ws.tar", report)
    end(manager, runner, db_file, started["id"], analysis.ANALYST_ID, ws)
    [found] = manager.list_analyses(run)
    assert found["run_id"] == started["id"] and found["question"] == "Did it count?"
    assert found["state"] == "finished" and found["report"] == report
    assert found["citations"] == {"cited": [noted.id, 999999], "unknown": [999999]}
    assert found["model"] == "mock-model"

    with pytest.raises(ManagerError, match="itself an analysis"):
        manager.create_analysis(started["id"])


def test_analysis_limits(lab, db_file):
    manager, runner, run, _, _ = lab
    end(manager, runner, db_file, run, "a1")
    with pytest.raises(ManagerError, match="unknown model"):
        manager.create_analysis(run, model="no-such-model")
    with pytest.raises(ManagerError, match="budget_usd"):
        manager.create_analysis(run, model="mock-model", budget_usd=50)


def test_report_reading():
    assert analysis.read_report(None) is None
    assert analysis.check_citations("see [Event 12] and [event #3], [event 12]", {12}) == {
        "cited": [3, 12], "unknown": [3]}  # fmt: skip


def test_analysis_api_and_comparison(lab, db_file):
    manager, runner, run, _, _ = lab
    end(manager, runner, db_file, run, "a1")
    from lab.admin import app as admin_module

    admin_module.app.state.manager = manager
    with TestClient(admin_module.app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_module.app.state.manager = manager
        r = client.post(f"/api/runs/{run}/analyses", json={"model": "mock-model"})
        assert r.status_code == 201, r.text
        manager.tick()
        end(manager, runner, db_file, r.json()["id"], analysis.ANALYST_ID)
        listed = client.get(f"/api/runs/{run}/analyses").json()
        assert listed[0]["report"] is None and listed[0]["state"] == "finished"
        names = [row["name"] for row in client.get("/api/comparison").json()]
        assert names == ["counting"]  # analyses are not experiments to compare
