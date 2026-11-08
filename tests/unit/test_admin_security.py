"""Browser-facing protections of the Admin API, and the event stream."""

import json

import pytest
from fastapi.testclient import TestClient

from lab.admin.app import app
from lab.store import append_event, connect


@pytest.fixture
def client(db_file):
    with TestClient(app) as c:
        yield c


def test_state_changing_requests_need_the_csrf_header(client):
    for path in ("/api/kill-all", "/api/runs/run-x/stop", "/api/agent-specs"):
        response = client.post(path)
        assert response.status_code == 403, path
        assert "x-fishbowl-request" in response.json()["detail"]
    # With the header the request reaches the API (503: no manager in this test).
    assert client.post("/api/kill-all", headers={"X-Fishbowl-Request": "1"}).status_code == 503


def test_foreign_host_names_are_refused(client):
    """DNS rebinding: the attacker's page reaches 127.0.0.1 under its own name."""
    for host in ("evil.example", "localhost.evil.example", "attacker"):
        assert client.get("/health", headers={"Host": host}).status_code == 400, host
    for host in ("127.0.0.1:8000", "localhost:8000", "127.0.0.1"):
        assert client.get("/health", headers={"Host": host}).status_code == 200, host


def test_security_headers(client):
    for path in ("/health", "/ui/", "/api/events"):
        headers = client.get(path).headers
        csp = headers["content-security-policy"]
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"


def test_root_redirects_to_the_ui(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307) and response.headers["location"] == "/ui/"
    assert "<html" in client.get("/ui/").text.lower()


def _seed(db_file, n, run_id="run-1"):
    conn = connect(db_file)
    for i in range(n):
        append_event(conn, experiment_id="e", run_id=run_id, source="system",
                     type="run.state_changed", payload={"i": i})  # fmt: skip
    conn.close()


def _parse(stream_text):
    events = []
    for block in stream_text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if "data" in lines:
            events.append((int(lines["id"]), json.loads(lines["data"])))
    return events


def test_event_stream(client, db_file):
    _seed(db_file, 3)
    _seed(db_file, 2, run_id="run-2")
    text = client.get("/api/events/stream", params={"run_id": "run-1", "follow": "false"}).text
    events = _parse(text)
    assert [e[1]["payload"]["i"] for e in events] == [0, 1, 2]
    assert all(e[0] == e[1]["id"] for e in events)  # SSE id = event id

    # Reconnecting with Last-Event-ID resumes after it.
    resumed = client.get(
        "/api/events/stream",
        params={"run_id": "run-1", "follow": "false"},
        headers={"Last-Event-ID": str(events[0][0])},
    ).text
    assert [e[1]["payload"]["i"] for e in _parse(resumed)] == [1, 2]


def test_event_stream_headers(client, db_file):
    response = client.get("/api/events/stream", params={"follow": "false"})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"


def test_models_endpoint(client):
    models = {m["name"]: m for m in client.get("/api/models").json()}
    assert models["mock-model"]["mock"] is True
    assert models["deepseek-flash"]["mock"] is False
    assert models["deepseek-flash"]["price_out_per_m"] > 0
