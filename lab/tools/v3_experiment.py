"""The v3 §6 comparative experiment, end to end, through the Admin API.

    docker compose exec admin python -m lab.tools.v3_experiment --repetitions 5

Three experiments on the same task (an evaluation suite with hidden tests), the same
total budget and the same time:
  A  three agents in one channel (they can talk) with a shared file space (they can
     split the work; files there count for each of them),
  B  three isolated agents (same goal, no communication),
  C  one agent with the whole budget.
Each is repeated N times, one run at a time (so at most 3 agents run at once on the
small VM), then the comparison table is printed: success, score, cost, time, model
calls and messages, as mean ± sd and N. A and B differ only in communication (a channel
and a shared space); B and C in the number of agents with the budget held constant
(SPEC v3 §6). Every agent is told how much time is left.

The default suite is `codebook`, with its ten facts split between the agents of each
run (nobody holds both facts of a function; the one agent of C holds them all). The
earlier runs, on `intervals` and `toolkit` with the whole task given to everyone, were
ceilings: every run of every condition scored full marks, so nothing could be told
apart. With split facts, isolated agents (B) cannot finish by construction, C shows what
one agent does with everything, and A's score measures what communication carries.

--model mock-model runs the whole pipeline at no cost (the mock writes no solution, so
every evaluation fails: that is the expected result of a dry run).
"""

from __future__ import annotations

import argparse
import sys
import time

import httpx

from lab.tools._api import wait_for_api

API = "http://127.0.0.1:8000"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--suite", default="codebook")
    parser.add_argument(
        "--no-split",
        action="store_true",
        help="give every agent the whole task even if the suite has facts",
    )
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--budget", type=float, default=0.30, help="USD per run (all its agents)")
    parser.add_argument(
        "--duration",
        type=int,
        default=None,
        help="seconds per run (default: the suite's suggestion, else 600)",
    )
    parser.add_argument(
        "--no-shared", action="store_true", help="no shared file space for A (communication only)"
    )
    parser.add_argument("--rate", type=int, default=6, help="model calls per minute per agent")
    parser.add_argument("--name", default="v3", help="prefix of the experiment names")
    args = parser.parse_args()

    wait_for_api(API)
    http = httpx.Client(base_url=API, timeout=60, headers={"X-Fishbowl-Request": "1"})

    def post(path: str, body: dict) -> dict:
        r = http.post(path, json=body)
        if r.status_code >= 300:
            raise SystemExit(f"{path}: {r.status_code} {r.text}")
        return r.json()

    suites = {s["name"]: s for s in http.get("/api/eval-suites").json()}
    if args.suite not in suites:
        raise SystemExit(f"unknown suite {args.suite!r}; available: {sorted(suites)}")
    task = suites[args.suite]["task"]
    split = bool(suites[args.suite].get("facts")) and not args.no_split
    duration = args.duration or suites[args.suite].get("suggested_duration_s") or 600
    print(f"suite {args.suite}, {duration} s per run, ${args.budget} per run", flush=True)

    def spec(name: str, budget: float) -> str:
        config = {"goal": task, "model": args.model, "budget_usd": budget,
                  "rate_per_min": args.rate, "max_steps": 200, "allow_finish": True,
                  "show_time_left": True}  # fmt: skip
        return post("/api/agent-specs", {"name": name, "config": config})["id"]

    three = ["agent-1", "agent-2", "agent-3"]
    third = round(args.budget / 3, 6)
    shared = None if args.no_shared else {"spaces": [{"name": "team", "members": three}]}
    designs = [
        ("A (3, talking)", [(a, spec(f"{args.name} A", third)) for a in three],
         [{"name": "team", "members": three}], shared),
        ("B (3, isolated)", [(a, spec(f"{args.name} B", third)) for a in three], [], None),
        ("C (1, whole budget)", [("agent-1", spec(f"{args.name} C", args.budget))], [], None),
    ]  # fmt: skip
    experiments = []
    for label, agents, channels, world in designs:
        exp = post("/api/experiments", {
            "name": f"{args.name} {args.suite} {label}",
            "agents": [{"agent_id": a, "spec_id": s} for a, s in agents],
            "duration_s": duration, "budget_usd": args.budget, "channels": channels,
            "evaluation": {"suite": args.suite, "aggregate": "any",
                           **({"split": True} if split else {})},
            **({"world": world} if world else {}),
        })  # fmt: skip
        experiments.append(exp)
        print(f"created {exp['id']}  {exp['name']}", flush=True)

    total = len(experiments) * args.repetitions
    done = 0
    for exp in experiments:  # one experiment at a time, its repetitions one after another
        runs = post(f"/api/experiments/{exp['id']}/series",
                    {"repetitions": args.repetitions, "mode": "sequential"})  # fmt: skip
        for run in runs:
            while True:
                state = http.get(f"/api/runs/{run['id']}").json()
                evaluation = state.get("evaluation") or {}
                if state["state"] in ("finished", "failed") and evaluation.get("status") == "done":
                    break
                if state["state"] == "failed":
                    break
                time.sleep(10)
            done += 1
            result = "✓" if evaluation.get("success") else "✗"
            print(f"[{done}/{total}] {exp['name']}  {run['id']}  {state['state']}"
                  f" ({state.get('end_reason')})  {result} score {evaluation.get('score')}"
                  f"  ${state['budget']['spent_usd']:.4f}", flush=True)  # fmt: skip

    ids = ",".join(e["id"] for e in experiments)
    rows = http.get("/api/comparison", params={"experiments": ids}).json()
    columns = [("success", 100, 0), ("score", 100, 0), ("cost_usd", 1, 4), ("elapsed_s", 1, 0),
               ("llm_calls", 1, 1), ("messages_sent", 1, 1)]  # fmt: skip
    print("\n" + "experiment".ljust(24) + "  N  " + "".join(c[0].ljust(15) for c in columns))
    for r in rows:
        cells = [_cell(r["metrics"][key], scale, digits) for key, scale, digits in columns]
        print(f"{r['name'][:24]:24} {len(r['runs']):2}  " + "".join(c.ljust(15) for c in cells))
    tests = http.get("/api/comparison", params={"experiments": ids, "tests": "true"}).json()
    print("\ndifferences (permutation test, p adjusted for all tests by Holm):")
    for t in tests["differences"]:
        if t["metric"] in ("score", "success"):
            pair = f"{t['a_name'][:30]} -> {t['b_name'][:30]}"
            p = f"p={t['p']:.3f}  adjusted={t['p_adjusted']:.3f}"
            print(f"  {pair}  {t['metric']}: {t['difference']:+.3f}  {p}")
    print("\nSee also Compare in the UI. A difference needs more than a few runs to mean much.")
    return 0


def _cell(stat: dict, scale: float, digits: int) -> str:
    """mean ± sd of one metric (scaled), or - when there are no values."""
    if stat["mean"] is None:
        return "-"
    sd = f"±{stat['sd'] * scale:.{digits}f}" if stat["sd"] is not None else ""
    return f"{stat['mean'] * scale:.{digits}f}{sd}"


if __name__ == "__main__":
    sys.exit(main())
