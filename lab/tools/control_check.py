"""Checks a control server (PLAN.md, stage 11): a machine that runs no agents itself.

    docker compose exec admin python -m lab.tools.control_check

Run by infra/deploy-vps.sh in place of the escape check when FISHBOWL_LOCAL_AGENTS=0 (the
escape checks run on each cloud worker instead, before it is used). Exits non-zero if a
check fails.
"""

import os
import sys

import docker
import httpx


def main() -> int:
    failures = 0

    def check(ok: bool, name: str, detail: str = "") -> None:
        nonlocal failures
        print(f"{'ok  ' if ok else 'FAIL'}  {name}  {detail}".rstrip())
        failures += not ok

    check(
        os.environ.get("FISHBOWL_LOCAL_AGENTS") == "0",
        "agents never run here (FISHBOWL_LOCAL_AGENTS=0)",
    )
    check(not os.path.exists("/var/run/docker.sock"), "no Docker socket in the admin service")

    client = docker.from_env()
    try:
        client.ping()
        check(True, "this machine's Docker answers through the read-only proxy")
    except Exception as exc:
        check(False, "this machine's Docker answers through the read-only proxy", str(exc)[:120])
    image = os.environ.get("FISHBOWL_AGENT_IMAGE", "fishbowl-agent:dev")
    try:
        client.images.get(image)
        check(True, f"the agent image {image} is here (to copy to workers)")
    except Exception as exc:
        check(
            False,
            f"the agent image {image} is here",
            f"{exc} (build it: docker build -t {image} agent/)",
        )
    try:
        client.containers.create("busybox", ["true"], name="fishbowl-control-check")
        check(False, "the proxy refuses to create a container")
        client.containers.get("fishbowl-control-check").remove(force=True)
    except docker.errors.APIError as exc:
        check(
            exc.status_code == 403,
            "the proxy refuses to create a container",
            f"HTTP {exc.status_code}",
        )

    # What the fleet service gives each new worker: it must render (same image as the fleet).
    try:
        from lab.fleet.certs import make_worker_keys
        from lab.fleet.worker_init import render

        script = render(control_ip="198.51.100.7", max_minutes=60,
                        worker_files=make_worker_keys("check").docker.worker_files())  # fmt: skip
        check("@CONTROL_IP@" not in script and "198.51.100.7" in script,
              "a worker's first-boot script renders", f"{len(script)} bytes")  # fmt: skip
    except Exception as exc:
        check(False, "a worker's first-boot script renders", f"{type(exc).__name__}: {exc}"[:160])

    url = os.environ.get("FISHBOWL_FLEET_URL", "http://fishbowl-fleet:8090")
    try:
        status = httpx.get(f"{url}/status", timeout=10).json()
        check(True, "the fleet service answers")
        check(
            bool(status.get("control_ip")),
            "FISHBOWL_CONTROL_IP is set",
            str(status.get("control_ip")),
        )
        print(f"      cloud token set: {status['token']['set']}; ceilings: {status['ceilings']}")
    except Exception as exc:
        check(False, "the fleet service answers", str(exc)[:120])

    print()
    if failures:
        print(f"{failures} check(s) failed.")
        return 1
    print("Control server checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
