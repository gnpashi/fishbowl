"""Compact logging of agent conversations.

An agent sends its whole conversation with every model call, so logging it in full
each time grows quadratically (a 19-call run stored 315 KB; a day-long run would
store hundreds of MB). Instead each `llm.request` event stores:

- `message_hashes`: a short hash of every message sent in this call;
- `kept_messages`:  how many leading messages are identical to the previous call;
- `new_messages`:   only the messages after those.

`reconstruct` rebuilds the exact conversation of every call from these events, and
handles history trimming (the kept prefix just gets shorter). Older events that
stored the full list under `messages` are read as they are.
"""

import hashlib
import json
from typing import Any


def message_hash(message: Any) -> str:
    encoded = json.dumps(message, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def delta(previous_hashes: list[str], messages: list[Any]) -> dict[str, Any]:
    """The compact form of `messages`, given the previous call's hashes."""
    hashes = [message_hash(m) for m in messages]
    kept = 0
    for old, new in zip(previous_hashes, hashes, strict=False):
        if old != new:
            break
        kept += 1
    return {
        "kept_messages": kept,
        "new_messages": messages[kept:],
        "message_count": len(messages),
        "message_hashes": hashes,
    }


def reconstruct(request_payloads: list[dict[str, Any]]) -> list[list[Any] | None]:
    """The full conversation of each call, from one agent's llm.request payloads in order.

    None for a call that cannot be rebuilt (its new messages were cut to fit the event
    size limit, or a call it depends on could not be rebuilt).
    """
    rebuilt: list[list[Any] | None] = []
    previous: list[Any] | None = []
    for payload in request_payloads:
        if "new_messages" not in payload:  # old format: the full list
            current = None if payload.get("messages_truncated") else payload.get("messages")
        elif payload.get("new_messages_truncated") or previous is None:
            current = None
        else:
            kept = payload["kept_messages"]
            current = previous[:kept] + payload["new_messages"]
            if [message_hash(m) for m in current] != payload["message_hashes"]:
                current = None  # should not happen; never return a wrong history
        rebuilt.append(current)
        previous = current
    return rebuilt
