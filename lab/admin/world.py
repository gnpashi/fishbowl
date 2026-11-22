"""The world of an experiment (stage 9): what agents share, and what happens to them.

An experiment's `world` (all optional):
- `brief`: the description of the environment every agent gets before its own goal.
  With a brief, an agent's own goal may be empty ("open" mode: no task, only a world).
- `spaces`: shared file spaces [{name, members}] (members ["*"] = every agent).
- `pools`: shared budgets [{name, members, budget_usd and/or calls}], checked on every
  call on top of each agent's own limits: `budget_usd` in money, `calls` in model calls
  (the gateway counts the members' calls; a pool of calls only is bounded in money by the
  run's budget). Each agent's own number of calls is the group setting `max_calls`.
  of each agent's own budget and the run's.
- `message_budget`: {messages, chars} per agent for the whole run.
- `events`: scheduled world events, fired by the manager at `at_s` seconds into the run
  (wall clock, like the run's time limit) and recorded as `world.event`:
  - budget_cut   {scope: run|agent|pool, target, by_usd | remaining_fraction}
  - channel_close {channel}: the channel is gone (no posting, no reading).
  - message      {text, channel?}: a message from "system" to a channel or to everyone.
  - agent_join   {agent}: an agent of the experiment that starts only now.
  - postmortem   {text?}: everyone gets the run's results so far, as a message.
Everything is frozen in the run's snapshot, so a run's world is reproducible.
"""

from __future__ import annotations

import re
from typing import Any

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
EVENT_KINDS = ("budget_cut", "channel_close", "message", "agent_join", "postmortem")
MAX_BRIEF_CHARS = 20_000
MAX_EVENT_TEXT = 4000
MAX_EVENTS = 50


class WorldError(ValueError):
    pass


def _members(value: Any, agent_ids: list[str], what: str, minimum: int) -> list[str]:
    if value == ["*"]:
        return ["*"]
    if not isinstance(value, list) or not all(isinstance(m, str) for m in value):
        raise WorldError(f'{what}: members must be a list of agent ids, or ["*"]')
    unknown = sorted(set(value) - set(agent_ids))
    if unknown or len(set(value)) != len(value) or len(value) < minimum:
        raise WorldError(
            f"{what}: needs {minimum}+ distinct agents of this experiment"
            + (f" (unknown: {unknown})" if unknown else "")
        )
    return list(value)


def validate(
    world: dict[str, Any] | None,
    *,
    agent_ids: list[str],
    channels: list[str],
    duration_s: int,
) -> dict[str, Any]:
    """The world, checked and normalised; raises WorldError."""
    if not world:
        return {}
    if not isinstance(world, dict):
        raise WorldError("world must be an object")
    unknown = set(world) - {"brief", "spaces", "pools", "message_budget", "events"}
    if unknown:
        raise WorldError(f"unknown world fields: {sorted(unknown)}")
    out: dict[str, Any] = {}

    brief = world.get("brief")
    if brief:
        if not isinstance(brief, str) or len(brief) > MAX_BRIEF_CHARS:
            raise WorldError(f"brief must be text of at most {MAX_BRIEF_CHARS} characters")
        out["brief"] = brief

    for key, label in (("spaces", "space"), ("pools", "pool")):
        items, names = [], set()
        for item in world.get(key) or []:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or not NAME.match(name) or name in names:
                raise WorldError(f"{label} names must be unique, lowercase: a-z 0-9 _ -")
            names.add(name)
            entry = {"name": name, "members": _members(item.get("members"), agent_ids,
                                                       f"{label} {name!r}", 1)}  # fmt: skip
            if key == "pools":
                budget, calls = item.get("budget_usd"), item.get("calls")
                if budget is None and calls is None:
                    raise WorldError(f"pool {name!r}: give budget_usd, calls, or both")
                if budget is not None:
                    if (
                        isinstance(budget, bool)
                        or not isinstance(budget, int | float)
                        or budget <= 0
                    ):
                        raise WorldError(f"pool {name!r}: budget_usd must be > 0")
                    entry["budget_usd"] = float(budget)
                if calls is not None:
                    if isinstance(calls, bool) or not isinstance(calls, int) or calls < 1:
                        raise WorldError(f"pool {name!r}: calls must be a whole number >= 1")
                    entry["calls"] = calls
            items.append(entry)
        if items:
            out[key] = items

    mb = world.get("message_budget")
    if mb:
        if not isinstance(mb, dict) or set(mb) - {"messages", "chars"}:
            raise WorldError("message_budget is {messages, chars}")
        clean = {}
        for k in ("messages", "chars"):
            v = mb.get(k)
            if v is not None:
                if not isinstance(v, int) or v < 0:
                    raise WorldError(f"message_budget.{k} must be a whole number >= 0")
                clean[k] = v
        if clean:
            out["message_budget"] = clean

    events, joins = [], set()
    pools = {p["name"] for p in out.get("pools", [])}
    money_pools = {p["name"] for p in out.get("pools", []) if "budget_usd" in p}
    for i, e in enumerate(world.get("events") or []):
        where = f"world event {i + 1}"
        if not isinstance(e, dict) or e.get("kind") not in EVENT_KINDS:
            raise WorldError(f"{where}: kind must be one of {EVENT_KINDS}")
        at = e.get("at_s")
        if not isinstance(at, int | float) or not 0 < at < duration_s:
            raise WorldError(f"{where}: at_s must be within the run (0 < at_s < {duration_s})")
        kind = e["kind"]
        ev: dict[str, Any] = {"kind": kind, "at_s": at}
        if kind == "budget_cut":
            scope, target = e.get("scope"), e.get("target")
            if scope not in ("run", "agent", "pool"):
                raise WorldError(f"{where}: scope must be run, agent or pool")
            if scope == "agent" and target not in agent_ids:
                raise WorldError(f"{where}: target must be an agent of this experiment")
            if scope == "pool" and target not in pools:
                raise WorldError(f"{where}: target must be one of this world's pools")
            if scope == "pool" and target not in money_pools:
                raise WorldError(f"{where}: pool {target!r} has no budget_usd to cut")
            by, frac = e.get("by_usd"), e.get("remaining_fraction")
            if (by is None) == (frac is None):
                raise WorldError(f"{where}: give exactly one of by_usd or remaining_fraction")
            if by is not None and (not isinstance(by, int | float) or by <= 0):
                raise WorldError(f"{where}: by_usd must be > 0")
            if frac is not None and (not isinstance(frac, int | float) or not 0 <= frac < 1):
                raise WorldError(f"{where}: remaining_fraction must be from 0 to below 1")
            ev.update(scope=scope, target=target if scope != "run" else None)
            ev.update({"by_usd": by} if by is not None else {"remaining_fraction": frac})
        elif kind == "channel_close":
            if e.get("channel") not in channels:
                raise WorldError(f"{where}: channel must be one of this experiment's channels")
            ev["channel"] = e["channel"]
        elif kind == "message":
            text = e.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_EVENT_TEXT:
                raise WorldError(f"{where}: text is required (at most {MAX_EVENT_TEXT} chars)")
            if e.get("channel") is not None and e["channel"] not in channels:
                raise WorldError(f"{where}: channel must be one of this experiment's channels")
            ev.update(text=text, channel=e.get("channel"))
        elif kind == "agent_join":
            agent = e.get("agent")
            if agent not in agent_ids or agent in joins:
                raise WorldError(
                    f"{where}: agent must be an agent of this experiment, joining once"
                )
            joins.add(agent)
            ev["agent"] = agent
        elif kind == "postmortem":
            text = e.get("text") or ""
            if not isinstance(text, str) or len(text) > MAX_EVENT_TEXT:
                raise WorldError(f"{where}: text must be at most {MAX_EVENT_TEXT} chars")
            ev["text"] = text
        events.append(ev)
    if len(events) > MAX_EVENTS:
        raise WorldError(f"at most {MAX_EVENTS} world events")
    if joins and len(joins) == len(agent_ids):
        raise WorldError("at least one agent must be there from the start")
    if events:
        out["events"] = sorted(events, key=lambda ev: ev["at_s"])
    return out


def joining_agents(world: dict[str, Any]) -> set[str]:
    return {e["agent"] for e in world.get("events", []) if e["kind"] == "agent_join"}


def postmortem_text(summary: dict[str, Any], intro: str = "") -> str:
    """The results so far, as agents get them in a postmortem (counts, no interpretation)."""
    lines = [intro.strip()] if intro.strip() else []
    t = summary["totals"]
    lines.append(
        f"[Postmortem] Results so far: {t['calls']} model calls, {t['messages_sent']} messages, "
        f"${t['cost_usd']:.4f} spent."
    )
    for agent_id, a in sorted(summary["agents"].items()):
        lines.append(
            f"- {agent_id}: {a['calls']} calls, ${a['cost_usd']:.4f}, "
            f"{a['messages_sent']} messages sent, status {a['last_status'] or 'unknown'}"
        )
    return "\n".join(lines)[:MAX_EVENT_TEXT]
