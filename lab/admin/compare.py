"""What differs between two runs or two experiments: their conditions, side by side.

Only what can change what agents experience is compared: the agents and their specs,
time, budget, channels, DM policy, seed, the world, and (for runs) the providers file and lab
version. Names, ids and timestamps are not conditions and are left out, so a clone
that changed one thing shows exactly that one thing.
"""

from __future__ import annotations

from typing import Any

MISSING = "(none)"


def conditions(snapshot: dict[str, Any], *, run: bool) -> dict[str, Any]:
    config = snapshot["experiment"]["config"]
    specs = snapshot["specs"]
    out: dict[str, Any] = {
        "agents": {a["agent_id"]: specs[a["spec_id"]]["config"] for a in config["agents"]},
        "duration_s": config["duration_s"],
        "budget_usd": config["budget_usd"],
        "channels": {c["name"]: sorted(c["members"]) for c in config.get("channels") or []},
        "dm_policy": config.get("dm_policy", "shared_channel"),
        "seed": snapshot.get("seed", config.get("seed")),
        "world": config.get("world") or {},
        "evaluation": config.get("evaluation") or {},
        # The machine the agents run on (a cloud worker's size): it can change results.
        "worker": config.get("worker") or {},
    }
    if run:
        out["providers_sha256"] = snapshot.get("providers_sha256")
        out["lab_version"] = snapshot.get("lab_version")
        out["lab_commit"] = snapshot.get("lab_commit")
    return out


def diff(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    """Every leaf that differs, as {"path", "a", "b"}; dicts are walked, lists compared whole."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for key in sorted(set(a) | set(b), key=str):
            sub = f"{path}.{key}" if path else str(key)
            out += diff(a.get(key, MISSING), b.get(key, MISSING), sub)
        return out
    return [] if a == b else [{"path": path, "a": a, "b": b}]
