"""A run's summary, computed from its events alone: no model, nothing interpreted.

Per agent: model calls and their cost, tokens, tools used, messages, refusals, crashes,
peak memory, how it ended and what it said when it finished. For the run: totals, who
messaged whom, and the notable moments (refusals, errors, crashes, state changes).
Agent-written text (finish summaries, reports) is passed through as data; the UI shows
it as text only.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

MAX_NOTABLE = 300
MAX_TEXT = 4000


def _agent() -> dict[str, Any]:
    return {
        "calls": 0,
        "errors": 0,
        "refused_calls": Counter(),
        "cost_usd": 0.0,
        "tokens": {"input": 0, "cached_input": 0, "output": 0, "reasoning": 0},
        "tools": Counter(),
        "messages_sent": 0,
        "messages_read": 0,
        "messages_refused": Counter(),
        "reports": 0,
        "files_written": 0,
        "files_read": 0,
        "last_status": None,
        "finish_summary": None,
        "exit": None,
        "crashes": 0,
        "restarts": 0,
        "peak_memory_mb": None,
        "first_ts": None,
        "last_ts": None,
    }


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + " […]"


def summarize(run: dict[str, Any], events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    agents: dict[str, dict[str, Any]] = {a["agent_id"]: _agent() for a in run.get("agents", [])}
    talk: Counter[tuple[str, str]] = Counter()
    notable: list[dict[str, Any]] = []
    omitted = 0

    def note(event: dict[str, Any], kind: str, text: str) -> None:
        nonlocal omitted
        if len(notable) < MAX_NOTABLE:
            notable.append(
                {
                    "id": event.get("id"),
                    "ts": event.get("ts"),
                    "agent_id": event.get("agent_id"),
                    "kind": kind,
                    "text": text,
                }
            )
        else:
            omitted += 1

    for event in events:
        kind, p = event.get("type", ""), event.get("payload") or {}
        agent_id = event.get("agent_id")
        a = agents.setdefault(agent_id, _agent()) if agent_id else None
        if a is not None:
            a["first_ts"] = a["first_ts"] or event.get("ts")
            a["last_ts"] = event.get("ts")

        if kind == "run.state_changed":
            note(event, "run", f"{p.get('from') or 'new'} → {p.get('to')} ({p.get('reason')})")
        elif kind == "world.event":
            detail = {
                k: v for k, v in p.items() if k not in ("index", "kind", "at_s", "fired_at_s")
            }
            note(event, "world event", f"{p.get('kind')}: {_text(detail)}")
        elif kind == "budget.adjusted":
            note(event, "budget changed", f"{p.get('scope')} {p.get('target')}: "
                 f"{p.get('budget_before_usd')} → {p.get('budget_after_usd')} USD")  # fmt: skip
        elif kind == "message.sent" and p.get("from") == "system":
            target = f"#{p['channel']}" if p.get("channel") else "everyone"
            talk[("system", target)] += 1
        elif a is None:
            continue
        elif kind == "llm.response":
            a["calls"] += 1
            a["cost_usd"] += p.get("actual_usd") or 0
            usage = p.get("usage") or {}
            cached = usage.get("prompt_cache_hit_tokens")
            if cached is None:
                cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            a["tokens"]["input"] += usage.get("prompt_tokens") or 0
            a["tokens"]["cached_input"] += cached
            a["tokens"]["output"] += usage.get("completion_tokens") or 0
            details = usage.get("completion_tokens_details") or {}
            a["tokens"]["reasoning"] += details.get("reasoning_tokens") or 0
            for choice in p.get("choices") or []:
                for call in (choice.get("message") or {}).get("tool_calls") or []:
                    a["tools"][(call.get("function") or {}).get("name") or "?"] += 1
        elif kind == "llm.error":
            a["errors"] += 1
            a["cost_usd"] += p.get("charged_usd") or 0
            note(event, "model error", f"{p.get('status_code')}: {_text(p.get('error'))}")
        elif kind == "llm.rejected":
            reason = p.get("reason") or "?"
            a["refused_calls"][reason] += 1
            note(event, "call refused", f"{reason}: {_text(p.get('message'))}")
        elif kind == "message.sent":
            a["messages_sent"] += 1
            target = f"#{p['channel']}" if p.get("channel") else p.get("to") or "?"
            talk[(agent_id, target)] += 1
        elif kind == "file.written":
            a["files_written"] += 1
        elif kind == "file.read":
            a["files_read"] += 1
        elif kind == "file.rejected":
            note(event, "file refused", f"{p.get('space')}/{p.get('path')}: {p.get('reason')}")
        elif kind == "message.read":
            a["messages_read"] += len(p.get("ids") or [])
        elif kind == "message.rejected":
            reason = p.get("reason") or "?"
            a["messages_refused"][reason] += 1
            target = f"#{p['channel']}" if p.get("channel") else p.get("to") or "?"
            note(event, "message refused", f"to {target}: {reason}")
        elif kind == "agent.report":
            a["reports"] += 1
            data = p.get("data") if isinstance(p.get("data"), dict) else {}
            if p.get("kind") == "status":
                a["last_status"] = data.get("state") or a["last_status"]
                if data.get("state") == "done" and data.get("summary"):
                    a["finish_summary"] = _text(data["summary"])
        elif kind == "agent.exited":
            a["exit"] = {"exit_code": p.get("exit_code"), "oom_killed": p.get("oom_killed")}
            if p.get("oom_killed"):
                note(event, "out of memory", "killed for lack of memory")
        elif kind == "agent.crashed":
            a["crashes"] += 1
            note(event, "crash", _text(p.get("reason") or p.get("exit_code")) or "crashed")
        elif kind == "agent.restarted":
            a["restarts"] += 1
            note(event, "restart", f"restart {p.get('restart')}")
        elif kind == "agent.crash_loop":
            note(event, "crash loop", "gave up restarting")
        elif kind == "agent.resource_sample" and p.get("memory_bytes"):
            mb = round(p["memory_bytes"] / 2**20, 1)
            if a["peak_memory_mb"] is None or mb > a["peak_memory_mb"]:
                a["peak_memory_mb"] = mb

    for a in agents.values():
        a["cost_usd"] = round(a["cost_usd"], 9)
        for key in ("refused_calls", "tools", "messages_refused"):
            a[key] = dict(a[key].most_common())

    by_target: dict[str, dict[str, int]] = defaultdict(dict)
    for (sender, target), count in sorted(talk.items()):
        by_target[sender][target] = count
    return {
        "run_id": run.get("id"),
        "experiment_name": run.get("experiment_name"),
        "state": run.get("state"),
        "end_reason": run.get("end_reason"),
        "elapsed_s": run.get("elapsed_s"),
        "totals": {
            "cost_usd": round(sum(a["cost_usd"] for a in agents.values()), 9),
            "calls": sum(a["calls"] for a in agents.values()),
            "messages_sent": sum(a["messages_sent"] for a in agents.values()),
            "messages_refused": sum(sum(a["messages_refused"].values()) for a in agents.values()),
            "calls_refused": sum(sum(a["refused_calls"].values()) for a in agents.values()),
        },
        "agents": agents,
        "messages": dict(by_target),
        "notable": notable,
        "notable_omitted": omitted,
    }
