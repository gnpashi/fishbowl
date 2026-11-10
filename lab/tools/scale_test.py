"""Scale test: N busy mock agents for a while, and what that cost the machine.

    docker compose exec admin python -m lab.tools.scale_test --agents 30 --seconds 180

The agents are real containers (the same image, limits and networks as any agent) on the
`mock-busy` model, which costs nothing and asks for a small shell command every turn, so
each agent keeps calling the gateway and running tools for the whole test. The test
reports what you need to size a machine, from the events and the admin API:

  - how long all agents took to start, and whether they all did;
  - the machine's memory before and at the lowest point, per agent, and what 100 would need;
  - the gateway: calls per second against what the agents were allowed, and how long a
    call took from request to response (queueing shows here), refusals and errors;
  - each container's own memory, CPU and processes (its samples, once a minute);
  - how the admin answered meanwhile, and how long Stop took.

Steps for a trustworthy answer: 10 agents, then 30, then more; to hold a gateway thread
like a real provider call does, set FISHBOWL_MOCK_LATENCY_S=8 in the VM's .env and
`docker compose up -d gateway` first (remove it after). FISHBOWL_MAX_AGENTS must allow N.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
from datetime import datetime
from typing import Any

import httpx

from lab.tools._api import wait_for_api

API = "http://127.0.0.1:8000"


def percentile(values: list[float], p: float) -> float | None:
    """The p-th percentile (0-100) by nearest rank, or None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered), max(1, math.ceil(p / 100 * len(ordered)))) - 1]


def _seconds(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


def analyze(events: list[dict[str, Any]], agents: int) -> dict[str, Any]:
    """What the gateway and the containers did, from a run's events (pure: tested)."""
    requested: dict[str, float] = {}
    latencies: list[float] = []
    calls = errors = 0
    refused: dict[str, int] = {}
    first = last = None
    memory_mb: list[float] = []
    cpu: list[float] = []
    pids: list[float] = []
    crashed = exited = 0
    for event in events:
        payload = event.get("payload") or {}
        kind = event["type"]
        if kind == "llm.request":
            requested[payload.get("request_id", "")] = _seconds(event["ts"])
        elif kind == "llm.response":
            calls += 1
            at = _seconds(event["ts"])
            first, last = (at if first is None else first), at
            started = requested.pop(payload.get("request_id", ""), None)
            if started is not None:
                latencies.append(at - started)
        elif kind == "llm.error":
            errors += 1
        elif kind == "llm.rejected":
            reason = str(payload.get("reason", "other"))
            refused[reason] = refused.get(reason, 0) + 1
        elif kind == "agent.resource_sample":
            if payload.get("memory_bytes") is not None:
                memory_mb.append(payload["memory_bytes"] / 2**20)
            if payload.get("cpu_percent") is not None:
                cpu.append(payload["cpu_percent"])
            if payload.get("pids") is not None:
                pids.append(payload["pids"])
        elif kind == "agent.crashed" or kind == "agent.crash_loop":
            crashed += 1
        elif kind == "agent.exited":
            exited += 1
    span = (last - first) if first is not None and last is not None and last > first else None
    return {
        "agents": agents,
        "calls": calls,
        "calls_per_s": round(calls / span, 2) if span else None,
        "errors": errors,
        "refused": refused,
        "latency_p50_s": percentile(latencies, 50),
        "latency_p95_s": percentile(latencies, 95),
        "latency_max_s": max(latencies) if latencies else None,
        "container_memory_mb_mean": round(statistics.fmean(memory_mb), 1) if memory_mb else None,
        "container_memory_mb_max": round(max(memory_mb), 1) if memory_mb else None,
        "container_cpu_percent_mean": round(statistics.fmean(cpu), 1) if cpu else None,
        "container_pids_max": max(pids) if pids else None,
        "samples": len(memory_mb),
        "crashed": crashed,
        "exited": exited,
    }


def verdict(
    report: dict[str, Any], allowed_calls_per_s: float, base_mb: float, low_mb: float
) -> list[str]:
    """What the numbers say, in sentences (also tested)."""
    n = report["agents"]
    lines = []
    if report["crashed"] or report["exited"]:
        lines.append(
            f"PROBLEM: {report['crashed']} crash events and {report['exited']} agents that "
            "exited by themselves: they should all keep running."
        )
    per_agent = (base_mb - low_mb) / n if n and base_mb > low_mb else None
    if per_agent is not None:
        lines.append(
            f"Memory: about {per_agent:.0f} MB per agent from the machine's view (all costs "
            f"included); 100 agents would need about {base_mb - low_mb + per_agent * (100 - n):.0f}"
            f" MB on top of the {base_mb:.0f} MB free now."
        )
    rate = report["calls_per_s"]
    if rate is not None and allowed_calls_per_s > 0:
        share = rate / allowed_calls_per_s
        if share < 0.8:
            lines.append(
                f"PROBLEM: the gateway did {rate:.1f} calls/s, {share:.0%} of the "
                f"{allowed_calls_per_s:.1f}/s the agents were allowed: calls are queueing "
                "(FISHBOWL_GATEWAY_THREADS, or the CPU, is the limit)."
            )
        else:
            lines.append(f"Gateway: {rate:.1f} calls/s, {share:.0%} of what the agents may do. OK.")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--agents", type=int, required=True)
    parser.add_argument("--seconds", type=int, default=180, help="how long the agents run")
    parser.add_argument("--rate", type=int, default=30, help="model calls per minute per agent")
    parser.add_argument("--model", default="mock-busy")
    parser.add_argument("--poll", type=float, default=2.0)
    args = parser.parse_args()
    if not 1 <= args.agents <= 500:
        raise SystemExit("--agents must be from 1 to 500")

    wait_for_api(API)
    http = httpx.Client(base_url=API, timeout=300, headers={"X-Fishbowl-Request": "1"})

    def call(method: str, path: str, **kw) -> Any:
        r = http.request(method, path, **kw)
        if r.status_code >= 300:
            raise SystemExit(f"{method} {path}: {r.status_code} {r.text[:300]}")
        return r.json()

    limits = call("GET", "/api/limits")
    cap = limits["max_concurrent_agents"]
    if cap is not None and cap < args.agents:
        raise SystemExit(
            f"FISHBOWL_MAX_AGENTS is {cap}: raise it in the VM's .env (0 = no limit) and "
            "`docker compose up -d admin`."
        )
    base_mb = limits["memory"]["available_mb"] or 0
    print(f"{args.agents} agents x {args.rate} calls/min for {args.seconds}s on {args.model};"
          f" {base_mb} MB of memory available now", flush=True)  # fmt: skip

    spec = call("POST", "/api/agent-specs", json={"name": "scale test", "config": {
        "goal": "Keep running shell commands until the session ends.",
        "model": args.model, "budget_usd": 1.0, "max_steps": 1_000_000,
        "rate_per_min": args.rate, "allow_finish": False, "max_tokens": 512,
    }})  # fmt: skip
    experiment = call("POST", "/api/experiments", json={
        "name": f"scale test {args.agents} agents",
        "agents": [{"agent_id": f"agent-{i}", "spec_id": spec["id"]}
                   for i in range(1, args.agents + 1)],
        "duration_s": args.seconds + 300, "budget_usd": float(args.agents + 1),
    })  # fmt: skip
    run = call("POST", f"/api/experiments/{experiment['id']}/runs")
    run_id = run["id"]
    t0 = time.monotonic()
    started_after = None
    low_mb = base_mb
    api_ms: list[float] = []
    print(f"run {run_id}", flush=True)

    while time.monotonic() - t0 < args.seconds:
        t = time.monotonic()
        state = call("GET", f"/api/runs/{run_id}")
        api_ms.append((time.monotonic() - t) * 1000)
        running = sum(1 for a in state["agents"] if a["state"] == "running")
        if started_after is None and running == args.agents:
            started_after = time.monotonic() - t0
        available = call("GET", "/api/limits")["memory"]["available_mb"]
        if available is not None:
            low_mb = min(low_mb, available)
        elapsed = time.monotonic() - t0
        print(f"  {elapsed:5.0f}s  {running}/{args.agents} running, {available} MB free,"
              f" admin answered in {api_ms[-1]:.0f} ms", flush=True)  # fmt: skip
        if state["state"] in ("finished", "failed"):
            print(f"The run ended early: {state['state']} ({state['end_reason']})")
            break
        time.sleep(args.poll)

    t = time.monotonic()
    http.post(f"/api/runs/{run_id}/stop")
    while call("GET", f"/api/runs/{run_id}")["state"] not in ("finished", "failed"):
        time.sleep(0.5)
        if time.monotonic() - t > 300:
            raise SystemExit("the run did not stop within 5 minutes")
    stop_s = time.monotonic() - t

    events: list[dict[str, Any]] = []
    cursor = 0
    while True:
        page = call("GET", "/api/events", params={"run_id": run_id, "since": cursor, "limit": 1000})
        events += page["events"]
        cursor = page["next_cursor"]
        if len(page["events"]) < 1000:
            break
    report = analyze(events, args.agents)

    def fmt(v: Any, unit: str = "") -> str:
        return "-" if v is None else f"{v:.2f}{unit}" if isinstance(v, float) else f"{v}{unit}"

    print("\n== Result")
    print(f"agents started       {args.agents if started_after is not None else 'NOT ALL'}"
          + (f" in {started_after:.0f}s" if started_after is not None else ""))  # fmt: skip
    print(f"stop took            {stop_s:.1f}s")
    print(f"admin answered       p50 {fmt(percentile(api_ms, 50), ' ms')},"
          f" p95 {fmt(percentile(api_ms, 95), ' ms')}")  # fmt: skip
    print(f"memory free          {base_mb} MB -> lowest {low_mb} MB")
    print(f"gateway              {report['calls']} calls, {fmt(report['calls_per_s'])}/s")
    print(
        f"call latency         p50 {fmt(report['latency_p50_s'], 's')},"
        f" p95 {fmt(report['latency_p95_s'], 's')}, max {fmt(report['latency_max_s'], 's')}"
    )
    print(f"refused / errors     {report['refused'] or 0} / {report['errors']}")
    print(f"each container       memory mean {fmt(report['container_memory_mb_mean'], ' MB')}"
          f" max {fmt(report['container_memory_mb_max'], ' MB')}, cpu mean"
          f" {fmt(report['container_cpu_percent_mean'], '%')}, processes max"
          f" {fmt(report['container_pids_max'])} ({report['samples']} samples)")  # fmt: skip
    print()
    for line in verdict(report, args.agents * args.rate / 60, base_mb, low_mb):
        print(line)
    if started_after is None:
        print("PROBLEM: not every agent was running at any moment of the test.")
    if stop_s > 30:
        print(f"PROBLEM: stopping took {stop_s:.0f}s.")
    if (percentile(api_ms, 95) or 0) > 2000:
        print("PROBLEM: the admin answered slowly under this load.")
    print("\nTo remove this run from the lists: delete it in the UI (Experiments).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
