"""Metrics of runs, derived from their events, and their comparison across experiments.

Per finished run: success and score (from the evaluation, if the experiment has one),
cost, time, model calls, messages sent and number of agents. Per experiment: the mean,
standard deviation, N and a 95% confidence interval of each, over its finished runs
(Wilson's interval for the success rate, Student's t for the others). Between every two
experiments: the difference of means and a two-sided permutation test (exact when the
groups are small, else 20,000 shuffles with a fixed seed), with p-values adjusted for
the number of tests (Holm). Nothing here is interpreted: a comparison says what
happened and how sure the numbers allow us to be, not why.
"""

from __future__ import annotations

import itertools
import math
import random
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


# Two-sided 97.5% quantiles of Student's t for 1..30 degrees of freedom.
T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201,
        2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074,
        2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]  # fmt: skip
EXACT_LIMIT = 20_000  # splits to enumerate before switching to random shuffles
SHUFFLES = 20_000


def _values(values) -> list[float]:
    return [float(v) for v in values if v is not None]


def stats(values: list[float], proportion: bool = False) -> dict[str, Any]:
    """Mean, sample standard deviation, N and a 95% confidence interval of the values
    present (None is skipped). `proportion`: 0/1 values, Wilson's interval."""
    xs = _values(values)
    n = len(xs)
    if not n:
        return {"n": 0, "mean": None, "sd": None, "ci": None}
    mean = sum(xs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 else None
    if proportion:
        z = 1.96
        centre = (mean + z * z / (2 * n)) / (1 + z * z / n)
        half = z * math.sqrt(mean * (1 - mean) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        ci = [max(0.0, centre - half), min(1.0, centre + half)]
    elif sd is not None:
        t = T975[n - 2] if n - 1 <= len(T975) else 1.96
        ci = [mean - t * sd / math.sqrt(n), mean + t * sd / math.sqrt(n)]
    else:
        ci = None
    return {"n": n, "mean": round(mean, 6), "sd": round(sd, 6) if sd is not None else None,
            "ci": [round(c, 6) for c in ci] if ci else None}  # fmt: skip


def permutation_p(a: list[float], b: list[float], seed: int = 0) -> float:
    """Two-sided p-value of the difference of means under random relabelling."""
    a, b = _values(a), _values(b)
    if not a or not b:
        return 1.0
    pooled, na = a + b, len(a)
    observed = abs(sum(a) / na - sum(b) / len(b))
    total = sum(pooled)

    def diff(sum_a: float) -> float:
        return abs(sum_a / na - (total - sum_a) / len(b))

    eps = 1e-12
    if math.comb(len(pooled), na) <= EXACT_LIMIT:
        hits = count = 0
        for idx in itertools.combinations(range(len(pooled)), na):
            count += 1
            hits += diff(sum(pooled[i] for i in idx)) >= observed - eps
        return hits / count
    rng = random.Random(seed)
    hits = 0
    for _ in range(SHUFFLES):
        rng.shuffle(pooled)
        hits += diff(sum(pooled[:na])) >= observed - eps
    return (hits + 1) / (SHUFFLES + 1)


def holm(pvalues: list[float]) -> list[float]:
    """Holm's step-down adjustment (controls the chance of any false positive)."""
    order = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted, running = [0.0] * len(pvalues), 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(pvalues) - rank) * pvalues[i]))
        adjusted[i] = running
    return adjusted


def differences(rows: list[dict[str, Any]], metrics=("success", "score", "cost_usd", "elapsed_s")):
    """Every pair of experiments, for each metric both have values for: the difference
    of means (b - a), the raw and Holm-adjusted permutation p-values, and N on each side."""
    tests = []
    for a, b in itertools.combinations(rows, 2):
        for m in metrics:
            va, vb = [r[m] for r in a["runs"]], [r[m] for r in b["runs"]]
            xa, xb = _values(va), _values(vb)
            if not xa or not xb:
                continue
            tests.append({
                "a": a["experiment_id"], "b": b["experiment_id"], "metric": m,
                "a_name": a["name"], "b_name": b["name"], "n_a": len(xa), "n_b": len(xb),
                "difference": round(sum(xb) / len(xb) - sum(xa) / len(xa), 6),
                "p": round(permutation_p(xa, xb), 6),
            })  # fmt: skip
    for t, adj in zip(tests, holm([t["p"] for t in tests]), strict=True):
        t["p_adjusted"] = round(adj, 6)
    return tests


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
                "metrics": {
                    m: stats([r[m] for r in rows], proportion=m == "success") for m in METRICS
                },
            }
        )
    return out
