"""Metrics of runs, derived from their events, and their comparison across experiments.

Per finished run: success and score (from the evaluation, if the experiment has one),
cost, time, model calls, messages sent and number of agents. Per experiment: the mean,
standard deviation and N of each, over its finished runs. Nothing here is interpreted:
a comparison table says what happened, not why.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any

from lab.admin.summary import summarize

METRICS = ("success", "score", "cost_usd", "elapsed_s", "llm_calls", "messages_sent")


def run_metrics(run: dict[str, Any], events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    totals = summarize(run, events)["totals"]
    evaluation = run.get("evaluation") or {}
    done = evaluation.get("status") == "done"
    return {
        "run_id": run["id"],
        "experiment_id": run["experiment_id"],
        "experiment_name": run.get("experiment_name"),
        "state": run["state"],
        "end_reason": run.get("end_reason"),
        "series": run.get("series"),
        "agents": len(run.get("agents", [])),
        "success": (1.0 if evaluation.get("success") else 0.0) if done else None,
        "score": evaluation.get("score") if done else None,
        "cost_usd": totals["cost_usd"],
        "elapsed_s": run.get("elapsed_s"),
        "llm_calls": totals["calls"],
        "messages_sent": totals["messages_sent"],
    }


def stats(values: list[float]) -> dict[str, Any]:
    """Mean, sample standard deviation and N of the values present (None is skipped)."""
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    if not n:
        return {"n": 0, "mean": None, "sd": None}
    mean = sum(xs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 else None
    return {"n": n, "mean": round(mean, 6), "sd": round(sd, 6) if sd is not None else None}


def compare_experiments(
    experiments: list[dict[str, Any]],
    runs_of: Callable[[str], list[dict[str, Any]]],
    events_of: Callable[[str], Iterable[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """One row per experiment: its conditions in brief, its finished runs' metrics, and
    mean/sd/N per metric."""
    out = []
    for exp in experiments:
        finished = [r for r in runs_of(exp["id"]) if r["state"] == "finished"]
        rows = [run_metrics(r, events_of(r["id"])) for r in finished]
        config = exp["config"]
        out.append(
            {
                "experiment_id": exp["id"],
                "name": exp["name"],
                "agents": len(config["agents"]),
                "channels": len(config.get("channels") or []),
                "budget_usd": config["budget_usd"],
                "duration_s": config["duration_s"],
                "suite": (config.get("evaluation") or {}).get("suite"),
                "runs": rows,
                "metrics": {m: stats([r[m] for r in rows]) for m in METRICS},
            }
        )
    return out
