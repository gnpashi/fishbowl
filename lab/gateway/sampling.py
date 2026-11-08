"""Sampling conditions (seed, temperature) for model calls, set by the lab, not the agent.

The run's snapshot holds the conditions: the run's `seed` and each agent spec's
`temperature`. The gateway drops any sampling parameter the agent itself sent, and adds
the lab's own only where the model's entry in providers.yaml lists it as supported
(`sampling_params`); the rest are recorded as not supported, so a run says what it
could not control. Provider non-determinism remains either way: the same seed does not
promise the same reply.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from lab.store.budget import Credential

# Parameters that change what the model samples. Only the lab sets these.
SAMPLING_KEYS = ("seed", "temperature", "top_p", "presence_penalty", "frequency_penalty")


def conditions(db: sqlite3.Connection, cred: Credential) -> dict[str, Any]:
    """The sampling the lab wants for this agent's calls (empty for runs outside the manager)."""
    row = db.execute("SELECT snapshot FROM runs WHERE id = ?", (cred.run_id,)).fetchone()
    if row is None:
        return {}
    snapshot = json.loads(row["snapshot"])
    wanted: dict[str, Any] = {}
    if snapshot.get("seed") is not None:
        wanted["seed"] = snapshot["seed"]
    agent = db.execute(
        "SELECT spec_id FROM run_agents WHERE run_id = ? AND agent_id = ?",
        (cred.run_id, cred.agent_id),
    ).fetchone()
    spec = (snapshot.get("specs") or {}).get(agent["spec_id"] if agent else "", {})
    temperature = (spec.get("config") or {}).get("temperature")
    if temperature is not None:
        wanted["temperature"] = temperature
    return wanted


def apply(
    body: dict[str, Any], wanted: dict[str, Any], supported: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns the body to send upstream and a record of what was done."""
    out = {k: v for k, v in body.items() if k not in SAMPLING_KEYS}
    record: dict[str, Any] = {}
    dropped = sorted(k for k in SAMPLING_KEYS if k in body)
    if dropped:
        record["dropped_from_agent"] = dropped
    sent = {k: v for k, v in wanted.items() if k in supported}
    out.update(sent)
    if sent:
        record["sent"] = sent
    unsupported = sorted(k for k in wanted if k not in supported)
    if unsupported:
        record["not_supported_by_model"] = unsupported
    return out, record
