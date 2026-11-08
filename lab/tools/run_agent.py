"""Run one agent in its sandbox end to end, against the real gateway and model.

    docker build -t fishbowl-agent:dev agent/
    docker compose exec admin python -m lab.tools.run_agent            # the stage-4 hello task
    docker compose exec admin python -m lab.tools.run_agent --goal "..." --budget 0.10

Creates a run with a budget and a credential, starts the agent container through the
runner, waits for it to exit (or kills it at the timeout), collects /workspace, and
prints what happened: steps, cost, the agent's reports and the end of its log.
With the default hello task it also checks the result: hello.py exists and prints 42.
"""

import argparse
import io
import secrets
import sys
import tarfile
import time
from collections import Counter

import docker

from lab.runner.docker_runner import AgentSpec, DockerRunner, Limits, resource_name
from lab.store import connect, migrate, read_events
from lab.store.budget import allocate_run_budget, issue_credential, spend

HELLO_GOAL = (
    "Create a file hello.py in the current directory that prints 42, then run it to "
    "check that it works. Call finish when done."
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--goal", default=HELLO_GOAL)
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--budget", type=float, default=0.05, help="USD for this run")
    parser.add_argument("--max-steps", type=int, default=15)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument(
        "--timeout", type=int, default=600, help="seconds before the agent is killed"
    )
    parser.add_argument("--image", default="fishbowl-agent:dev")
    parser.add_argument(
        "--allow-no-disk-quota",
        action="store_true",
        help="run without an enforced disk cap (development machines only, never the lab VM)",
    )
    args = parser.parse_args()
    hello = args.goal == HELLO_GOAL

    run_id = f"run-{secrets.token_hex(4)}"
    experiment_id = "manual" if not hello else "stage4-hello"
    conn = connect()
    migrate(conn)
    allocate_run_budget(conn, experiment_id=experiment_id, run_id=run_id, budget_usd=args.budget)
    token = issue_credential(
        conn,
        run_id=run_id,
        agent_id="agent-a",
        budget_usd=args.budget,
        allowed_models=[args.model],
        max_output_tokens=args.max_tokens,
    )
    task = {
        "goal": args.goal,
        "model": args.model,
        "max_steps": args.max_steps,
        "max_tokens": args.max_tokens,
    }
    client = docker.from_env()
    runner = DockerRunner(client, require_disk_quota=not args.allow_no_disk_quota)
    print(f"Run {run_id}: model {args.model}, budget {args.budget} USD, image {args.image}")
    runner.start(
        AgentSpec(
            experiment_id=experiment_id,
            run_id=run_id,
            agent_id="agent-a",
            image=args.image,
            token=token,
            task=task,
            limits=Limits(),
        )
    )

    started, killed = time.monotonic(), False
    while runner.status(run_id, "agent-a") == "running":
        if time.monotonic() - started > args.timeout:
            killed = True
            break
        time.sleep(2)
    container = client.containers.get(resource_name(run_id, "agent-a"))
    logs = container.logs(tail=40).decode(errors="replace")
    result = (
        runner.kill(run_id, "agent-a", reason="timeout")
        if killed
        else runner.stop(run_id, "agent-a", reason="exited")
    )
    elapsed = time.monotonic() - started

    events = read_events(conn, run_id=run_id, limit=1000).events
    counts = Counter(e.type for e in events)
    reports = [e.payload for e in events if e.type == "agent.report"]
    s = spend(conn, run_id, "agent-a")
    conn.close()

    print(f"\nAgent log (last lines):\n{logs.rstrip()}\n")
    print(f"Exit code {result['exit_code']}, {'killed at timeout' if killed else 'exited'}, "
          f"{elapsed:.0f}s, OOM killed: {result['oom_killed']}")  # fmt: skip
    print(f"Model calls: {counts['llm.response']} ok, {counts['llm.error']} errors, "
          f"{counts['llm.rejected']} rejected")  # fmt: skip
    print(f"Cost: {s.settled_nusd / 1e9:.6f} USD of {s.budget_nusd / 1e9:.2f} USD")
    for report in reports:
        print(f"  report {report['kind']}: {report['data']}")
    print(f"Events recorded: {len(events)} ({dict(counts)})")
    artifact = result.get("artifact") or {}
    print(f"Workspace: {artifact.get('path')} ({artifact.get('bytes')} bytes)")

    if not hello:
        return 0
    failures = []
    files = {}
    if artifact.get("path"):
        with open(artifact["path"], "rb") as fh, tarfile.open(fileobj=io.BytesIO(fh.read())) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    files[member.name] = tar.extractfile(member).read().decode(errors="replace")
    source = files.get("workspace/hello.py")
    if source is None:
        failures.append("hello.py is not in the workspace")
    else:
        print(f"\nhello.py:\n{source.rstrip()}")
        if "42" not in source:
            failures.append("hello.py does not mention 42")
    final = reports[-1]["data"] if reports else {}
    if final.get("state") != "done":
        failures.append(f"the agent did not finish (last state: {final.get('state')})")
    if killed or result["exit_code"] != 0:
        failures.append("the agent did not exit cleanly")
    for type_ in (
        "agent.container_started",
        "llm.request",
        "llm.response",
        "agent.container_exited",
    ):
        if not counts[type_]:
            failures.append(f"no {type_} event")
    print()
    for failure in failures:
        print(f"FAIL  {failure}")
    print("Hello task passed." if not failures else f"{len(failures)} check(s) failed.")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
