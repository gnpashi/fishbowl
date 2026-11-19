"""The planner: a request in plain words (and analysts' reports) in, a design (YAML) out,
checked by the lab while the planner works; it never creates or starts anything."""

import io
import json
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lab.admin import analysis, planner
from lab.admin.manager import ManagerError
from lab.store import connect, read_events
from tests.unit.test_analysis import end, lab, workspace_with  # noqa: F401  (fixture)

GOOD = Path(__file__).resolve().parents[2] / "designs" / "crowd-2.yaml"


def tar_of(path: str, text: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        data = text.encode()
        info = tarfile.TarInfo(path.rsplit("/", 1)[-1])
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def workspace(path: Path, files: dict[str, str]) -> Path:
    with tarfile.open(path, "w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"workspace/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def brief(spec) -> dict[str, str]:
    [(target, tar_path)] = spec.inputs
    assert target == "/"
    with tarfile.open(tar_path) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar if m.isfile()}


def an_analysis_with_a_report(manager, runner, db_file, run, tmp) -> str:
    end(manager, runner, db_file, run, "a1")
    started = manager.create_analysis(run, model="mock-model", budget_usd=0.05)
    manager.tick()
    ws = workspace_with(tmp / "analyst.tar", "# Report\n\nThe agents ran out of steps.")
    end(manager, runner, db_file, started["id"], analysis.ANALYST_ID, ws)
    return started["id"]


def test_the_planner_gets_its_brief_and_never_starts_anything(lab, db_file):  # noqa: F811
    manager, runner, run, _, tmp = lab
    report_run = an_analysis_with_a_report(manager, runner, db_file, run, tmp)
    experiments_before = len(manager.list_experiments())

    plan = manager.create_plan("Fifty agents in a ring; compare with one channel.",
                               reports=[report_run], model="mock-model")  # fmt: skip
    assert plan["plan"] is True and plan["state"] == "queued"
    assert len(manager.list_experiments()) == experiments_before + 1  # its own, only
    manager.tick()
    spec = runner.containers[(plan["id"], planner.PLANNER_ID)]["spec"]
    assert spec.task["show_budget_left"] and spec.task["show_time_left"]
    assert "/workspace/design.yaml" in spec.task["goal"]
    files = brief(spec)
    base = planner.INPUT_FOLDER
    assert "Fifty agents in a ring" in files[f"{base}/request.md"]
    assert "ran out of steps" in files[f"{base}/reports/{report_run}.md"]
    assert f"{base}/examples/crowd-2.yaml" in files
    assert "max_steps" in files[f"{base}/format.md"]
    suites = [n for n in files if n.startswith(f"{base}/suites/")]
    assert f"{base}/suites/codebook.md" in suites
    # The suites' hidden tests are never in the brief.
    assert not any("hidden" in n or "check.py" in n for n in files)
    assert all("FISHBOWL_RESULT" not in text for text in files.values())
    assert "mock-model" not in files[f"{base}/models.md"]  # fake models are not offered
    # Nothing but its own run was created or started.
    assert {r["id"] for r in manager.list_runs() if r["state"] != "finished"} == {plan["id"]}


def test_the_lab_checks_the_design_while_the_planner_works(lab, db_file, monkeypatch):  # noqa: F811
    manager, runner, _, _, _ = lab
    monkeypatch.setattr(planner, "CHECK_EVERY_S", 0)
    plan = manager.create_plan("A small test.", model="mock-model")
    manager.tick()
    key = (plan["id"], planner.PLANNER_ID, "/workspace/design.yaml")
    runner.files = {key: tar_of("design.yaml", "name: x\ngroups: 3\n")}
    manager.tick()
    manager.tick()  # unchanged: not checked or sent again
    runner.files = {key: tar_of("design.yaml", GOOD.read_text())}
    manager.tick()
    conn = connect(db_file)
    checks = [
        e.payload for e in read_events(conn, run_id=plan["id"]).events if e.type == "plan.checked"
    ]
    sent = [
        e.payload for e in read_events(conn, run_id=plan["id"]).events if e.type == "message.sent"
    ]
    inbox = conn.execute("SELECT sender, recipient, text FROM messages WHERE run_id = ?",
                         (plan["id"],)).fetchall()  # fmt: skip
    conn.close()
    assert [c["ok"] for c in checks] == [False, True]
    assert any("groups" in e for e in checks[0]["errors"])
    assert [m["to"] for m in sent] == [[planner.PLANNER_ID]] * 2
    assert [(r["sender"], r["recipient"]) for r in inbox] == [("system", planner.PLANNER_ID)] * 2
    assert "NOT valid" in inbox[0]["text"] and "valid. 50 agents" in inbox[1]["text"]

    live = manager.plan_result(plan["id"])
    assert live["live"] and live["check"]["ok"] and live["check"]["agents"] == 50


def test_the_result_once_it_ends_and_a_revision(lab, db_file, tmp_path):  # noqa: F811
    manager, runner, _, _, _ = lab
    plan = manager.create_plan("A small test.", model="mock-model")
    manager.tick()
    ws = workspace(tmp_path / "planner.tar", {"design.yaml": "name: x\n", "notes.md": "# Why"})
    end(manager, runner, db_file, plan["id"], planner.PLANNER_ID, ws)
    got = manager.plan_result(plan["id"])
    assert not got["live"] and got["design"] == "name: x\n" and got["notes"] == "# Why"
    assert got["check"]["ok"] is False and got["request"] == "A small test."

    again = manager.create_plan(revise_of=plan["id"], feedback="Use 10 agents.", model="mock-model")
    manager.tick()
    files = brief(runner.containers[(again["id"], planner.PLANNER_ID)]["spec"])
    base = planner.INPUT_FOLDER
    assert "A small test." in files[f"{base}/request.md"]  # the request is kept
    assert files[f"{base}/previous/design.yaml"] == "name: x\n"
    assert "NOT valid" in files[f"{base}/previous/check.md"]
    assert "Use 10 agents." in files[f"{base}/previous/feedback.md"]
    assert manager.plan_result(again["id"])["revise_of"] == plan["id"]


def test_limits(lab, db_file):  # noqa: F811
    manager, runner, run, _, _ = lab
    with pytest.raises(ManagerError, match="empty"):
        manager.create_plan("   ", model="mock-model")
    with pytest.raises(ManagerError, match="not an analysis"):
        manager.create_plan("x", reports=[run], model="mock-model")  # a run, not a report
    plan = manager.create_plan("x", model="mock-model")
    with pytest.raises(ManagerError, match="still working"):
        manager.create_plan(revise_of=plan["id"], model="mock-model")
    with pytest.raises(ManagerError, match="not a planner"):
        manager.plan_result(run)


def test_the_check_is_new_runs_check():
    assert planner.check(None) is None
    good = planner.check(GOOD.read_text())
    assert good["ok"] and good["agents"] == 50 and good["duration_s"] == 1500
    bad = planner.check("name: [unclosed")
    assert bad["ok"] is False and bad["errors"]
    assert "valid" in planner.check_message(good) and "NOT valid" in planner.check_message(bad)


def test_the_api(lab, db_file, monkeypatch):  # noqa: F811
    from lab.admin.app import app

    manager, runner, run, _, tmp = lab
    report_run = an_analysis_with_a_report(manager, runner, db_file, run, tmp)
    app.state.manager = manager
    with TestClient(app) as client:
        app.state.manager = manager
        h = {"X-Fishbowl-Request": "1"}
        assert [r["id"] for r in client.get("/api/reports").json()] == [report_run]
        made = client.post("/api/plans", json={"request": "Ten agents.", "reports": [report_run],
                                               "model": "mock-model"}, headers=h)  # fmt: skip
        assert made.status_code == 201, made.text
        plan_id = made.json()["id"]
        assert [p["id"] for p in client.get("/api/plans").json()] == [plan_id]
        got = client.get(f"/api/runs/{plan_id}/plan").json()
        assert got["request"] == "Ten agents." and got["reports"] == [report_run]
        assert client.get(f"/api/runs/{run}/plan").status_code == 404
        assert client.post("/api/plans", json={"request": ""}, headers=h).status_code == 422
        # A planner's experiment is not compared with real ones.
        names = [e["name"] for e in client.get("/api/comparison").json()]
        assert not any(n.startswith("plan:") for n in names)
        assert json.dumps(got)  # plain JSON
