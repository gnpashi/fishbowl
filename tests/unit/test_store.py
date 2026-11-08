import re
import sqlite3
import threading

import pytest

from lab.store import InvalidEvent, append_event, connect, migrate, read_events
from lab.store.db import _migration_files
from lab.store.events import MAX_PAYLOAD_BYTES

ALL_MIGRATIONS = [name for _, name, _ in _migration_files()]


def add(db, n=1, **overrides):
    fields = {
        "experiment_id": "exp-1",
        "run_id": "run-1",
        "source": "system",
        "type": "run.state_changed",
        "payload": {"to": "running"},
    }
    fields.update(overrides)
    return [append_event(db, **fields) for _ in range(n)]


# --- migrations -------------------------------------------------------------


def test_migrate_creates_schema_once(tmp_path):
    conn = connect(tmp_path / "x.db")
    assert migrate(conn) == ALL_MIGRATIONS
    assert ALL_MIGRATIONS[0] == "0001_events.sql"
    assert migrate(conn) == []
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"events", "schema_migrations"} <= tables
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_concurrent_migrate_applies_once(tmp_path):
    path = tmp_path / "x.db"
    results, errors = [], []

    def worker():
        try:
            conn = connect(path)
            results.append(migrate(conn))
            conn.close()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(results, key=len) == [[], [], [], [], ALL_MIGRATIONS]


# --- append-only ------------------------------------------------------------


def test_update_is_rejected_by_the_database(db):
    (event,) = add(db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE events SET payload = '{}' WHERE id = ?", (event.id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE events SET type = 'x.y'")
    (stored,) = read_events(db).events
    assert stored == event


def test_delete_is_rejected_by_the_database(db):
    add(db, 3)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM events WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM events")
    assert len(read_events(db).events) == 3


def test_raw_insert_is_still_checked(db):
    insert = (
        "INSERT INTO events (ts, experiment_id, run_id, source, type, payload)"
        " VALUES ('t', 'e', 'r', ?, 'a.b', ?)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("hacker", "{}"))  # unknown source
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("system", "not json"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("system", "[1, 2]"))  # JSON, but not an object


# --- append_event -----------------------------------------------------------


def test_append_sets_id_and_utc_timestamp(db):
    first, second = add(db, 2, agent_id="agent-a", payload={"n": 1, "text": "שלום"})
    assert second.id > first.id
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", first.ts)
    assert first.payload == {"n": 1, "text": "שלום"}
    assert read_events(db).events == [first, second]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"source": "hacker"}, "unknown source"),
        ({"type": "NoDots"}, "invalid event type"),
        ({"type": "llm..request"}, "invalid event type"),
        ({"run_id": ""}, "run_id is required"),
        ({"experiment_id": ""}, "experiment_id is required"),
        ({"agent_id": ""}, "agent_id"),
        ({"payload": ["not", "a", "dict"]}, "JSON object"),
        ({"payload": {"x": float("nan")}}, "not JSON-serializable"),
        ({"payload": {"x": object()}}, "not JSON-serializable"),
        ({"payload": {"x": "a" * MAX_PAYLOAD_BYTES}}, "larger than"),
    ],
)
def test_append_rejects_invalid_events(db, overrides, message):
    with pytest.raises(InvalidEvent, match=message):
        add(db, **overrides)
    assert read_events(db).events == []


# --- reading with a cursor --------------------------------------------------


def test_cursor_pages_without_gaps_or_repeats(db):
    added = add(db, 5)
    seen, cursor = [], 0
    while True:
        page = read_events(db, since=cursor, limit=2)
        if not page.events:
            assert page.next_cursor == cursor
            break
        seen.extend(page.events)
        cursor = page.next_cursor
    assert seen == added


def test_cursor_follows_new_events(db):
    add(db, 2)
    page = read_events(db)
    assert len(page.events) == 2
    assert read_events(db, since=page.next_cursor).events == []
    (late,) = add(db, payload={"to": "paused"})
    assert read_events(db, since=page.next_cursor).events == [late]


def test_filters(db):
    add(db, 2, run_id="run-1", agent_id="a")
    add(db, 1, run_id="run-1", agent_id="b", source="gateway", type="llm.request")
    add(db, 3, run_id="run-2", experiment_id="exp-2")
    assert len(read_events(db, run_id="run-1").events) == 3
    assert len(read_events(db, run_id="run-1", agent_id="a").events) == 2
    assert len(read_events(db, source="gateway").events) == 1
    assert len(read_events(db, type="llm.request").events) == 1
    assert len(read_events(db, experiment_id="exp-2").events) == 3
    assert read_events(db, run_id="nope").events == []


def test_concurrent_writers_get_unique_ordered_ids(db_file):
    per_thread, threads_n = 50, 4
    errors = []

    def writer(name):
        conn = connect(db_file)
        try:
            for i in range(per_thread):
                append_event(
                    conn,
                    experiment_id="e",
                    run_id="r",
                    agent_id=name,
                    source="agent",
                    type="agent.report",
                    payload={"i": i},
                )
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=writer, args=(f"agent-{n}",)) for n in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []

    conn = connect(db_file)
    events = read_events(conn, limit=1000).events
    conn.close()
    ids = [e.id for e in events]
    assert len(ids) == per_thread * threads_n == len(set(ids))
    assert ids == sorted(ids)
    for n in range(threads_n):  # each writer's own events keep their order
        mine = [e.payload["i"] for e in events if e.agent_id == f"agent-{n}"]
        assert mine == list(range(per_thread))
