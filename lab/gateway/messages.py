"""Messages between agents: who may talk to whom, enforced here, not by the agents.

The rules come from the run's snapshot (the experiment's `channels` and `dm_policy`):
- an agent may post to a channel it is a member of, and reads only those channels;
- a direct message is allowed only between agents that share a channel
  (dm_policy "shared_channel", the default) or never (dm_policy "none");
- an agent with no channels is isolated.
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


def membership(db: sqlite3.Connection, cred: Credential) -> Membership:
    row = db.execute("SELECT snapshot FROM runs WHERE id = ?", (cred.run_id,)).fetchone()
    if row is None:  # a run not created by the manager: no channels
        return Membership()
    config = json.loads(row["snapshot"])["experiment"]["config"]
    mine = {
        c["name"]: list(c["members"])
        for c in config.get("channels") or []
        if cred.agent_id in c["members"]
    }
    return Membership(channels=mine, dm_policy=config.get("dm_policy", "shared_channel"))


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
