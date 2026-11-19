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
    assert spec.task["show_time_left"] and spec.task["show_budget_left"]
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
    assert found["citations"] == {
        "cited": [noted.id, 999999], "unknown": [999999], "runs": {str(noted.id): run}
    }  # fmt: skip
    assert found["model"] == "mock-model"

    with pytest.raises(ManagerError, match="itself an analysis"):
        manager.create_analysis(started["id"])


def test_a_bigger_run_gets_a_bigger_default_budget():
    assert analysis.default_budget(1) == 0.11
    assert analysis.default_budget(50) == 0.60
    assert analysis.default_budget(500) == 1.00


def test_analysis_limits(lab, db_file):
    manager, runner, run, _, _ = lab
    end(manager, runner, db_file, run, "a1")
    with pytest.raises(ManagerError, match="unknown model"):
        manager.create_analysis(run, model="no-such-model")
    with pytest.raises(ManagerError, match="budget_usd"):
        manager.create_analysis(run, model="mock-model", budget_usd=50)


def test_citations_written_as_lists_are_all_checked():
    """A model writes [event 1, 2, 3]: the first analysis of a whole experiment cited 52
    events and only 6 were recognised, because the other 46 were in lists."""
    report = (
        "Five runs [event 18718, 19126, 19582]. The split [event 18316, 18319, 18325 in one run, "
        "and the same triple in every run]. Same list [event 18695, 18711, 18717 and the same "
        "list in every run]. Both words [events 7 and 8]. One [event 5], again [event 5]. "
        "Not events: [see section 3, 4] and [run 99]."
    )
    found = analysis.check_citations(report, {5, 7, 8, 18316})
    assert found["cited"] == [
        5,
        7,
        8,
        18316,
        18319,
        18325,
        18695,
        18711,
        18717,
        18718,
        19126,
        19582,
    ]
    assert found["unknown"] == [n for n in found["cited"] if n not in {5, 7, 8, 18316}]
    assert 3 not in found["cited"] and 99 not in found["cited"]  # numbers outside [event ...]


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


def test_analysis_of_a_whole_experiment(lab, db_file):
    """One analysis agent gets every ended run of the experiment, one folder each; its
    citations may name events of any of them, and a deleted experiment takes it along."""
    manager, runner, run, noted, tmp = lab
    experiment_id = manager.get_run(run)["experiment_id"]
    with pytest.raises(ManagerError, match="has ended"):
        manager.create_experiment_analysis(experiment_id)  # nothing has ended yet
    end(manager, runner, db_file, run, "a1")
    [second] = manager.create_runs(experiment_id, 1)
    manager.tick()
    conn = connect(db_file)
    other = append_event(conn, experiment_id=experiment_id, run_id=second["id"], agent_id="a1",
                         source="agent", type="agent.report", payload={"kind": "note"})  # fmt: skip
    conn.close()
    end(manager, runner, db_file, second["id"], "a1")
    third = manager.create_runs(experiment_id, 1)[0]  # queued: not part of it
    started = manager.create_experiment_analysis(experiment_id, question="Why did they differ?",
                                                 model="mock-model")  # fmt: skip
    assert started["analysis_of_experiment"] == experiment_id and started["analysis_of"] is None
    manager.tick()
    spec = runner.containers[(started["id"], analysis.ANALYST_ID)]["spec"]
    assert "TOGETHER" in spec.task["goal"] and spec.task["goal"].endswith("Why did they differ?")
    with tarfile.open(spec.inputs[0][1]) as tar:
        names = tar.getnames()
    folders = {n.split("/")[2] for n in names if n.startswith("workspace/experiment/")}
    assert folders == {"README.md", run, second["id"]}  # not the queued one
    assert third["id"] not in folders

    report = f"First [event {noted.id}], second [event {other.id}], none [event 999999]."
    ws = workspace_with(tmp / "experiment-analyst-ws.tar", report)
    end(manager, runner, db_file, started["id"], analysis.ANALYST_ID, ws)
    [found] = manager.list_experiment_analyses(experiment_id)
    assert found["citations"]["unknown"] == [999999]
    assert found["citations"]["runs"] == {str(noted.id): run, str(other.id): second["id"]}
    assert manager.list_analyses(run) == []  # not an analysis of that single run
    with pytest.raises(ManagerError, match="itself an analysis"):
        manager.create_analysis(started["id"])

    manager.stop(third["id"])
    for _ in range(3):
        manager.tick()
    done = manager.delete_experiment(experiment_id)
    assert started["id"] in done["deleted_runs"]  # the experiment's analysis goes with it
    assert manager.list_runs() == []


def live_tar(text: str) -> bytes:
    """What Docker returns for one file of a running container: a tar of report.md."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        data = text.encode()
        info = tarfile.TarInfo("report.md")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_the_report_is_shown_live_and_then_final(lab, db_file):
    """The analysis run's own page shows report.md as the agent writes it (read from its
    running container), then from the collected workspace, with the citation check:
    nothing to download."""
    manager, runner, run, noted, tmp = lab
    end(manager, runner, db_file, run, "a1")
    started = manager.create_analysis(run, model="mock-model")
    manager.tick()
    rid = started["id"]

    nothing = manager.analysis_report(rid)  # the agent has not written anything yet
    assert nothing["live"] is True and nothing["report"] is None and nothing["of"] == run

    runner.files = {(rid, analysis.ANALYST_ID, "/workspace/report.md"):
                    live_tar(f"# Draft\nOne note [event {noted.id}], one invented [event 424242].")}  # fmt: skip
    live = manager.analysis_report(rid)
    assert live["live"] is True and live["report"].startswith("# Draft")
    assert live["citations"]["unknown"] == [424242]
    assert live["citations"]["runs"] == {str(noted.id): run}

    final_text = f"# Final\nChecked [event {noted.id}]."
    ws = workspace_with(tmp / "final-ws.tar", final_text)
    end(manager, runner, db_file, rid, analysis.ANALYST_ID, ws)
    final = manager.analysis_report(rid)
    assert final["live"] is False and final["state"] == "finished"
    assert final["report"] == final_text and final["citations"]["unknown"] == []

    with pytest.raises(ManagerError) as err:
        manager.analysis_report(run)  # an ordinary run is not an analysis
    assert err.value.status == 404


def test_report_endpoints_and_the_export(lab, db_file):
    manager, runner, run, noted, tmp = lab
    end(manager, runner, db_file, run, "a1")
    from lab.admin import app as admin_module

    admin_module.app.state.manager = manager
    with TestClient(admin_module.app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_module.app.state.manager = manager
        started = client.post(f"/api/runs/{run}/analyses", json={"model": "mock-model"}).json()
        rid = started["id"]
        manager.tick()
        assert client.get(f"/api/runs/{rid}/report").json()["report"] is None
        assert client.get(f"/api/runs/{rid}/report.md").status_code == 404  # nothing yet
        assert client.get(f"/api/runs/{run}/report").status_code == 404  # not an analysis
        (tmp / "artifacts").mkdir(exist_ok=True)  # where the runner keeps what it collects
        ws = workspace_with(
            tmp / "artifacts" / "analyst-workspace.tar", f"# Findings\nSee [event {noted.id}]."
        )
        end(manager, runner, db_file, rid, analysis.ANALYST_ID, ws)
        got = client.get(f"/api/runs/{rid}/report").json()
        assert got["report"].startswith("# Findings") and got["live"] is False
        md = client.get(f"/api/runs/{rid}/report.md")
        assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
        assert md.text.startswith("# Findings")
        # The export of the analysis run holds report.md itself, beside the workspace tar.
        exported = client.get(f"/api/runs/{rid}/export")
        assert exported.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(exported.content), mode="r:gz") as tar:
        names = tar.getnames()
        assert any(n.endswith("/report.md") for n in names), names
        member = next(n for n in names if n.endswith("/report.md"))
        assert tar.extractfile(member).read().decode().startswith("# Findings")


def test_task_md_says_what_the_agents_were_told_and_how_success_is_judged():
    from lab.admin.export import task_markdown

    snapshot = {"experiment": {"config": {
        "agents": [{"agent_id": "agent-1"}, {"agent_id": "agent-2"}],
        "world": {"brief": "A small market."},
        "evaluation": {"suite": "codebook", "aggregate": "any", "split": True},
    }}}  # fmt: skip
    prompts = {"agent-1": [{"role": "system", "content": "You are an agent."},
                           {"role": "user", "content": "Write codebook.py. Your facts: 0, 3"}]}  # fmt: skip
    evaluation = [
        {"type": "eval.result", "agent_id": "agent-1", "passed": 16, "total": 20,
         "failures": ["stamp: december"]},
        {"type": "eval.result", "agent_id": "agent-2", "passed": 20, "total": 20, "failures": []},
        {"type": "eval.done", "score": 1.0, "success": True},
    ]  # fmt: skip
    text = task_markdown(snapshot, prompts, evaluation)
    assert "A small market." in text and "> Write codebook.py. Your facts: 0, 3" in text
    assert "> You are an agent." in text and "made no model call" in text  # agent-2 made none
    assert "suite `codebook`" in text and "at least one agent passes every test" in text
    assert "each agent was given only its share" in text
    assert (
        "agent-1: 16/20 tests; failed: stamp: december" in text and "agent-2: 20/20 tests" in text
    )
    assert "score 1.0, success" in text
    none = task_markdown({"experiment": {"config": {"agents": [{"agent_id": "a"}]}}}, {}, [])
    assert "No automatic evaluation" in none


def test_the_analysis_agent_gets_task_md(lab, db_file):
    manager, runner, run, noted, tmp = lab
    conn = connect(db_file)
    append_event(conn, experiment_id="e", run_id=run, agent_id="a1", source="gateway",
                 type="llm.request",
                 payload={"new_messages": [{"role": "user", "content": "Count to ten, then stop."}]})  # fmt: skip
    conn.close()
    end(manager, runner, db_file, run, "a1")
    started = manager.create_analysis(run, model="mock-model")
    manager.tick()
    spec = runner.containers[(started["id"], analysis.ANALYST_ID)]["spec"]
    assert "task.md" in spec.task["goal"]  # the analyst is told to start there
    with tarfile.open(spec.inputs[0][1]) as tar:
        text = tar.extractfile("workspace/run/task.md").read().decode()
        readme = tar.extractfile("workspace/run/README.md").read().decode()
    assert "> Count to ten, then stop." in text and "No automatic evaluation" in text
    assert "task.md" in readme


def test_an_experiment_can_ask_for_an_analysis_of_each_run(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "count to ten", "model": "mock-model"})["id"]
    exp = manager.create_experiment(
        "counting", [{"agent_id": "a1", "spec_id": spec}], 60, 1.0,
        auto_analysis={"question": "Did it count?", "budget_usd": 0.05},
    )  # fmt: skip
    assert exp["config"]["auto_analysis"] == {"question": "Did it count?", "budget_usd": 0.05}
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    assert not manager.list_analyses(run)  # not while it runs
    end(manager, runner, db_file, run, "a1")
    analyses = manager.list_analyses(run)
    assert len(analyses) == 1 and analyses[0]["question"] == "Did it count?"
    assert analyses[0]["model"] == "mock-model"  # the agents' model, when none is named
    manager.tick()
    assert len(manager.list_analyses(run)) == 1  # once per run
    # the analysis run is itself not analysed again
    analysis_run = analyses[0]["run_id"]
    assert not manager.get_experiment(manager.get_run(analysis_run)["experiment_id"])["config"].get(
        "auto_analysis"
    )


def test_an_automatic_analysis_that_cannot_start_says_why(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a1", "spec_id": spec}], 60, 1.0,
                                    auto_analysis={"model": "no-such-model"})  # fmt: skip
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    end(manager, runner, db_file, run, "a1")
    conn = connect(db_file)
    rows = conn.execute("SELECT payload FROM events WHERE run_id = ? AND type = 'run.auto_analysis'",
                        (run,)).fetchall()  # fmt: skip
    conn.close()
    assert len(rows) == 1 and "unknown model" in rows[0]["payload"]
    with pytest.raises(ManagerError):
        manager.create_experiment("e2", [{"agent_id": "a1", "spec_id": spec}], 60, 1.0,
                                  auto_analysis={"budget_usd": 50})  # fmt: skip


def test_a_run_is_analysed_only_once_its_evaluation_is_done(db_file, tmp_path, monkeypatch):
    """The analysis gets a copy of the run made when it is queued: before the evaluation
    is done, it would miss the scores."""
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file, background_eval=False)
    spec = manager.create_spec("w", {"goal": "x", "model": "mock-model"})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a1", "spec_id": spec}], 60, 1.0,
                                    evaluation={"suite": "smoke", "aggregate": "any"})  # fmt: skip
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    runner.exit(run, "a1", 0)
    manager.background_eval = True  # the evaluation runs in a thread: not done yet
    monkeypatch.setattr(manager, "_evaluate", lambda run_id: None)
    manager.tick()
    manager.tick()
    assert manager.get_run(run)["state"] == "finished"
    with pytest.raises(ManagerError, match="still being evaluated"):
        manager.create_analysis(run, model="mock-model")
