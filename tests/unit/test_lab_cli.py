"""lab_cli: check, run (only with --yes), status, runs and export, against a real Admin API
server (with a fake runner)."""

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from lab.admin.app import app as admin_app
from lab.admin.manager import Manager
from lab.tools import lab_cli
from tests.fakes import FakeRunner

DESIGN = """name: cli test
duration: 2m
budget_usd: 0.05
groups:
  - count: 2
    model: mock-model
    goal: say hi
"""


@pytest.fixture
def admin(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(admin_app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    manager = Manager(FakeRunner(), db_path=db_file)
    admin_app.state.manager = manager  # after startup, which sets it to None
    monkeypatch.setattr(lab_cli, "BASE", f"http://127.0.0.1:{port}")
    yield manager
    server.should_exit = True


def test_the_cli_checks_runs_only_when_approved_and_exports(admin, tmp_path, capsys):
    design = tmp_path / "d.yaml"
    design.write_text(DESIGN)
    assert lab_cli.main(["check", str(design)]) == 0
    assert "2 agents, 120 s" in capsys.readouterr().out

    assert lab_cli.main(["run", str(design)]) == 2  # not approved: nothing starts
    assert "Nothing started" in capsys.readouterr().out
    assert admin.list_runs() == []

    assert lab_cli.main(["run", str(design), "--yes"]) == 0
    [run] = admin.list_runs()
    assert run["id"] in capsys.readouterr().out

    assert lab_cli.main(["status", run["id"]]) == 0
    assert run["id"] in capsys.readouterr().out
    assert lab_cli.main(["runs"]) == 0
    assert run["id"] in capsys.readouterr().out

    admin.tick()
    assert lab_cli.main(["export", run["id"], "-o", str(tmp_path / "out")]) == 0
    unpacked = tmp_path / "out" / run["id"]
    assert any(p.name == "events.jsonl" for p in Path(unpacked).rglob("*"))

    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\n")
    assert lab_cli.main(["check", str(bad)]) == 1
    assert "NOT valid" in capsys.readouterr().out
