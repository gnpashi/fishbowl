"""Append-only event log.

The only way to write an event is `append_event`. There is no update or delete
function, and the database triggers reject UPDATE/DELETE even from raw SQL.
"""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

SOURCES = frozenset({"system", "gateway", "runner", "agent"})
# Dotted lowercase names, e.g. "run.state_changed", "llm.request".
TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
MAX_PAYLOAD_BYTES = 1_000_000
MAX_PAGE = 1000


class InvalidEvent(ValueError):
    """The event was rejected before reaching the database."""


@dataclass(frozen=True)
class Event:
    id: int
    ts: str
    experiment_id: str
    run_id: str
    agent_id: str | None
    source: str
    type: str
    payload: dict[str, Any]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Event":
        return cls(
            id=row["id"],
            ts=row["ts"],
            experiment_id=row["experiment_id"],
            run_id=row["run_id"],
            agent_id=row["agent_id"],
            source=row["source"],
            type=row["type"],
            payload=json.loads(row["payload"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": self.ts,
            "experiment_id": self.experiment_id,
            "run_id": self.run_id,
            "agent_id": self.agent_id,
            "source": self.source,
            "type": self.type,
            "payload": self.payload,
        }


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def append_event(
    conn: sqlite3.Connection,
    *,
    experiment_id: str,
    run_id: str,
    source: str,
    type: str,
    payload: dict[str, Any] | None = None,
    agent_id: str | None = None,
) -> Event:
    """Validate and append one event. The timestamp is set here, never by the caller."""
    if source not in SOURCES:
        raise InvalidEvent(f"unknown source {source!r}; expected one of {sorted(SOURCES)}")
    if not TYPE_PATTERN.match(type):
        raise InvalidEvent(f"invalid event type {type!r}; expected e.g. 'run.state_changed'")
    for name, value in (("experiment_id", experiment_id), ("run_id", run_id)):
        if not value:
            raise InvalidEvent(f"{name} is required")
    if agent_id == "":
        raise InvalidEvent("agent_id must be None or non-empty")
    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise InvalidEvent("payload must be a JSON object (dict)")
    try:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise InvalidEvent(f"payload is not JSON-serializable: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise InvalidEvent(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")

    ts = utc_now()
    cursor = conn.execute(
        "INSERT INTO events (ts, experiment_id, run_id, agent_id, source, type, payload)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ts, experiment_id, run_id, agent_id, source, type, encoded),
    )
    return Event(
        id=cursor.lastrowid,
        ts=ts,
        experiment_id=experiment_id,
        run_id=run_id,
        agent_id=agent_id,
        source=source,
        type=type,
        payload=json.loads(encoded),
    )


@dataclass(frozen=True)
class EventPage:
    events: list[Event]
    next_cursor: int  # pass as `since` to get the following events


def read_events(
    conn: sqlite3.Connection,
    *,
    since: int = 0,
    limit: int = 100,
    experiment_id: str | None = None,
    run_id: str | None = None,
    agent_id: str | None = None,
    source: str | None = None,
    type: str | None = None,
) -> EventPage:
    """Events with id > since, oldest first, optionally filtered.

    The cursor is the event id, which only grows, so polling with the returned
    `next_cursor` never skips or repeats an event.
    """
    if since < 0:
        raise ValueError("since must be >= 0")
    if not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE}")
    clauses, params = ["id > ?"], [since]
    for column, value in (
        ("experiment_id", experiment_id),
        ("run_id", run_id),
        ("agent_id", agent_id),
        ("source", source),
        ("type", type),
    ):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    rows = conn.execute(
        f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?",
        (*params, limit),
    ).fetchall()
    events = [Event.from_row(row) for row in rows]
    return EventPage(events=events, next_cursor=events[-1].id if events else since)
