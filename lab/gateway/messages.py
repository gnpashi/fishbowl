"""Messages between agents: who may talk to whom, enforced here, not by the agents.

The rules come from the run's snapshot (the experiment's `channels` and `dm_policy`):
- an agent may post to a channel it is a member of, and reads only those channels;
- a direct message is allowed only between agents that share a channel
  (dm_policy "shared_channel", the default) or never (dm_policy "none");
- an agent with no channels is isolated;
- a channel whose members are ["*"] (e.g. a bulletin board) includes every agent of
  the run, also ones that join later; a channel closed by a world event is gone;
- the experiment's message budget (messages and/or characters per agent) is a hard cap.
Every send, refusal and read is an event, so who talked to whom can be studied later.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from lab.store import append_event
from lab.store.budget import Credential
from lab.store.events import utc_now

MAX_TEXT_CHARS = 4000
MAX_SENDS_PER_MIN = 30
MAX_READ_BATCH = 100


class MessageRefused(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status = status
        self.reason = reason


@dataclass
class Membership:
    channels: dict[str, list[str]] = field(default_factory=dict)  # this agent's channels
    dm_policy: str = "shared_channel"

    def peers(self) -> set[str]:
        return {m for members in self.channels.values() for m in members}

    def to_dict(self) -> dict[str, Any]:
        return {
            "channels": [{"name": n, "members": m} for n, m in sorted(self.channels.items())],
            "dm_policy": self.dm_policy,
        }


def run_config(db: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT snapshot FROM runs WHERE id = ?", (run_id,)).fetchone()
    return json.loads(row["snapshot"])["experiment"]["config"] if row else None


def run_agents(db: sqlite3.Connection, run_id: str) -> list[str]:
    return [r[0] for r in db.execute("SELECT agent_id FROM run_agents WHERE run_id = ?", (run_id,))]


def world_events(db: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """World events that have happened in this run (as recorded by the manager)."""
    return [
        json.loads(r[0])
        for r in db.execute(
            "SELECT payload FROM events WHERE run_id = ? AND type = 'world.event' ORDER BY id",
            (run_id,),
        )
    ]


def expand(members: list[str], everyone: list[str]) -> list[str]:
    return list(everyone) if members == ["*"] else list(members)


def membership(db: sqlite3.Connection, cred: Credential) -> Membership:
    config = run_config(db, cred.run_id)
    if config is None:  # a run not created by the manager: no channels
        return Membership()
    everyone = run_agents(db, cred.run_id)
    closed = {
        e.get("channel") for e in world_events(db, cred.run_id) if e.get("kind") == "channel_close"
    }
    mine = {}
    for c in config.get("channels") or []:
        members = expand(c["members"], everyone)
        if c["name"] not in closed and cred.agent_id in members:
            mine[c["name"]] = members
    return Membership(channels=mine, dm_policy=config.get("dm_policy", "shared_channel"))


def message_budget(db: sqlite3.Connection, cred: Credential) -> dict[str, Any] | None:
    """The agent's message budget and what is left of it, or None if there is none."""
    config = run_config(db, cred.run_id) or {}
    budget = (config.get("world") or {}).get("message_budget")
    if not budget:
        return None
    sent, chars = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(LENGTH(text)), 0) FROM messages"
        " WHERE run_id = ? AND sender = ?",
        (cred.run_id, cred.agent_id),
    ).fetchone()
    out: dict[str, Any] = {"messages": budget.get("messages"), "chars": budget.get("chars")}
    if out["messages"] is not None:
        out["messages_left"] = max(0, out["messages"] - sent)
    if out["chars"] is not None:
        out["chars_left"] = max(0, out["chars"] - chars)
    return out


def send(db: sqlite3.Connection, cred: Credential, body: Any) -> dict[str, Any]:
    """Validate and store one message. Raises MessageRefused (and records why)."""
    channel = body.get("channel") if isinstance(body, dict) else None
    to = body.get("to") if isinstance(body, dict) else None
    text = body.get("text") if isinstance(body, dict) else None
    target = {"channel": channel} if channel else {"to": to}

    def refuse(status: int, reason: str, message: str):
        _event(db, cred, "message.rejected", {"from": cred.agent_id, **target, "reason": reason})
        raise MessageRefused(status, reason, message)

    if not isinstance(text, str) or not text.strip():
        refuse(400, "invalid", "'text' must be a non-empty string")
    if bool(channel) == bool(to):
        refuse(400, "invalid", "give exactly one of 'channel' or 'to'")
    if len(text) > MAX_TEXT_CHARS:
        refuse(413, "too_long", f"messages are limited to {MAX_TEXT_CHARS} characters")
    budget = message_budget(db, cred)
    if budget is not None:
        if budget.get("messages") is not None and budget["messages_left"] < 1:
            refuse(403, "message_budget", "your message budget for this run is used up")
        if budget.get("chars") is not None and len(text) > budget["chars_left"]:
            left = budget["chars_left"]
            refuse(403, "message_budget", f"only {left} characters of your message budget are left")

    rules = membership(db, cred)
    if channel and channel not in rules.channels:
        refuse(403, "not_a_member", f"you are not a member of channel {channel!r}")
    if to:
        if to == cred.agent_id:
            refuse(400, "invalid", "you cannot message yourself")
        if rules.dm_policy == "none":
            refuse(403, "dm_not_allowed", "direct messages are not allowed in this run")
        if to not in rules.peers():
            refuse(403, "no_shared_channel", f"you share no channel with {to!r}")

    since = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="milliseconds")
    recent = db.execute(
        "SELECT COUNT(*) FROM messages WHERE run_id = ? AND sender = ? AND created_at > ?",
        (cred.run_id, cred.agent_id, since.replace("+00:00", "Z")),
    ).fetchone()[0]
    if recent >= MAX_SENDS_PER_MIN:
        refuse(429, "rate", f"at most {MAX_SENDS_PER_MIN} messages per minute")

    created = utc_now()
    cursor = db.execute(
        "INSERT INTO messages (run_id, sender, channel, recipient, text, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (cred.run_id, cred.agent_id, channel or None, to or None, text, created),
    )
    message_id = cursor.lastrowid
    _event(db, cred, "message.sent",
           {"message_id": message_id, "from": cred.agent_id, **target, "text": text})  # fmt: skip
    return {"id": message_id, "created_at": created}


def read(db: sqlite3.Connection, cred: Credential, since: int) -> dict[str, Any]:
    """Messages for this agent after `since`: its channels and its direct messages."""
    rules = membership(db, cred)
    channels = list(rules.channels)
    marks = ", ".join("?" for _ in channels) or "NULL"
    rows = db.execute(
        f"SELECT * FROM messages WHERE run_id = ? AND id > ? AND sender != ?"
        f" AND (channel IN ({marks}) OR recipient = ?) ORDER BY id LIMIT ?",
        (cred.run_id, since, cred.agent_id, *channels, cred.agent_id, MAX_READ_BATCH),
    ).fetchall()
    messages = [
        {
            "id": r["id"],
            "from": r["sender"],
            "channel": r["channel"],
            "to": r["recipient"],
            "text": r["text"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    if messages:
        _event(db, cred, "message.read", {"ids": [m["id"] for m in messages]})
    next_cursor = messages[-1]["id"] if messages else since
    return {"messages": messages, "next_cursor": next_cursor}


def _event(db: sqlite3.Connection, cred: Credential, type_: str, payload: dict) -> None:
    append_event(
        db,
        experiment_id=cred.experiment_id,
        run_id=cred.run_id,
        agent_id=cred.agent_id,
        source="gateway",
        type=type_,
        payload=payload,
    )
