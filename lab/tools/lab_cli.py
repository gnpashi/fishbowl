"""Run and read experiments from a shell on the control server, through the Admin API.

    python3 lab/tools/lab_cli.py check designs/first-pair.yaml
    python3 lab/tools/lab_cli.py run designs/first-pair.yaml          # shows what it would start
    python3 lab/tools/lab_cli.py run designs/first-pair.yaml --yes    # starts it
    python3 lab/tools/lab_cli.py wait run-1234abcd                    # until ended and scored
    python3 lab/tools/lab_cli.py export run-1234abcd -o ~/exports     # downloads and unpacks
    python3 lab/tools/lab_cli.py runs                                 # the latest runs
    python3 lab/tools/lab_cli.py bundle ../fishbowl-data/batches/2026-11-22-x \
        --experiment exp-1234abcd --experiment exp-5678ef01             # a batch, with its index

Standard library only, so it runs as any user with python3 (no Docker, no lab code): it
only calls the Admin API on this machine (FISHBOWL_ADMIN_URL, default
http://127.0.0.1:8100), like the UI does. `run` starts nothing without --yes: it prints
the design's agents, budget, length and machine first, for the person to approve.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("FISHBOWL_ADMIN_URL", "http://127.0.0.1:8100").rstrip("/")
ENDED = ("finished", "failed")


def call(method: str, path: str, body: dict | None = None, raw: bool = False, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("X-Fishbowl-Request", "1")  # the Admin API's guard on changes
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:2000]
        raise SystemExit(f"{method} {path}: HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"cannot reach the Admin API at {BASE}: {exc.reason}") from exc
    return payload if raw else json.loads(payload or b"null")


def usd(x) -> str:
    return "?" if x is None else f"${x:.4f}"


def show_check(result: dict) -> None:
    if not result["ok"]:
        print("NOT valid:")
        for error in result["errors"]:
            print(f"  - {error}")
        return
    d = result["design"]
    agents = sum(len(g.get("agents") or []) for g in d.get("groups") or [])
    reps = d.get("repetitions", 1)
    print(f"valid: {d['name']!r}")
    print(f"  {agents} agents, {d['duration_s']} s, at most ${d['budget_usd']} per run,"
          f" {reps} run(s) -> model calls at most ${d['budget_usd'] * reps:.2f}")  # fmt: skip
    if d.get("worker"):
        print(f"  machine: {d['worker']}")
    if d.get("evaluation"):
        print(f"  evaluation: {d['evaluation']}")
    if d.get("auto_analysis"):
        print(f"  automatic analyst: {d['auto_analysis']}")


def cmd_check(args) -> int:
    result = call("POST", "/api/designs/check", {"yaml": Path(args.file).read_text()})
    show_check(result)
    return 0 if result["ok"] else 1


def cmd_run(args) -> int:
    text = Path(args.file).read_text()
    result = call("POST", "/api/designs/check", {"yaml": text})
    show_check(result)
    if not result["ok"]:
        return 1
    if not args.yes:
        print("\nNothing started. Ask the person to approve, then run again with --yes.")
        return 2
    made = call("POST", "/api/designs/run", {"yaml": text, "start": True})
    print(f"\nstarted experiment {made['experiment']['id']}:")
    for run in made["runs"]:
        print(f"  {run['id']}  ({run['state']})")
    return 0


def run_line(run: dict) -> str:
    budget = run.get("budget") or {}
    evaluation = run.get("evaluation") or {}
    score = evaluation.get("score")
    return (f"{run['id']}  {run['state']:<9} {run.get('end_reason') or '':<16}"
            f" spent {usd(budget.get('spent_usd'))} of {usd(budget.get('budget_usd'))}"
            f"  score {score if score is not None else '-'}"
            f" ({evaluation.get('status', 'no evaluation')})"
            f"  {run.get('experiment_name', '')}")  # fmt: skip


def cmd_status(args) -> int:
    run = call("GET", f"/api/runs/{args.run}")
    print(run_line(run))
    if args.agents:
        for agent in run.get("agents") or []:
            print(f"  {agent.get('agent_id')}: {agent.get('state')} "
                  f"{json.dumps(agent.get('budget') or {})[:120]}")  # fmt: skip
    return 0


def cmd_wait(args) -> int:
    deadline = time.time() + args.timeout
    last = None
    while True:
        run = call("GET", f"/api/runs/{args.run}")
        line = run_line(run)
        if line != last:
            print(time.strftime("%H:%M:%S"), line, flush=True)
            last = line
        evaluation = run.get("evaluation") or {}
        settled = not evaluation or evaluation.get("status") not in ("pending", "running")
        if run["state"] in ENDED and settled:
            return 0
        if time.time() > deadline:
            print(f"still not ended after {args.timeout} s")
            return 3
        time.sleep(args.every)


def cmd_export(args) -> int:
    data = call("GET", f"/api/runs/{args.run}/export", raw=True, timeout=600)
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{args.run}.tar.gz"
    archive.write_bytes(data)
    target = out / args.run
    target.mkdir(exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter="data")  # no links or paths outside the folder
    print(f"{archive} ({len(data) // 1024} KB), unpacked in {target}")
    return 0


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "experiment"


def summarize_export(data: bytes) -> dict:
    """What an export says about its run, from its own files: each agent's last status,
    its evaluation (score, version, the file scored) and what its calls cost."""
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        events_member = next((m for m in tar if m.name.endswith("/events.jsonl")), None)
        if events_member is None:
            return {}
        raw = tar.extractfile(events_member).read().decode("utf-8", errors="replace")
    agents: dict[str, dict] = {}
    cost = 0.0
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        a, p = e.get("agent_id"), e.get("payload") or {}
        if e.get("type") == "agent.report" and a and p.get("kind") == "status":
            agents.setdefault(a, {})["last_status"] = (p.get("data") or {}).get("state")
        elif e.get("type") == "eval.result" and a:
            agents.setdefault(a, {}).update(
                {k: p[k] for k in ("score", "passed", "total", "version", "solution") if k in p}
            )
        elif e.get("type") == "budget.settled":
            cost += p.get("actual_usd") or 0
            if a:
                info = agents.setdefault(a, {})
                info["cost_usd"] = round(info.get("cost_usd", 0) + (p.get("actual_usd") or 0), 6)
                info["calls"] = info.get("calls", 0) + 1
    return {"cost_usd": round(cost, 6), "agents": dict(sorted(agents.items()))}


def cmd_bundle(args) -> int:
    """Download the exports of a batch of ended runs into OUT, one folder per experiment,
    with index.json and INDEX.md: each run's result, cost and length, and each agent's
    last status and evaluation, read from the exports themselves."""
    out = Path(args.out).expanduser()
    runs = call("GET", "/api/runs?view=list")
    wanted = [r for r in runs if r["id"] in set(args.runs or [])
              or r["experiment_id"] in set(args.experiment or [])]  # fmt: skip
    if not wanted:
        print("no runs match")
        return 1
    index = []
    for run in wanted:
        if run["state"] not in ENDED:
            print(f"skipped {run['id']}: it has not ended ({run['state']})")
            continue
        full = call("GET", f"/api/runs/{run['id']}")
        folder = out / slug(full.get("experiment_name") or run["experiment_id"])
        folder.mkdir(parents=True, exist_ok=True)
        data = call("GET", f"/api/runs/{run['id']}/export", raw=True, timeout=600)
        (folder / f"{run['id']}.tar.gz").write_bytes(data)
        evaluation = full.get("evaluation") or {}
        entry = {
            "run": run["id"], "experiment": run["experiment_id"],
            "experiment_name": full.get("experiment_name"), "state": full["state"],
            "end_reason": full.get("end_reason"), "started_at": full.get("started_at"),
            "elapsed_s": full.get("elapsed_s"), "score": evaluation.get("score"),
            "export": f"{folder.name}/{run['id']}.tar.gz", "export_kb": len(data) // 1024,
            **summarize_export(data),
        }  # fmt: skip
        index.append(entry)
        print(f"{entry['export']}  score {entry['score']}  ${entry.get('cost_usd', 0):.4f}")
    (out / "index.json").write_text(json.dumps({"runs": index}, indent=1) + "\n")
    lines = ["| experiment | run | score | cost | elapsed | agents: last status | versions |",
             "|---|---|---|---|---|---|---|"]  # fmt: skip
    for e in index:
        agents = e.get("agents") or {}
        statuses = ", ".join(
            f"{k} {v}"
            for k, v in sorted(_count(a.get("last_status") for a in agents.values()).items())
        )
        versions = ", ".join(
            f"{k} {v}" for k, v in sorted(_count(a.get("version") for a in agents.values()).items())
        )
        cost = e.get("cost_usd", 0)
        lines.append(f"| {e['experiment_name']} | `{e['run']}` | {e['score']} | ${cost:.4f}"
                     f" | {e['elapsed_s']} s | {statuses} | {versions or '-'} |")  # fmt: skip
    (out / "INDEX.md").write_text("# Runs in this batch\n\n" + "\n".join(lines) + "\n")
    print(f"\n{len(index)} runs in {out} (index.json, INDEX.md)")
    return 0


def _count(values) -> dict:
    out: dict[str, int] = {}
    for v in values:
        if v is not None:
            out[str(v)] = out.get(str(v), 0) + 1
    return out


def cmd_runs(args) -> int:
    runs = call("GET", "/api/runs?view=list")
    for run in runs[-args.last :]:
        print(run_line(run))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="check a design (YAML) without starting anything")
    p.add_argument("file")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("run", help="check a design, and with --yes start it")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true", help="the person approved: start it")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("status", help="a run's state, spending and score")
    p.add_argument("run")
    p.add_argument("--agents", action="store_true")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("wait", help="wait until a run has ended and been scored")
    p.add_argument("run")
    p.add_argument("--timeout", type=int, default=7200)
    p.add_argument("--every", type=int, default=15)
    p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("export", help="download a run's export and unpack it")
    p.add_argument("run")
    p.add_argument("-o", "--out", default="~/fishbowl-exports")
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("bundle", help="a batch's exports and an index, e.g. for fishbowl-data")
    p.add_argument("out", help="the batch's folder, e.g. ../fishbowl-data/batches/2026-11-22-x")
    p.add_argument("--experiment", action="append", help="every ended run of it (repeatable)")
    p.add_argument("--runs", nargs="*", help="these runs")
    p.set_defaults(fn=cmd_bundle)
    p = sub.add_parser("runs", help="the latest runs")
    p.add_argument("--last", type=int, default=15)
    p.set_defaults(fn=cmd_runs)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
