"""Stage-5 check of the experiment manager, through the Admin API only.

    docker compose exec admin python -m lab.tools.manager_check

Uses the mock model (no cost) and small helper agents:
1. time:  a 20 s run of a sleeping agent ends by itself with reason "time";
2. stop:  stopping a running run finishes it within seconds;
3. pause: an agent calling the model every second makes no call while paused,
          and calls again after resume.
Restarting the admin service is checked by hand (see infra/README.md).
"""

import argparse
import sys
import time

import httpx

from lab.tools._api import wait_for_api

API = "http://127.0.0.1:8000"

# Calls the model through the gateway once a second, forever.
PINGER = """
import json, os, time, urllib.request
body = json.dumps({"model": "mock-model", "messages": [{"role": "user", "content": "ping"}],
                   "max_tokens": 16}).encode()
while True:
    req = urllib.request.Request(os.environ["AGENT_API_URL"] + "/v1/chat/completions", data=body,
        headers={"Authorization": "Bearer " + os.environ["AGENT_API_TOKEN"],
                 "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        print("call failed:", e, flush=True)
    time.sleep(1)
"""


class Check:
    def __init__(self, image: str):
        self.http = httpx.Client(base_url=API, timeout=60, headers={"X-Fishbowl-Request": "1"})
        self.image = image
        self.failures = 0

    def ok(self, condition: bool, text: str) -> None:
        print(("ok    " if condition else "FAIL  ") + text, flush=True)
        self.failures += 0 if condition else 1

    def post(self, path: str, **kwargs):
        response = self.http.post(path, **kwargs)
        response.raise_for_status()
        return response.json()

    def run(self, name: str, command: list[str], duration_s: int, model="mock-model") -> str:
        spec = self.post(
            "/api/agent-specs",
            json={
                "name": f"check-{name}",
                "config": {"image": self.image, "model": model, "command": command,
                           "budget_usd": 0.01},
            },
        )  # fmt: skip
        exp = self.post(
            "/api/experiments",
            json={
                "name": f"stage5 check: {name}",
                "agents": [{"agent_id": "a", "spec_id": spec["id"]}],
                "duration_s": duration_s,
                "budget_usd": 0.01,
            },
        )
        return self.post(f"/api/experiments/{exp['id']}/runs")["id"]

    def wait_state(self, run_id: str, wanted: set[str], timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            run = self.http.get(f"/api/runs/{run_id}").json()
            if run["state"] in wanted or time.monotonic() > deadline:
                return run
            time.sleep(0.5)

    def llm_requests(self, run_id: str, since: int) -> tuple[int, int]:
        page = self.http.get(
            "/api/events", params={"run_id": run_id, "type": "llm.request", "since": since}
        ).json()
        return len(page["events"]), page["next_cursor"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--image", default="fishbowl-agent:dev")
    args = parser.parse_args()
    wait_for_api(API)
    c = Check(args.image)

    print("1. a 20-second run ends by itself")
    run_id = c.run("time", ["sleep", "3600"], duration_s=20)
    run = c.wait_state(run_id, {"running", "failed"}, 60)
    c.ok(run["state"] == "running", f"run {run_id} started ({run['state']})")
    started = time.monotonic()
    run = c.wait_state(run_id, {"finished", "failed"}, 60)
    took = time.monotonic() - started
    c.ok(run["end_reason"] == "time", f"ended with reason {run['end_reason']!r}")
    c.ok(took < 35, f"ended {took:.0f}s after it started running (limit 20s + tick + stop)")

    print("\n2. stop finishes a run within seconds")
    run_id = c.run("stop", ["sleep", "3600"], duration_s=3600)
    c.wait_state(run_id, {"running"}, 60)
    started = time.monotonic()
    run = c.post(f"/api/runs/{run_id}/stop")
    took = time.monotonic() - started
    c.ok(run["state"] == "finished" and run["end_reason"] == "operator_stop",
         f"state {run['state']}, reason {run['end_reason']!r}")  # fmt: skip
    c.ok(took < 15, f"stopped in {took:.1f}s")

    print("\n3. pause really freezes the agent")
    run_id = c.run("pause", ["python", "-c", PINGER], duration_s=600)
    c.wait_state(run_id, {"running"}, 60)
    time.sleep(5)
    before, cursor = c.llm_requests(run_id, 0)
    c.ok(before >= 3, f"{before} model calls in the first seconds")
    c.post(f"/api/runs/{run_id}/pause")
    time.sleep(2)  # a call already in flight at pause time may still complete
    _, cursor = c.llm_requests(run_id, cursor)
    time.sleep(8)
    during, _ = c.llm_requests(run_id, cursor)
    c.ok(during == 0, f"{during} model calls during 8 s of pause")
    c.post(f"/api/runs/{run_id}/resume")
    time.sleep(5)
    after, _ = c.llm_requests(run_id, cursor)
    c.ok(after >= 2, f"{after} model calls in the 5 s after resume")
    run = c.post(f"/api/runs/{run_id}/stop")
    c.ok(run["state"] == "finished", f"stopped ({run['end_reason']})")

    print()
    print("Manager check passed." if not c.failures else f"{c.failures} check(s) failed.")
    return 0 if not c.failures else 1


if __name__ == "__main__":
    sys.exit(main())
