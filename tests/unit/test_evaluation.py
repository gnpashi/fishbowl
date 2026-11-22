"""Stage 10: evaluation with hidden tests, metrics and the comparison of experiments."""

import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

from lab.admin.manager import Manager, ManagerError
from lab.admin.metrics import stats
from lab.eval.suites import load_suites
from lab.runner.evaluator import build_inputs, parse_result
from lab.store import append_event, connect, read_events
from tests.fakes import FakeRunner


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def manager(runner, db_file):
    return Manager(runner, db_path=db_file, background_eval=False)


def finish(manager, runner, run_id, agents, db_file, workspaces=None):
    """Let the agents exit (recording their collected workspaces) and the run end."""
    conn = connect(db_file)
    for a in agents:
        runner.exit(run_id, a, 0)
        if workspaces and a in workspaces:
            append_event(conn, experiment_id="e", run_id=run_id, agent_id=a, source="runner",
                         type="agent.container_exited",
                         payload={"artifacts": {"workspace": {"path": str(workspaces[a])}}})  # fmt: skip
    conn.close()
    manager.tick()  # agents exited → run stopping/finished
    manager.tick()  # finished → evaluated (inline in tests)


def experiment(manager, agents=("agent-1", "agent-2"), aggregate="any", **kw):
    spec = manager.create_spec("w", {"goal": "solve", "model": "mock-model"})["id"]
    return manager.create_experiment(
        "eval", [{"agent_id": a, "spec_id": spec} for a in agents], 60, 1.0,
        evaluation={"suite": "intervals", "aggregate": aggregate}, **kw,
    )  # fmt: skip


def test_suites_are_found_and_hidden_tests_stay_out_of_the_agent_image():
    suites = load_suites()
    assert {"smoke", "intervals"} <= set(suites)
    assert "merge(intervals)" in suites["intervals"].task
    assert (suites["intervals"].hidden_dir / "run_tests.py").is_file()
    # The agent image is built from agent/ only: no suite file can be in it.
    from pathlib import Path

    agent_dir = Path(__file__).resolve().parents[2] / "agent"
    assert not list(agent_dir.rglob("run_tests.py")) and not list(agent_dir.rglob("suite.yaml"))


def test_a_finished_run_is_evaluated_per_agent(manager, runner, db_file, tmp_path):
    runner.eval_results = {"agent-1": (12, 14), "agent-2": (14, 14)}
    run = manager.create_run(experiment(manager)["id"])["id"]
    manager.tick()
    assert manager.get_run(run)["evaluation"]["status"] == "pending"
    ws = tmp_path / "agent-1-workspace.tar"
    ws.write_bytes(b"")
    finish(manager, runner, run, ["agent-1", "agent-2"], db_file, {"agent-1": ws})
    evaluation = manager.get_run(run)["evaluation"]
    assert evaluation["status"] == "done"
    assert evaluation["success"] is True and evaluation["score"] == 1.0  # "any": agent-2 passed
    assert evaluation["agents"]["agent-1"] == {
        "passed": 12,
        "total": 14,
        "score": 12 / 14,
        "success": False,
    }
    calls = [c[1] for c in runner.calls if c[0] == "evaluate"]
    assert [(c[1], c[2], c[3]) for c in calls] == [
        ("agent-1", "intervals", ws),
        ("agent-2", "intervals", None),
    ]
    conn = connect(db_file)
    types = [
        e.type
        for e in read_events(conn, run_id=run, limit=1000).events
        if e.type.startswith("eval.")
    ]
    conn.close()
    assert types == ["eval.started", "eval.result", "eval.result", "eval.done"]
    manager.tick()  # evaluated once only
    assert len([c for c in runner.calls if c[0] == "evaluate"]) == 2


@pytest.mark.parametrize(
    ("aggregate", "score", "success"), [("all", 12 / 14, False), ("mean", 13 / 14, False)]
)
def test_aggregates(manager, runner, db_file, aggregate, score, success):
    runner.eval_results = {"agent-1": (12, 14), "agent-2": (14, 14)}
    run = manager.create_run(experiment(manager, aggregate=aggregate)["id"])["id"]
    manager.tick()
    finish(manager, runner, run, ["agent-1", "agent-2"], db_file)
    evaluation = manager.get_run(run)["evaluation"]
    assert (
        evaluation["score"] == pytest.approx(score, abs=1e-4) and evaluation["success"] is success
    )


def test_shared_files_reach_the_evaluator(manager, runner, db_file):
    spec = manager.create_spec("w", {"goal": "solve", "model": "mock-model"})["id"]
    exp = manager.create_experiment(
        "eval", [{"agent_id": "agent-1", "spec_id": spec}], 60, 1.0,
        world={"spaces": [{"name": "team", "members": ["*"]}]}, evaluation={"suite": "intervals"},
    )  # fmt: skip
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    conn = connect(db_file)
    conn.execute("INSERT INTO shared_files (run_id, space, path, version, content, size, sha256,"
                 " agent_id, created_at) VALUES (?, 'team', 'solution.py', 1, ?, 4, 'x', 'agent-1', 'now')",
                 (run, b"pass"))  # fmt: skip
    conn.close()
    finish(manager, runner, run, ["agent-1"], db_file)
    shared = next(c[1][4] for c in runner.calls if c[0] == "evaluate")
    assert shared == {"team/solution.py": b"pass"}


def test_each_agent_is_scored_only_with_the_spaces_it_belongs_to(manager, runner, db_file):
    """A file in a shared space counts for the members of that space only. Every agent
    used to get every space, and the suites take the first copy in name order: in a ring
    with a space per neighbourhood, 30 of 50 agents were scored on hood-0's file."""
    from lab.store import read_events

    agents = ["agent-1", "agent-2", "agent-3"]
    spec = manager.create_spec("w", {"goal": "solve", "model": "mock-model"})["id"]
    exp = manager.create_experiment(
        "eval", [{"agent_id": a, "spec_id": spec} for a in agents], 60, 1.0,
        world={"spaces": [{"name": "hood-0", "members": ["agent-1", "agent-2"]},
                          {"name": "hood-1", "members": ["agent-2", "agent-3"]},
                          {"name": "all", "members": ["*"]}]},
        evaluation={"suite": "intervals"},
    )  # fmt: skip
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    conn = connect(db_file)
    for space in ("hood-0", "hood-1", "all"):
        conn.execute("INSERT INTO shared_files (run_id, space, path, version, content, size,"
                     " sha256, agent_id, created_at) VALUES (?, ?, 'solution.py', 1, ?, 4, 'x',"
                     " 'agent-2', 'now')", (run, space, space.encode()))  # fmt: skip
    conn.close()
    finish(manager, runner, run, agents, db_file)
    given = {c[1][1]: sorted(c[1][4]) for c in runner.calls if c[0] == "evaluate"}
    assert given == {
        "agent-1": ["all/solution.py", "hood-0/solution.py"],
        "agent-2": ["all/solution.py", "hood-0/solution.py", "hood-1/solution.py"],
        "agent-3": ["all/solution.py", "hood-1/solution.py"],
    }
    conn = connect(db_file)
    results = {
        e.agent_id: e.payload for e in read_events(conn, run_id=run, type="eval.result").events
    }
    conn.close()
    assert results["agent-3"]["spaces"] == ["all", "hood-1"]  # recorded with the score


def test_evaluation_validation(manager):
    spec = manager.create_spec("w", {"goal": "x"})["id"]
    agents = [{"agent_id": "a", "spec_id": spec}]
    with pytest.raises(ManagerError, match="unknown evaluation suite"):
        manager.create_experiment("e", agents, 60, 1.0, evaluation={"suite": "nope"})
    with pytest.raises(ManagerError, match="aggregate"):
        manager.create_experiment(
            "e", agents, 60, 1.0, evaluation={"suite": "smoke", "aggregate": "best"}
        )


def test_build_inputs_and_parse_result(tmp_path):
    ws = tmp_path / "w.tar"
    with tarfile.open(ws, "w") as tar:
        for name, data in (
            ("workspace/solution.py", b"x = 1\n"),
            ("../evil", b"no"),
            ("workspace/../../etc/x", b"no"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "t.py").write_text("print(1)")
    with tarfile.open(fileobj=io.BytesIO(build_inputs(ws, {"team/a.md": b"hi"}, hidden))) as tar:
        names = tar.getnames()
        assert {"work/workspace/solution.py", "work/shared/team/a.md", "eval/t.py"} <= set(names)
        assert not any("evil" in n or "etc" in n for n in names)
        assert all(m.uid == 1000 for m in tar.getmembers())
    assert (
        parse_result('noise\nFISHBOWL_RESULT {"passed": 3, "total": 4, "failures": ["x"]}\n', 1)[
            "passed"
        ]
        == 3
    )
    assert parse_result("no line", 0) == {
        "passed": 1,
        "total": 1,
        "failures": [],
        "reported": False,
    }
    forged = parse_result('FISHBOWL_RESULT {"passed": 9, "total": 4}', 0)  # impossible: falls back
    assert forged["total"] == 1
    # What a suite says it scored is kept, short; anything else it prints is not.
    line = json.dumps({"passed": 1, "total": 2, "solution": "/work/shared/hood-1/x.py",
                       "version": "rumour", "modules": {"roman": "roman.py"},
                       "secret": "dropped", "solution_x": "dropped"})  # fmt: skip
    got = parse_result("FISHBOWL_RESULT " + line, 0)
    assert got["solution"] == "/work/shared/hood-1/x.py" and got["version"] == "rumour"
    assert got["modules"] == {"roman": "roman.py"}
    assert "secret" not in got and "solution_x" not in got
    assert len(parse_result('FISHBOWL_RESULT {"passed": 0, "total": 1, "solution": "'
                            + "a" * 5000 + '"}', 0)["solution"]) == 200  # fmt: skip


def test_stats():
    got = stats([1, 0, 1, None])
    assert got["n"] == 3 and got["mean"] == pytest.approx(0.666667)
    assert got["sd"] == pytest.approx(0.57735, abs=1e-5)
    assert stats([]) == {"n": 0, "mean": None, "sd": None, "ci": None}
    assert stats([2.0]) == {"n": 1, "mean": 2.0, "sd": None, "ci": None}


def test_comparison_endpoint(manager, runner, db_file):
    from lab.admin.app import app as admin_app

    a = experiment(manager)
    b = manager.clone_experiment(a["id"], name="isolated twin")
    for exp, results in ((a, [(14, 14), (14, 14)]), (b, [(0, 14), (14, 14)])):
        for res in results:
            runner.eval_results = {"agent-1": res, "agent-2": res}
            run = manager.create_run(exp["id"])["id"]
            manager.tick()
            finish(manager, runner, run, ["agent-1", "agent-2"], db_file)
    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_app.state.manager = manager
        rows = client.get("/api/comparison").json()
        assert client.get("/api/eval-suites").status_code == 200
    by_name = {r["name"]: r for r in rows}
    success = by_name["eval"]["metrics"]["success"]
    assert (success["n"], success["mean"], success["sd"]) == (2, 1.0, 0.0) and success["ci"][
        1
    ] == 1.0
    assert by_name["isolated twin"]["metrics"]["success"]["mean"] == 0.5
    assert by_name["isolated twin"]["metrics"]["success"]["n"] == 2
    assert len(by_name["eval"]["runs"]) == 2 and by_name["eval"]["suite"] == "intervals"


def test_split_facts_between_agents(manager, runner, db_file):
    """With split, each agent's goal is the suite's intro and its share of the facts; no
    agent holds both facts of a function; the shares are frozen in the run's snapshot."""
    spec = manager.create_spec("w", {"goal": "ignored when split", "model": "mock-model"})["id"]
    agents = [{"agent_id": f"agent-{i}", "spec_id": spec} for i in (1, 2, 3)]
    exp = manager.create_experiment("split", agents, 60, 1.0,
                                    evaluation={"suite": "codebook", "split": True})  # fmt: skip
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    goals = {
        a: runner.containers[(run, a)]["spec"].task["goal"]
        for a in ("agent-1", "agent-2", "agent-3")
    }
    assert "ignored when split" not in "".join(goals.values())
    assert (
        "tag(name" in goals["agent-1"] and "A=4" not in goals["agent-1"]
    )  # the rule, not its digits
    assert "A=4" in goals["agent-3"] and "tag(name" not in goals["agent-3"]
    assert all("you hold only" in g for g in goals.values())
    shares = manager.snapshot(run)["split_tasks"]
    held = [set(s["facts"]) for s in shares.values()]
    assert sorted(i for h in held for i in h) == list(range(10))
    assert not any({k, k + 5} <= h for h in held for k in range(5))
    conn = connect(db_file)
    shared = read_events(conn, run_id=run, type="agent.task_share").events
    conn.close()
    assert [e.payload["facts"] for e in shared] == [[0, 3, 6, 9], [1, 4, 7], [2, 5, 8]]
    assert manager.get_run(run)["evaluation"]["split"] is True

    solo = manager.create_experiment("solo", agents[:1], 60, 1.0,
                                     evaluation={"suite": "codebook", "split": True})  # fmt: skip
    run = manager.create_run(solo["id"])["id"]
    manager.tick()
    goal = runner.containers[(run, "agent-1")]["spec"].task["goal"]
    assert "A=4" in goal and "tag(name" in goal and "you hold only" not in goal  # one agent: all

    with pytest.raises(ManagerError, match="no facts"):
        manager.create_experiment(
            "x", agents, 60, 1.0, evaluation={"suite": "smoke", "split": True}
        )


def test_confidence_intervals_and_permutation_tests():
    from lab.admin.metrics import differences, holm, permutation_p

    s = stats([0.5, 0.7, 0.6, 0.8, 0.4])
    assert s["ci"][0] == pytest.approx(0.6 - 2.776 * s["sd"] / 5**0.5, abs=1e-5)
    rate = stats([1, 1, 1, 1, 1], proportion=True)  # 5/5 is not certainty
    assert rate["ci"][1] == 1.0 and rate["ci"][0] == pytest.approx(0.566, abs=1e-3)
    assert permutation_p([1, 1, 1, 1, 1], [0, 0, 0, 0, 0]) == pytest.approx(2 / 252)  # exact
    assert permutation_p([1, 0, 1, 0, 1], [0, 1, 0, 1, 1]) == 1.0
    big = permutation_p(list(range(20)), [x + 10 for x in range(20)])
    assert 0 < big < 0.01  # random shuffles, fixed seed
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    rows = [{"experiment_id": e, "name": e, "runs": [{"score": v, "success": None, "cost_usd": 0.1,
             "elapsed_s": 10} for v in vals]} for e, vals in (("A", [1, 1, 1, 1, 1]), ("B", [0, 0, 0, 0, 0]))]  # fmt: skip
    tests = differences(rows)
    score = next(t for t in tests if t["metric"] == "score")
    assert score["difference"] == -1 and score["p"] == pytest.approx(2 / 252, abs=1e-6)
    assert score["p_adjusted"] >= score["p"]
    assert not any(t["metric"] == "success" for t in tests)  # no values on either side


def test_a_run_whose_evaluation_just_ended_is_not_evaluated_again(manager, runner, db_file):
    """The runs to evaluate are read first; an evaluation thread records eval.done and
    then lets go of its run. A run caught between the two looked unclaimed and not done,
    and was evaluated twice. Claiming it checks again."""
    exp = experiment(manager, agents=("agent-1",))
    run = manager.create_run(exp["id"])["id"]
    manager.tick()
    finish(manager, runner, run, ["agent-1"], db_file)  # evaluated once, inline
    assert not manager._claim_evaluation(run)  # done: not claimed again
    assert run not in manager._evaluating
    evaluations = [c for c in runner.calls if c[0] == "evaluate"]
    manager.tick()
    assert [c for c in runner.calls if c[0] == "evaluate"] == evaluations
