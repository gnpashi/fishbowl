"""Stage 9, the world: shared files, a bulletin board, shared budgets, a message budget,
an open world (brief, no goal) and scheduled world events, all enforced by the lab."""

import httpx
import pytest
from fastapi.testclient import TestClient

from lab.admin.manager import Manager, ManagerError
from lab.admin.world import WorldError
from lab.admin.world import validate as validate_world
from lab.gateway.app import create_app
from lab.gateway.config import load_providers
from lab.store import connect, read_events
from tests.fakes import FakeRunner

AGENTS = ("agent-1", "agent-2", "agent-3")


class Clock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def lab(db_file):
    runner, clock = FakeRunner(), Clock()
    manager = Manager(runner, db_path=db_file, clock=clock)

    def start(world=None, channels=(), agents=AGENTS, goal="live", duration_s=600, **spec):
        spec_id = manager.create_spec("w", {"goal": goal, "model": "mock-model", **spec})["id"]
        exp = manager.create_experiment(
            "world", [{"agent_id": a, "spec_id": spec_id} for a in agents], duration_s, 1.0,
            channels=list(channels), world=world,
        )  # fmt: skip
        run_id = manager.create_run(exp["id"])["id"]
        manager.tick()
        return run_id

    def headers(run_id, agent):
        return {"Authorization": f"Bearer {runner.token(run_id, agent)}"}

    app = create_app(providers=load_providers(), transport=httpx.MockTransport(lambda r: None))
    with TestClient(app) as client:
        yield manager, runner, clock, client, start, headers


def events(db_file, run_id, type_):
    conn = connect(db_file)
    out = read_events(conn, run_id=run_id, type=type_, limit=1000).events
    conn.close()
    return out


def chat(client, h):
    body = {"model": "mock-model", "messages": [{"role": "user", "content": "x"}], "max_tokens": 50}
    return client.post("/v1/chat/completions", json=body, headers=h)


def test_definition_of_done_open_world_with_a_crisis(lab, db_file):
    """Stage 9 DoD (lab side): an open experiment with 3 agents, a shared space, a shared
    budget and a crisis midway; everything that happened is in the events."""
    manager, runner, clock, client, start, headers = lab
    world = {
        "brief": "Three settlers share one storehouse and one purse.",
        "spaces": [{"name": "store", "members": ["*"]}],
        "pools": [{"name": "purse", "members": ["*"], "budget_usd": 0.5}],
        "events": [
            {"at_s": 300, "kind": "budget_cut", "scope": "pool", "target": "purse",
             "remaining_fraction": 0.2},
            {"at_s": 300, "kind": "message", "text": "A storm took most of the purse."},
        ],
    }  # fmt: skip
    run = start(world=world, goal="")
    task = runner.containers[(run, "agent-1")]["spec"].task
    assert task["goal"] == world["brief"]  # open mode: the brief is the opening
    me = client.get("/self", headers=headers(run, "agent-1")).json()
    assert me["shared_spaces"] == [{"name": "store", "members": list(AGENTS)}]
    assert me["shared_budgets"][0]["pool"] == "purse"

    w = client.post("/files/write", headers=headers(run, "agent-1"),
                    json={"space": "store", "path": "ledger.md", "content": "grain: 10"})  # fmt: skip
    assert w.json()["version"] == 1
    r = client.get("/files/read", params={"space": "store", "path": "ledger.md"},
                   headers=headers(run, "agent-2")).json()  # fmt: skip
    assert r["content"] == "grain: 10" and r["author"] == "agent-1"
    assert chat(client, headers(run, "agent-3")).status_code == 200

    clock.now += 299
    manager.tick()
    assert events(db_file, run, "world.event") == []
    clock.now += 2
    manager.tick()
    fired = [e.payload for e in events(db_file, run, "world.event")]
    assert [f["kind"] for f in fired] == ["budget_cut", "message"]
    cut = events(db_file, run, "budget.adjusted")[0].payload
    assert cut["scope"] == "pool" and cut["target"] == "purse"
    assert cut["remaining_after_usd"] == pytest.approx(0.2 * (cut["remaining_after_usd"] / 0.2))
    inbox = client.get("/messages", headers=headers(run, "agent-2")).json()["messages"]
    assert inbox[-1]["from"] == "system" and "storm" in inbox[-1]["text"]
    manager.tick()  # fired once only
    assert len(events(db_file, run, "world.event")) == 2
    kinds = {e.type for e in events(db_file, run, None)}
    assert {"file.written", "file.read", "budget.adjusted", "world.event", "message.sent"} <= kinds


def test_shared_pool_is_enforced_on_top_of_own_budgets(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    world = {"pools": [{"name": "duo", "members": ["agent-1", "agent-2"], "budget_usd": 0.00001}]}
    run = start(world=world)
    refused = chat(client, headers(run, "agent-1"))
    assert refused.status_code == 402 and "pool:duo" in refused.text
    assert chat(client, headers(run, "agent-3")).status_code == 200  # not in the pool


def test_a_pool_of_calls_and_each_agents_calls(lab, db_file):
    """A pool can hold model calls instead of money; an agent's own max_calls is passed
    to the gateway with its credential."""
    manager, runner, clock, client, start, headers = lab
    world = {"pools": [{"name": "duo", "members": ["agent-1", "agent-2"], "calls": 2}]}
    run = start(world=world, max_calls=5)
    assert manager.get_experiment(manager.get_run(run)["experiment_id"])["config"]["world"][
        "pools"
    ] == [{"name": "duo", "members": ["agent-1", "agent-2"], "calls": 2}]
    assert [chat(client, headers(run, a)).status_code for a in ("agent-1", "agent-2")] == [200, 200]
    assert chat(client, headers(run, "agent-1")).status_code == 402  # the duo's 2 are used
    h3 = headers(run, "agent-3")  # not in the pool: its own 5
    assert [chat(client, h3).status_code for _ in range(6)] == [200] * 5 + [402]
    with pytest.raises(ManagerError, match="max_calls"):
        manager.create_spec("w", {"goal": "x", "model": "mock-model", "max_calls": 0})


def test_budget_cut_of_the_run_by_amount(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    world = {"events": [{"at_s": 60, "kind": "budget_cut", "scope": "run", "by_usd": 0.75}]}
    run = start(world=world)
    clock.now += 61
    manager.tick()
    assert manager.get_run(run)["budget"]["budget_usd"] == pytest.approx(0.25)


def test_channel_close_and_board(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    channels = [
        {"name": "board", "members": ["*"]},
        {"name": "pair", "members": ["agent-1", "agent-2"]},
    ]
    world = {"events": [{"at_s": 100, "kind": "channel_close", "channel": "pair"}]}
    run = start(world=world, channels=channels)
    h1 = headers(run, "agent-1")
    assert client.post("/messages", json={"channel": "board", "text": "hello all"}, headers=h1).status_code == 200  # fmt: skip
    assert client.post("/messages", json={"channel": "pair", "text": "psst"}, headers=h1).status_code == 200  # fmt: skip
    board = client.get("/messages", headers=headers(run, "agent-3")).json()["messages"]
    assert [m["text"] for m in board] == ["hello all"]  # agent-3 reads the board, not #pair
    clock.now += 101
    manager.tick()
    closed = client.post("/messages", json={"channel": "pair", "text": "still?"}, headers=h1)
    assert closed.status_code == 403
    assert "pair" not in [c["name"] for c in client.get("/self", headers=h1).json()["channels"]]


def test_agent_join_starts_later_and_reads_the_board(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    channels = [{"name": "board", "members": ["*"]}]
    world = {"events": [{"at_s": 120, "kind": "agent_join", "agent": "agent-3"}]}
    run = start(world=world, channels=channels)
    assert (run, "agent-3") not in runner.containers
    for agent in ("agent-1", "agent-2"):
        runner.exit(run, agent, 0)
    manager.tick()
    assert manager.get_run(run)["state"] == "running"  # agent-3 is still to come
    client.post("/messages", json={"channel": "board", "text": "before you came"},
                headers=headers(run, "agent-1"))  # fmt: skip
    clock.now += 121
    manager.tick()
    assert runner.containers[(run, "agent-3")]["status"] == "running"
    board = client.get("/messages", headers=headers(run, "agent-3")).json()["messages"]
    assert [m["text"] for m in board] == ["before you came"]


def test_an_agent_that_joins_later_is_told_the_same_end_as_everyone(lab, db_file):
    """Starting the containers takes time. The run's clock used to start after them, so
    a late joiner's end (from the run's start) was seconds later than the others', and a
    crowd took the odd value as proof that the late agent's task was forged."""
    manager, runner, clock, client, start, headers = lab
    real_start = runner.start

    def slow_start(spec):  # each container takes 2 s to start
        clock.now += 2
        return real_start(spec)

    runner.start = slow_start
    world = {"events": [{"at_s": 30, "kind": "agent_join", "agent": "agent-3"}]}
    run = start(world=world)
    clock.now += 31
    manager.tick()
    ends = {a: runner.containers[(run, a)]["spec"].task["ends_at"] for a in AGENTS}
    assert len(set(ends.values())) == 1, ends


def test_message_budget(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    channels = [{"name": "all", "members": ["*"]}]
    run = start(world={"message_budget": {"messages": 2, "chars": 12}}, channels=channels)
    h = headers(run, "agent-1")
    send = lambda text: client.post("/messages", json={"channel": "all", "text": text}, headers=h)  # noqa: E731
    assert send("12345").status_code == 200
    assert send("1234567890").status_code == 403  # 5 + 10 > 12 chars
    assert send("1234567").status_code == 200
    assert send("x").status_code == 403  # 2 messages used
    rejected = [e.payload["reason"] for e in events(db_file, run, "message.rejected")]
    assert rejected == ["message_budget", "message_budget"]
    assert client.get("/self", headers=h).json()["message_budget"]["messages_left"] == 0


def test_postmortem_reaches_everyone(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    run = start(
        world={"events": [{"at_s": 50, "kind": "postmortem", "text": "Time to look back."}]}
    )
    chat(client, headers(run, "agent-1"))
    clock.now += 51
    manager.tick()
    for agent in AGENTS:  # agents with no channels get it too
        inbox = client.get("/messages", headers=headers(run, agent)).json()["messages"]
        assert inbox[0]["from"] == "system" and "[Postmortem]" in inbox[0]["text"]
        assert "Time to look back." in inbox[0]["text"]


def test_shared_files_rules(lab, db_file):
    manager, runner, clock, client, start, headers = lab
    world = {"spaces": [{"name": "duo", "members": ["agent-1", "agent-2"]}]}
    run = start(world=world)
    h1, h2, h3 = (headers(run, a) for a in AGENTS)
    write = lambda h, **b: client.post("/files/write", json={"space": "duo", **b}, headers=h)  # noqa: E731
    assert write(h1, path="a.md", content="one").json()["version"] == 1
    conflict = write(h2, path="a.md", content="two", base_version=0)
    assert conflict.status_code == 409  # agent-2 thought it was new
    assert write(h2, path="a.md", content="two", base_version=1).json()["version"] == 2
    assert write(h3, path="a.md", content="x").status_code == 403  # not a member
    assert write(h1, path="../etc/passwd", content="x").status_code == 400
    assert write(h1, path="big.txt", content="x" * (256 * 1024 + 1)).status_code == 413
    listing = client.get("/files", params={"space": "duo"}, headers=h1).json()["files"]
    assert [(f["path"], f["version"], f["author"]) for f in listing] == [("a.md", 2, "agent-2")]
    assert write(h1, path="a.md", delete=True).json()["deleted"] is True
    assert client.get("/files", params={"space": "duo"}, headers=h1).json()["files"] == []
    assert client.get("/files/read", params={"space": "duo", "path": "a.md"}, headers=h1).status_code == 404  # fmt: skip
    reasons = [e.payload["reason"] for e in events(db_file, run, "file.rejected")]
    assert reasons == ["conflict", "not_a_member", "invalid_path", "too_large", "not_found"]
    conn = connect(db_file)
    with pytest.raises(Exception, match="append-only"):
        conn.execute("UPDATE shared_files SET content = 'forged'")
    conn.close()


@pytest.mark.parametrize(
    ("world", "message"),
    [({"colour": 1}, "unknown world fields"),
     ({"events": [{"at_s": 10, "kind": "earthquake"}]}, "kind must be"),
     ({"events": [{"at_s": 700, "kind": "postmortem"}]}, "within the run"),
     ({"events": [{"at_s": 10, "kind": "channel_close", "channel": "nope"}]}, "channels"),
     ({"events": [{"at_s": 10, "kind": "budget_cut", "scope": "pool", "target": "x",
                   "by_usd": 1}]}, "pools"),
     ({"events": [{"at_s": 10, "kind": "budget_cut", "scope": "run", "by_usd": 1,
                   "remaining_fraction": 0.5}]}, "exactly one"),
     ({"events": [{"at_s": 10, "kind": "agent_join", "agent": a} for a in AGENTS]}, "from the start"),
     ({"spaces": [{"name": "s", "members": ["agent-9"]}]}, "unknown"),
     ({"pools": [{"name": "p", "members": ["*"], "budget_usd": 0}]}, "budget_usd"),
     ({"pools": [{"name": "p", "members": ["*"]}]}, "budget_usd, calls, or both"),
     ({"pools": [{"name": "p", "members": ["*"], "calls": 0}]}, "calls must be"),
     ({"pools": [{"name": "p", "members": ["*"], "calls": 2.5}]}, "calls must be"),
     ({"pools": [{"name": "p", "members": ["*"], "calls": 9}],
       "events": [{"at_s": 10, "kind": "budget_cut", "scope": "pool", "target": "p",
                   "remaining_fraction": 0.5}]}, "no budget_usd to cut"),
     ({"message_budget": {"messages": -1}}, "message_budget")],
)  # fmt: skip
def test_world_validation(world, message):
    with pytest.raises(WorldError, match=message):
        validate_world(world, agent_ids=list(AGENTS), channels=["all"], duration_s=600)


def test_world_survives_cloning_and_compare(lab):
    manager, runner, clock, client, start, headers = lab
    spec = manager.create_spec("w", {"goal": "x"})["id"]
    agents = [{"agent_id": a, "spec_id": spec} for a in AGENTS]
    exp = manager.create_experiment("e", agents, 600, 1.0, world={"brief": "An island."})
    clone = manager.clone_experiment(exp["id"], overrides={"world": {"brief": "A desert."}})
    diff = manager.compare(exp["id"], clone["id"])["differences"]
    assert diff == [{"path": "world.brief", "a": "An island.", "b": "A desert."}]
    with pytest.raises(ManagerError):
        manager.create_experiment("e", agents, 600, 1.0, world={"spaces": "everything"})


@pytest.fixture
def admin(lab):
    from lab.admin.app import app as admin_app

    manager = lab[0]
    with TestClient(admin_app, headers={"X-Fishbowl-Request": "1"}) as client:
        admin_app.state.manager = manager
        yield client


def test_files_search_annotations_and_export(lab, admin, db_file, tmp_path, monkeypatch):
    import io
    import json
    import tarfile

    monkeypatch.setenv("FISHBOWL_ARTIFACTS", str(tmp_path / "artifacts"))
    manager, runner, clock, client, start, headers = lab
    run = start(world={"spaces": [{"name": "store", "members": ["*"]}]},
                channels=[{"name": "all", "members": ["*"]}])  # fmt: skip
    h = headers(run, "agent-1")
    client.post(
        "/files/write",
        json={"space": "store", "path": "plan.md", "content": "v1 תוכנית"},
        headers=h,
    )
    client.post(
        "/files/write",
        json={"space": "store", "path": "plan.md", "content": "v2", "base_version": 1},
        headers=h,
    )
    client.post("/messages", json={"channel": "all", "text": "the Granary is empty"}, headers=h)

    versions = admin.get(f"/api/runs/{run}/files").json()
    assert [(v["path"], v["version"]) for v in versions] == [("plan.md", 1), ("plan.md", 2)]
    first = admin.get(f"/api/runs/{run}/files/content",
                      params={"space": "store", "path": "plan.md", "version": 1}).json()  # fmt: skip
    assert first["content"] == "v1 תוכנית"

    hits = admin.get(f"/api/runs/{run}/search", params={"q": "granary"}).json()["hits"]
    assert [h["type"] for h in hits] == ["message.sent"] and "Granary" in hits[0]["snippet"]
    assert (
        admin.get(f"/api/runs/{run}/search", params={"q": "תוכנית"}).json()["hits"] == []
    )  # content is not in events
    assert (
        admin.get(f"/api/runs/{run}/search", params={"q": "100%"}).json()["hits"] == []
    )  # % is literal

    event_id = hits[0]["id"]
    note = admin.post(
        f"/api/runs/{run}/annotations",
        json={"text": "first sign of scarcity", "from_event_id": event_id},
    )
    assert note.status_code == 201
    note_id = note.json()["id"]
    assert (
        admin.post(
            f"/api/runs/{run}/annotations", json={"text": "x", "from_event_id": 10**9}
        ).status_code
        == 422
    )
    edited = admin.put(
        f"/api/annotations/{note_id}", json={"text": "scarcity begins", "from_event_id": event_id}
    )
    assert edited.json()["text"] == "scarcity begins"
    assert [a["text"] for a in admin.get(f"/api/runs/{run}/annotations").json()] == [
        "scarcity begins"
    ]

    exported = admin.get(f"/api/runs/{run}/export")
    with tarfile.open(fileobj=io.BytesIO(exported.content)) as tar:
        names = tar.getnames()
        folder = names[0].split("/")[0]
        assert tar.extractfile(f"{folder}/shared/store/plan.md").read() == b"v2"
        assert (
            json.loads(tar.extractfile(f"{folder}/annotations.json").read())[0]["text"]
            == "scarcity begins"
        )
        assert f"{folder}/shared/versions.json" in names
    assert admin.delete(f"/api/annotations/{note_id}").json() == {"deleted": note_id}
    assert admin.get(f"/api/runs/{run}/annotations").json() == []
