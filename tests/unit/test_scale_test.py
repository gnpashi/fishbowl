"""The scale test's arithmetic: what it makes of a run's events."""

from lab.tools.scale_test import analyze, percentile, verdict


def event(type_, seconds, agent="agent-1", **payload):
    ts = f"2026-11-10T12:00:{seconds:06.3f}Z"
    return {"type": type_, "ts": ts, "agent_id": agent, "payload": payload}


def test_percentile_by_nearest_rank():
    assert percentile([], 50) is None
    assert percentile([5], 95) == 5
    assert percentile(list(range(1, 101)), 50) == 50
    assert percentile(list(range(1, 101)), 95) == 95


def test_analysis_of_a_runs_events():
    events = [
        event("llm.request", 0, request_id="r1"), event("llm.response", 8, request_id="r1"),
        event("llm.request", 1, request_id="r2"), event("llm.response", 12, request_id="r2"),
        event("llm.request", 2, request_id="r3"), event("llm.error", 3, request_id="r3"),
        event("llm.rejected", 4, reason="rate"), event("llm.rejected", 5, reason="rate"),
        event("agent.resource_sample", 20, memory_bytes=50 * 2**20, cpu_percent=4.0, pids=9),
        event("agent.resource_sample", 21, memory_bytes=70 * 2**20, cpu_percent=None, pids=12),
        event("agent.crashed", 30), event("agent.exited", 31),
    ]  # fmt: skip
    report = analyze(events, agents=2)
    assert report["calls"] == 2 and report["errors"] == 1 and report["refused"] == {"rate": 2}
    assert report["calls_per_s"] == 0.5  # 2 calls over the 4 s between the first and the last
    assert report["latency_p50_s"] == 8 and report["latency_max_s"] == 11
    assert report["container_memory_mb_mean"] == 60 and report["container_memory_mb_max"] == 70
    assert report["container_cpu_percent_mean"] == 4.0 and report["container_pids_max"] == 12
    assert (report["crashed"], report["exited"], report["samples"]) == (1, 1, 2)


def test_the_verdict_says_what_is_wrong():
    ok = {"agents": 30, "calls_per_s": 14.5, "crashed": 0, "exited": 0}
    lines = verdict(ok, allowed_calls_per_s=15.0, base_mb=2000, low_mb=1100)
    assert any("30 MB per agent" in line for line in lines)
    assert any("100 agents would need about 3000 MB" in line for line in lines)  # 900 + 70 * 30
    assert any("OK" in line for line in lines) and not any("PROBLEM" in x for x in lines)
    slow = {**ok, "calls_per_s": 5.0}
    assert any("PROBLEM" in line and "queueing" in line for line in
               verdict(slow, 15.0, 2000, 1100))  # fmt: skip
    gone = {**ok, "crashed": 3}
    assert any("PROBLEM" in line and "crash" in line for line in verdict(gone, 15.0, 2000, 1100))


def test_the_whole_tool_runs_against_a_real_admin_api(db_file, tmp_path, monkeypatch, capsys):
    """main() end to end on an in-process Admin API with a fake runner: it creates the
    spec, the experiment and the run, watches it, stops it, reads the events and prints
    a report. (No containers here, so no samples or calls: those parts are the pure
    functions above.)"""
    import socket
    import threading
    import time

    import uvicorn

    from lab.admin import app as admin_module
    from lab.admin.manager import Manager
    from lab.tools import scale_test
    from tests.fakes import FakeRunner

    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    manager = Manager(FakeRunner(), db_path=db_file, background_eval=False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(admin_module.app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    admin_module.app.state.manager = manager  # after startup, which sets it to None
    stop = threading.Event()

    def ticking():  # the admin's own loop is off in tests: tick like it would
        while not stop.is_set():
            manager.tick()
            time.sleep(0.2)

    threading.Thread(target=ticking, daemon=True).start()
    monkeypatch.setattr(scale_test, "API", f"http://127.0.0.1:{port}")
    monkeypatch.setattr("sys.argv", ["scale_test", "--agents", "12", "--seconds", "2",
                                     "--poll", "0.3"])  # fmt: skip
    try:
        assert scale_test.main() == 0
    finally:
        stop.set()
        server.should_exit = True
        thread.join(timeout=5)
    out = capsys.readouterr().out
    assert "12 agents x 30 calls/min for 2s on mock-busy" in out
    assert "12/12 running" in out and "agents started       12 in" in out
    assert "stop took" in out and "== Result" in out
    runs = manager.list_runs()
    assert len(runs) == 1 and runs[0]["state"] in ("finished", "failed")
    assert len(runs[0]["agents"]) == 12
