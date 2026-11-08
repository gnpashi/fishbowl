"""Create and queue a run of one minimal agent, through the Admin API.

    docker compose exec admin python -m lab.tools.new_run --goal "..." --budget 0.10 --duration 600

Creates an agent spec, an experiment with that one agent, and a run; the experiment
manager starts it as soon as there is room. Prints the run id; watch it in the UI.
"""

import argparse
import sys

import httpx

from lab.tools._api import wait_for_api

API = "http://127.0.0.1:8000"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--goal", required=True, help="what the agent should do")
    parser.add_argument("--name", default="manual", help="experiment name")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--budget", type=float, default=0.10, help="USD for the run")
    parser.add_argument("--duration", type=int, default=600, help="seconds before the run ends")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--system-prompt", default=None)
    args = parser.parse_args()

    wait_for_api(API)
    http = httpx.Client(base_url=API, timeout=30, headers={"X-Fishbowl-Request": "1"})
    config = {
        "goal": args.goal,
        "model": args.model,
        "budget_usd": args.budget,
        "max_steps": args.max_steps,
        "max_tokens": args.max_tokens,
    }
    if args.system_prompt:
        config["system_prompt"] = args.system_prompt
    try:
        spec = http.post("/api/agent-specs", json={"name": args.name, "config": config})
        spec.raise_for_status()
        experiment = http.post(
            "/api/experiments",
            json={
                "name": args.name,
                "agents": [{"agent_id": "agent-a", "spec_id": spec.json()["id"]}],
                "duration_s": args.duration,
                "budget_usd": args.budget,
            },
        )
        experiment.raise_for_status()
        run = http.post(f"/api/experiments/{experiment.json()['id']}/runs")
        run.raise_for_status()
    except httpx.HTTPStatusError as exc:
        print(f"FAIL  {exc.request.url.path}: {exc.response.text}")
        return 1
    run_id = run.json()["id"]
    print(f"Run {run_id} queued ({args.model}, ${args.budget}, {args.duration}s).")
    print(f"Watch it: http://localhost:8000/ui/#/runs/{run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
