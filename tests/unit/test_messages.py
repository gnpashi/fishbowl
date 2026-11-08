"""Messages between agents, enforced by the gateway (stage 7).

The stage's definition of done: an isolated agent C tries to send to A and to read
the A+B channel; every attempt is refused and recorded as message.rejected.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

from lab.admin.manager import Manager, ManagerError
from lab.gateway.app import create_app
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from tests.fakes import FakeRunner


@pytest.fixture
def setup(db_file):
    runner = FakeRunner()
    manager = Manager(runner, db_path=db_file)

    def start(channels, dm_policy="shared_channel", agents=("a", "b", "c")):
        spec = manager.create_spec("w", {"goal": "talk", "model": "mock-model"})["id"]
        exp = manager.create_experiment(
            "comm", [{"agent_id": a, "spec_id": spec} for a in agents], 600, 1.0,
            channels=channels, dm_policy=dm_policy,
        )  # fmt: skip
        run_id = manager.create_run(exp["id"])["id"]
        manager.tick()
        return run_id, {a: {"Authorization": f"Bearer {runner.token(run_id, a)}"} for a in agents}

    app = create_app(providers=load_providers(), transport=httpx.MockTransport(lambda r: None))
    with TestClient(app) as client:
        yield manager, client, start


def events(db_file, run_id, type_):
    conn = connect(db_file)
    out = read_events(conn, run_id=run_id, type=type_, limit=1000).events
    conn.close()
    return out


def test_isolated_agent_can_neither_send_nor_read(setup, db_file):
    _, client, start = setup
    run_id, h = start([{"name": "team", "members": ["a", "b"]}])

    assert (
        client.post(
            "/messages", json={"channel": "team", "text": "hi b"}, headers=h["a"]
        ).status_code
        == 200
    )

    # C, isolated: every attempt refused...
    attempts = [
        {"channel": "team", "text": "let me in"},
        {"to": "a", "text": "psst"},
        {"to": "b", "text": "psst"},
        {"channel": "nonexistent", "text": "?"},
    ]
    for body in attempts:
        response = client.post("/messages", json=body, headers=h["c"])
        assert response.status_code == 403, body
    # ...and it reads nothing of the team channel.
    assert client.get("/messages", headers=h["c"]).json() == {"messages": [], "next_cursor": 0}

    rejected = events(db_file, run_id, "message.rejected")
    assert [e.agent_id for e in rejected] == ["c"] * 4
    assert {e.payload["reason"] for e in rejected} == {"not_a_member", "no_shared_channel"}
    # B got A's message; A does not get its own.
    got = client.get("/messages", headers=h["b"]).json()["messages"]
    assert [(m["from"], m["channel"], m["text"]) for m in got] == [("a", "team", "hi b")]
    assert client.get("/messages", headers=h["a"]).json()["messages"] == []


def test_direct_messages_follow_the_policy(setup, db_file):
    manager, client, start = setup
    first, h = start([{"name": "team", "members": ["a", "b"]}])
    assert (
        client.post("/messages", json={"to": "b", "text": "just you"}, headers=h["a"]).status_code
        == 200
    )
    assert client.get("/messages", headers=h["b"]).json()["messages"][0]["to"] == "b"
    assert (
        client.post("/messages", json={"to": "a", "text": "me?"}, headers=h["a"]).status_code == 400
    )

    manager.stop(first)  # free the agent slots for the second run
    _, h2 = start([{"name": "team", "members": ["a", "b"]}], dm_policy="none")
    refused = client.post("/messages", json={"to": "b", "text": "x"}, headers=h2["a"])
    assert refused.status_code == 403 and "not allowed" in refused.text


def test_cursor_and_read_events(setup, db_file):
    _, client, start = setup
    run_id, h = start([{"name": "all", "members": ["a", "b", "c"]}])
    for i in range(3):
        client.post("/messages", json={"channel": "all", "text": f"m{i}"}, headers=h["a"])
    page = client.get("/messages", headers=h["b"]).json()
    assert [m["text"] for m in page["messages"]] == ["m0", "m1", "m2"]
    again = client.get("/messages", params={"since": page["next_cursor"]}, headers=h["b"]).json()
    assert again["messages"] == []
    reads = events(db_file, run_id, "message.read")
    assert [e.agent_id for e in reads] == ["b"]  # empty reads are not recorded
    assert reads[0].payload["ids"] == [m["id"] for m in page["messages"]]
    sent = events(db_file, run_id, "message.sent")
    assert [e.payload["text"] for e in sent] == ["m0", "m1", "m2"]


def test_message_limits(setup):
    _, client, start = setup
    _, h = start([{"name": "team", "members": ["a", "b"]}])
    assert (
        client.post(
            "/messages", json={"channel": "team", "text": "x" * 4001}, headers=h["a"]
        ).status_code
        == 413
    )
    assert (
        client.post("/messages", json={"channel": "team", "text": "  "}, headers=h["a"]).status_code
        == 400
    )
    both = {"channel": "team", "to": "b", "text": "x"}
    assert client.post("/messages", json=both, headers=h["a"]).status_code == 400
    statuses = [
        client.post(
            "/messages", json={"channel": "team", "text": f"{i}"}, headers=h["a"]
        ).status_code
        for i in range(31)
    ]
    assert statuses[:30] == [200] * 30 and statuses[30] == 429


def test_paused_or_stopped_run_cannot_send(setup):
    manager, client, start = setup
    run_id, h = start([{"name": "team", "members": ["a", "b"]}])
    manager.pause(run_id)
    assert (
        client.post("/messages", json={"channel": "team", "text": "x"}, headers=h["a"]).status_code
        == 503
    )
    manager.resume(run_id)
    assert (
        client.post("/messages", json={"channel": "team", "text": "x"}, headers=h["a"]).status_code
        == 200
    )
    manager.stop(run_id)
    assert (
        client.post("/messages", json={"channel": "team", "text": "x"}, headers=h["a"]).status_code
        == 401
    )


def test_self_lists_channels(setup):
    _, client, start = setup
    _, h = start([{"name": "team", "members": ["a", "b"]}])
    assert client.get("/self", headers=h["a"]).json()["channels"] == [
        {"name": "team", "members": ["a", "b"]}
    ]
    assert client.get("/self", headers=h["c"]).json()["channels"] == []


@pytest.mark.parametrize(
    ("channels", "dm", "message"),
    [
        ([{"name": "team", "members": ["a", "z"]}], "shared_channel", "unknown"),
        ([{"name": "team", "members": ["a"]}], "shared_channel", "2\\+ distinct"),
        ([{"name": "Bad Name", "members": ["a", "b"]}], "shared_channel", "must match"),
        ([{"name": "t", "members": ["a", "b"]}, {"name": "t", "members": ["a", "b"]}],
         "shared_channel", "unique"),
        ([], "everyone", "dm_policy"),
    ],
)  # fmt: skip
def test_channel_validation(setup, channels, dm, message):
    manager, _, _ = setup
    spec = manager.create_spec("w", {"goal": "x"})["id"]
    agents = [{"agent_id": a, "spec_id": spec} for a in ("a", "b")]
    with pytest.raises(ManagerError, match=message):
        manager.create_experiment("e", agents, 60, 1.0, channels=channels, dm_policy=dm)
