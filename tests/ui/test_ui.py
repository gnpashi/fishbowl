"""The web UI in a real browser (Chromium via Node Playwright) against the real Admin
API, with a run whose agent output tries HTML/JS injection.

Skipped when Node or its playwright package is unavailable (CI has a job for it).
"""

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from lab.admin.app import app as admin_app
from lab.admin.manager import Manager
from lab.store import append_event, connect
from tests.fakes import FakeRunner

CHECK = Path(__file__).with_name("ui_check.mjs")

INJECTIONS = {
    "goal": "Make a page <img src=x onerror=window.__xss=1> please",
    "reasoning": "<script>window.__xss=2</script> I should echo something",
    "command": "echo '<img src=x onerror=window.__xss=3>'",
    "stdout": "<b>bold?</b><img src=x onerror=window.__xss=4>\n",
    "reply": "Done <a href=javascript:window.__xss=5>click</a>",
    "message": "team, look <img src=x onerror=window.__xss=6>",
    "summary": "I won <img src=x onerror=window.__xss=7> fair and square",
}


def _playwright_available() -> bool:
    if not shutil.which("node"):
        return False
    done = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return done.returncode == 0


# CI's ui job sets FISHBOWL_REQUIRE_UI_TESTS=1, so a missing browser fails instead of skipping.
pytestmark = pytest.mark.skipif(
    not _playwright_available() and os.environ.get("FISHBOWL_REQUIRE_UI_TESTS") != "1",
    reason="node playwright not installed",
)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _gateway_event(conn, run_id, type_, payload):
    append_event(conn, experiment_id=payload.pop("_exp"), run_id=run_id, agent_id="a",
                 source="gateway", type=type_, payload=payload)  # fmt: skip


def _seed_conversation(db_file, run):
    exp = run["experiment_id"]
    system = {"role": "system", "content": "You are an agent."}
    goal = {"role": "user", "content": INJECTIONS["goal"]}
    arguments = json.dumps({"command": INJECTIONS["command"]})
    call = {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": arguments}}
    assistant = {"role": "assistant", "content": "", "reasoning_content": INJECTIONS["reasoning"],
                 "tool_calls": [call]}  # fmt: skip
    output = json.dumps({"exit_code": 0, "stdout": INJECTIONS["stdout"], "stderr": ""})
    result = {"role": "tool", "tool_call_id": "c1", "content": output}
    usage = {"prompt_tokens": 120, "completion_tokens": 40}
    conn = connect(db_file)
    _gateway_event(conn, run["id"], "llm.request",
                   {"_exp": exp, "model": "deepseek-flash", "max_tokens": 4096,
                    "messages": [system, goal], "reserved_usd": 0.001})  # fmt: skip
    _gateway_event(conn, run["id"], "llm.response",
                   {"_exp": exp, "choices": [{"message": assistant, "finish_reason": "tool_calls"}],
                    "usage": usage, "actual_usd": 0.00006})  # fmt: skip
    _gateway_event(conn, run["id"], "llm.request",
                   {"_exp": exp, "model": "deepseek-flash", "max_tokens": 4096,
                    "kept_messages": 2, "new_messages": [assistant, result],
                    "message_count": 4, "reserved_usd": 0.001})  # fmt: skip
    _gateway_event(conn, run["id"], "message.sent",
                   {"_exp": exp, "message_id": 1, "from": "a", "channel": "team",
                    "text": INJECTIONS["message"]})  # fmt: skip
    done = {"kind": "status", "data": {"state": "done", "summary": INJECTIONS["summary"]}}
    append_event(conn, experiment_id=exp, run_id=run["id"], agent_id="a", source="agent",
                 type="agent.report", payload=done)  # fmt: skip
    refused = {"_exp": exp, "from": "a", "to": "zed", "reason": "no_shared_channel"}
    _gateway_event(conn, run["id"], "message.rejected", refused)
    _gateway_event(conn, run["id"], "llm.response",
                   {"_exp": exp, "usage": usage, "actual_usd": 0.00005,
                    "choices": [{"message": {"role": "assistant", "content": INJECTIONS["reply"]},
                                 "finish_reason": "stop"}]})  # fmt: skip
    conn.close()


def _seed_analysis(manager, db_file, run):
    """An analysis run whose agent is writing report.md (the fake container holds it)."""
    import io
    import tarfile

    conn = connect(db_file)
    cited = conn.execute("SELECT MIN(id) FROM events WHERE run_id = ?", (run["id"],)).fetchone()[0]
    conn.close()
    spec = manager.create_spec("analyst", {"goal": "study it"})
    study = manager.create_experiment(
        "analysis of ui test", [{"agent_id": "analyst", "spec_id": spec["id"]}], 3600, 1.0,
        analysis={"of": run["id"], "question": "What happened?", "input": "/nowhere"},
    )  # fmt: skip
    analysis_run = manager.create_run(study["id"])
    report = (
        f"# Report\n\n## Findings\n\n- The agent finished [event {cited}].\n"
        "- A made-up [event 999999].\n"
        f"- Both in a list: [event {cited}, 999999 in the runs].\n"
        "- It says **bold** and *slanted* and `code`.\n\n```\nraw <b>text</b>\n```\n\n"
        "| agent | calls |\n|---|---|\n| a | 3 |\n\n"
        "<script>window.__owned = true</script> [a link](http://example.com/x)\n"
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        data = report.encode()
        info = tarfile.TarInfo("report.md")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    manager.runner.files = {
        (analysis_run["id"], "analyst", "/workspace/report.md"): buffer.getvalue()
    }
    return analysis_run["id"]


@pytest.fixture
def ui_server(db_file, tmp_path, monkeypatch):
    monkeypatch.setenv("FISHBOWL_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    from lab import provider_keys

    provider_keys.write_catalog("openrouter", {"fetched_at": 1.0, "models": [
        {"id": "qwen/qwen3-coder", "name": "Qwen3 Coder", "price_in_per_m": 0.2,
         "price_out_per_m": 0.8, "price_in_cached_per_m": 0.05, "context_length": 262144,
         "max_output": 65536, "reasoning": True}]})  # fmt: skip
    manager = Manager(FakeRunner(), db_path=db_file)
    spec = manager.create_spec("worker", {"goal": "x"})
    exp = manager.create_experiment(
        "ui test", [{"agent_id": "a", "spec_id": spec["id"]}], 3600, 1.0
    )
    run = manager.create_run(exp["id"])
    manager.tick()
    _seed_conversation(db_file, run)

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(admin_app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    admin_app.state.manager = manager  # after startup, which sets it to None

    def late_event():  # arrives while the page is open: must show up live
        time.sleep(4)
        conn = connect(db_file)
        append_event(conn, experiment_id=exp["id"], run_id=run["id"], agent_id="a",
                     source="agent", type="agent.report",
                     payload={"kind": "note", "data": {"text": "live-marker"}})  # fmt: skip
        conn.close()

    threading.Thread(target=late_event, daemon=True).start()
    yield f"http://127.0.0.1:{port}", run["id"]
    server.should_exit = True
    thread.join(timeout=5)


def test_ui_in_a_browser(ui_server):
    base, run_id = ui_server
    env = {
        **os.environ,
        "BASE_URL": base,
        "RUN_ID": run_id,
        "INJECTIONS": json.dumps(INJECTIONS),
    }
    done = subprocess.run(
        ["node", str(CHECK)], env=env, capture_output=True, text=True, timeout=120
    )
    print(done.stdout)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture
def report_server(ui_server):
    """The UI server, plus an analysis run whose agent is still writing report.md."""
    base, run_id = ui_server
    manager = admin_app.state.manager
    run = manager.get_run(run_id)
    yield base, _seed_analysis(manager, manager.db_path, run)


def test_the_analysis_report_in_a_browser(report_server):
    base, analysis_run = report_server
    env = {**os.environ, "BASE_URL": base, "ANALYSIS_RUN_ID": analysis_run}
    done = subprocess.run(["node", str(CHECK.with_name("ui_report_check.mjs"))], env=env,
                          capture_output=True, text=True, timeout=120)  # fmt: skip
    print(done.stdout)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture
def plan_server(ui_server, tmp_path, monkeypatch):
    """The UI server, plus a planner that is writing a valid design.yaml (and notes)."""
    import io
    import tarfile
    from pathlib import Path

    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    base, _ = ui_server
    manager = admin_app.state.manager
    plan = manager.create_plan("Fifty agents in one channel.", model="mock-model")
    design = (Path(__file__).resolve().parents[2] / "designs" / "crowd-2.yaml").read_text()
    notes = "## Why\n\nOne channel. <script>window.__owned = true</script>\n"

    def tar_of(name, text):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return buffer.getvalue()

    manager.runner.files = {
        (plan["id"], "planner", "/workspace/design.yaml"): tar_of("design.yaml", design),
        (plan["id"], "planner", "/workspace/notes.md"): tar_of("notes.md", notes),
    }
    yield base, plan["id"]


def test_the_planner_in_a_browser(plan_server):
    base, plan_run = plan_server
    env = {**os.environ, "BASE_URL": base, "PLAN_RUN_ID": plan_run}
    done = subprocess.run(["node", str(CHECK.with_name("ui_plan_check.mjs"))], env=env,
                          capture_output=True, text=True, timeout=120)  # fmt: skip
    print(done.stdout)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture
def workers_server(ui_server, tmp_path):
    """The UI server with a fleet on a fake cloud: one busy worker serving a run."""
    from lab.fleet.providers import FakeProvider
    from lab.fleet.service import Fleet

    base, run_id = ui_server
    manager = admin_app.state.manager
    cloud = FakeProvider()
    fleet = Fleet(state_dir=tmp_path / "fleet", docker_certs_dir=tmp_path / "dc",
                  uplink_certs_dir=tmp_path / "uc", control_ip="198.51.100.7",
                  db_path=manager.db_path, provider_factory=lambda token: cloud)  # fmt: skip
    fleet.set_token("dop_v1_" + "d" * 40)
    fleet.set_limits({"default_size": "s-2vcpu-4gb", "max_hours": 6})
    worker = fleet.request(run_id=run_id, experiment_id=manager.get_run(run_id)["experiment_id"])
    conn = connect(manager.db_path)
    conn.execute("UPDATE runs SET worker_id = ? WHERE id = ?", (worker["id"], run_id))
    conn.close()
    fleet.tick()
    fleet.mark_ready(worker["id"], {"passed": 40})
    manager.fleet = fleet
    yield base, run_id, worker["id"]
    manager.fleet = None


def test_cloud_workers_in_a_browser(workers_server):
    base, run_id, worker_id = workers_server
    env = {**os.environ, "BASE_URL": base, "RUN_ID": run_id, "WORKER_ID": worker_id}
    done = subprocess.run(["node", str(CHECK.with_name("ui_workers_check.mjs"))], env=env,
                          capture_output=True, text=True, timeout=120)  # fmt: skip
    print(done.stdout)
    assert done.returncode == 0, done.stdout + done.stderr
