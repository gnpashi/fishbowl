import pytest
from fastapi.testclient import TestClient

from lab.admin.app import app
from lab.store import append_event, connect


@pytest.fixture
def client(db_file):
    with TestClient(app, headers={"X-Fishbowl-Request": "1"}) as test_client:  # runs the lifespan
        yield test_client


def seed(db_file, n, **fields):
    conn = connect(db_file)
    base = {
        "experiment_id": "exp-1",
        "run_id": "run-1",
        "source": "runner",
        "type": "agent.container_started",
    }
    base.update(fields)
    events = [append_event(conn, payload={"i": i}, **base) for i in range(n)]
    conn.close()
    return events


def test_startup_migrates_an_empty_database(tmp_path, monkeypatch):
    path = tmp_path / "new.db"
    monkeypatch.setenv("FISHBOWL_DB", str(path))
    with TestClient(app) as c:
        assert c.get("/api/events").json() == {"events": [], "next_cursor": 0}


def test_list_events_with_cursor(client, db_file):
    seed(db_file, 3)
    first = client.get("/api/events", params={"limit": 2}).json()
    assert [e["payload"]["i"] for e in first["events"]] == [0, 1]
    second = client.get("/api/events", params={"since": first["next_cursor"]}).json()
    assert [e["payload"]["i"] for e in second["events"]] == [2]
    empty = client.get("/api/events", params={"since": second["next_cursor"]}).json()
    assert empty == {"events": [], "next_cursor": second["next_cursor"]}


def test_list_events_filters(client, db_file):
    seed(db_file, 2, run_id="run-1", agent_id="a")
    seed(db_file, 1, run_id="run-2", agent_id="b")
    body = client.get("/api/events", params={"run_id": "run-1"}).json()
    assert len(body["events"]) == 2
    assert {e["agent_id"] for e in body["events"]} == {"a"}
    event = body["events"][0]
    assert set(event) == {
        "id",
        "ts",
        "experiment_id",
        "run_id",
        "agent_id",
        "source",
        "type",
        "payload",
    }


@pytest.mark.parametrize(
    "params",
    [{"source": "hacker"}, {"limit": 0}, {"limit": 5000}, {"since": -1}],
)
def test_list_events_rejects_bad_params(client, params):
    assert client.get("/api/events", params=params).status_code == 422


def test_events_api_is_read_only(client):
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/api/events").status_code == 405
