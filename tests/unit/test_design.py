"""Experiments as YAML designs: export, check (all errors at once), create, round trip."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from lab.admin.design import DesignError, create, design_of, parse, parse_duration, to_yaml
from lab.admin.manager import Manager
from tests.fakes import FakeRunner

EXAMPLES = Path(__file__).resolve().parents[2] / "designs"


@pytest.fixture
def manager(db_file):
    return Manager(FakeRunner(), db_path=db_file)


def rich_experiment(manager):
    a = manager.create_spec("mixed / Talkers", {"goal": "talk\nand build", "model": "mock-model",
                                                 "budget_usd": 0.1, "temperature": 0.4})["id"]  # fmt: skip
    b = manager.create_spec("mixed / Loner", {"goal": "build alone", "model": "mock-model",
                                               "allow_finish": False})["id"]  # fmt: skip
    agents = [{"agent_id": "agent-1", "spec_id": a}, {"agent_id": "agent-2", "spec_id": a},
              {"agent_id": "agent-3", "spec_id": b}]  # fmt: skip
    return manager.create_experiment(
        "mixed", agents, 600, 0.5, channels=[{"name": "pair", "members": ["agent-1", "agent-2"]}],
        seed=7, world={"spaces": [{"name": "team", "members": ["*"]}],
                       "events": [{"at_s": 60, "kind": "message", "text": "hello"}]},
        evaluation={"suite": "smoke", "aggregate": "all"},
    )  # fmt: skip


def test_round_trip_keeps_every_condition(manager):
    exp = rich_experiment(manager)
    text = to_yaml(design_of(manager, exp["id"]))
    assert "duration: 10m" in text and "goal: |" in text and "agents:" not in text
    again = create(manager, parse(text), start=False)["experiment"]
    assert manager.compare(exp["id"], again["id"])["differences"] == []


def test_examples_are_valid():
    examples = sorted(EXAMPLES.glob("*.yaml"))
    assert len(examples) >= 3
    for path in examples:
        design = parse(path.read_text())
        assert design["groups"] and design["duration_s"] > 0, path.name


def test_a_group_without_goal_gets_the_suites_task():
    design = parse("name: x\nduration: 5m\nbudget_usd: 0.1\ngroups: [{count: 2}]\n"
                   "evaluation: {suite: toolkit}\n")  # fmt: skip
    assert "roman.py" in design["groups"][0]["config"]["goal"]
    assert [a for g in design["groups"] for a in g["agents"]] == ["agent-1", "agent-2"]


def test_every_error_is_reported():
    bad = yaml.safe_dump({
        "name": "", "duration": "soon", "budget_usd": -1, "colour": "red", "repetitions": 0,
        "groups": [{"count": 2, "goal": "x", "speed": 9}],
        "channels": [{"name": "Bad Name", "members": ["agent-1"]}],
        "world": {"events": [{"at_s": 5, "kind": "earthquake"}]},
        "evaluation": {"suite": "nope"},
    })  # fmt: skip
    with pytest.raises(DesignError) as caught:
        parse(bad)
    text = " | ".join(caught.value.errors)
    for fragment in ("unknown field 'colour'", "name:", "duration:", "budget_usd:", "repetitions:",
                     "unknown field 'speed'", "channels[1]", "world:", "evaluation:"):  # fmt: skip
        assert fragment in text, fragment
    with pytest.raises(DesignError, match="line 2"):
        parse("name: x\n  bad: [indent\n")


def test_durations():
    assert [parse_duration(v) for v in ("90s", "10m", "2h", 45, "1.5h")] == [
        90,
        600,
        7200,
        45,
        5400,
    ]
    with pytest.raises(ValueError):
        parse_duration("soon")


def test_api(manager):
    from lab.admin.app import app as admin_app

    exp = rich_experiment(manager)
    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_app.state.manager = manager
        got = client.get(f"/api/experiments/{exp['id']}/design").json()
        assert got["design"]["name"] == "mixed" and "groups:" in got["yaml"]
        file = client.get(f"/api/experiments/{exp['id']}/design.yaml")
        assert (
            file.headers["content-type"].startswith("application/yaml") and "groups:" in file.text
        )
        checked = client.post("/api/designs/check", json={"yaml": "name: x\n"}).json()
        assert checked["ok"] is False and any("groups" in e for e in checked["errors"])
        rendered = client.post("/api/designs/render", json={"design": got["design"]}).json()["yaml"]
        made = client.post(
            "/api/designs/run",
            json={"yaml": rendered.replace("repetitions", "x") + "repetitions: 2\n"},
        )
        assert made.status_code == 201 and len(made.json()["runs"]) == 2
        assert client.post("/api/designs/run", json={"yaml": "name: x\n"}).status_code == 422
        assert len(client.get("/api/designs/examples").json()) >= 3


def test_auto_analysis_in_a_design_round_trip(db_file):
    from lab.admin.design import create, design_of, parse
    from lab.admin.manager import Manager
    from tests.fakes import FakeRunner

    manager = Manager(FakeRunner(), db_path=db_file)
    base = "name: x\nduration: 1m\nbudget_usd: 0.1\ngroups:\n  - {count: 1, goal: hi, model: mock-model}\n"
    for text, want in ((base + "auto_analysis: true\n", {}),
                       (base + "auto_analysis: {}\n", {}),
                       (base + "auto_analysis: {question: 'why?'}\n", {"question": "why?"})):  # fmt: skip
        design = parse(text)
        exp = create(manager, design, start=False)["experiment"]
        assert exp["config"]["auto_analysis"] == want, text
        assert parse(design_of(manager, exp["id"]))["auto_analysis"] == want  # and back
    assert "auto_analysis" not in create(manager, parse(base), start=False)["experiment"]["config"]
