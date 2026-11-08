"""Sandbox escape check, run in the lab VM before any long experiment.

    docker build -t fishbowl-agent:dev agent/
    docker compose exec admin python -m lab.tools.escape_check

Starts real agent containers next to the real gateway and tries to break out of
them. Exits non-zero if any check fails. The disk-quota check is required here.
"""

import argparse
import sys

import docker

from lab.runner.docker_runner import DEFAULT_GATEWAY_CONTAINER, DockerRunner
from lab.runner.escape import run_escape_checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--image", default="fishbowl-agent:dev")
    parser.add_argument("--gateway-container", default=DEFAULT_GATEWAY_CONTAINER)
    parser.add_argument(
        "--allow-no-disk-quota",
        action="store_true",
        help="report a missing disk quota as skipped instead of failed (development only)",
    )
    args = parser.parse_args()

    client = docker.from_env()
    runner = DockerRunner(client, gateway_container=args.gateway_container)
    problem = runner.disk_quota_problem()
    if problem:
        print(f"disk quota: {problem}")
        if not args.allow_no_disk_quota:
            print("FAIL  disk quota is required; fix it before running agents.")
            return 1
        runner.require_disk_quota = False

    print(f"Escape check with image {args.image}, gateway {args.gateway_container}\n")
    checks = run_escape_checks(
        client,
        runner,
        image=args.image,
        require_disk_quota=not args.allow_no_disk_quota,
        log=print,
    )
    failed = [c for c in checks if c.passed is False]
    skipped = [c for c in checks if c.passed is None]
    passed = len(checks) - len(failed) - len(skipped)
    print(f"\n{passed} passed, {len(failed)} failed, {len(skipped)} skipped")
    if failed:
        print("Do not run agents until every check passes.")
        return 1
    print("All escape checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
