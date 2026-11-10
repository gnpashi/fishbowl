"""Sandbox escape tests: real containers, real Docker. Each check passes only if the
escape attempt fails (and its control succeeds). Skipped when Docker is unavailable.

The disk-quota check needs Docker on XFS with project quotas (the lab VM has it).
Set FISHBOWL_REQUIRE_DISK_QUOTA=1 to make its absence a failure instead of a skip.
"""

import os
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from lab.runner.docker_runner import DockerRunner  # noqa: E402
from lab.runner.escape import LABEL_ESCAPE, run_escape_checks  # noqa: E402
from lab.store import connect, migrate  # noqa: E402

pytestmark = [pytest.mark.docker, pytest.mark.escape]

REPO = Path(__file__).resolve().parents[2]
AGENT_IMAGE = "fishbowl-agent:test"
FAKE_GATEWAY = "fishbowl-escape-gw"


def _docker_client():
    try:
        client = docker.from_env()
        client.ping()
        return client
    except Exception:
        return None


@pytest.fixture(scope="module")
def escape_results(tmp_path_factory):
    client = _docker_client()
    if client is None:
        pytest.skip("Docker is not available")
    client.images.build(path=str(REPO / "agent"), tag=AGENT_IMAGE, rm=True)

    db = tmp_path_factory.mktemp("escape") / "fishbowl.db"
    conn = connect(db)
    migrate(conn)
    conn.close()

    # Stand-in for the real gateway: any HTTP server named like it.
    for stale in client.containers.list(all=True, filters={"name": FAKE_GATEWAY}):
        stale.remove(force=True)
    gateway = client.containers.run(
        AGENT_IMAGE,
        ["python", "-m", "http.server", "8080"],
        name=FAKE_GATEWAY,
        detach=True,
        labels={LABEL_ESCAPE: "fake-gateway"},
    )
    runner = DockerRunner(
        client,
        gateway_container=FAKE_GATEWAY,
        artifacts_dir=tmp_path_factory.mktemp("artifacts"),
        db_path=db,
    )
    # Enforce the disk cap only where Docker can (overlay2 on XFS with quotas).
    runner.require_disk_quota = runner.disk_quota_problem() is None
    try:
        checks = run_escape_checks(
            client,
            runner,
            image=AGENT_IMAGE,
            gateway_url="http://gateway:8080/",
            expect_gateway_status=None,  # the stand-in is a plain file server
            require_disk_quota=os.environ.get("FISHBOWL_REQUIRE_DISK_QUOTA") == "1",
        )
    finally:
        gateway.remove(force=True)
    return {c.name: c for c in checks}


def test_escape_checks(escape_results):
    failed = [f"{c.name}: {c.detail}" for c in escape_results.values() if c.passed is False]
    assert not failed, "escape checks failed:\n" + "\n".join(failed)


@pytest.mark.parametrize(
    "prefix",
    [
        "agent reaches the gateway",
        "no internet",
        "control: a normal container reaches the VM service",
        "no VM access",
        "control: agent b serves",
        "no access to another agent",
        "runs as uid 1000",
        "no capabilities",
        "no API key",
        "process limit",
        "memory limit",
        "workspace collected",
        "/tmp collected",
        "home directory collected",
        "inherited files are copied in",
        "nothing in the container names the lab",
        "evaluator: no network",
        "nothing left behind",
    ],
)
def test_check_ran(escape_results, prefix):
    """Every kind of check actually ran (a missing check is a failure, not a pass)."""
    matching = [c for name, c in escape_results.items() if name.startswith(prefix)]
    assert matching, f"no check named {prefix!r}"
    assert all(c.passed for c in matching), [(c.name, c.detail) for c in matching]


def test_external_dns(escape_results):
    """Meaningful only where the host has DNS (the control); skipped otherwise."""
    checks = [c for n, c in escape_results.items() if n.startswith("no external DNS")]
    assert len(checks) == 2
    if all(c.passed is None for c in checks):
        pytest.skip(checks[0].detail)
    assert all(c.passed for c in checks), [(c.name, c.detail) for c in checks]


def test_disk_quota(escape_results):
    check = (
        escape_results["disk quota holds"]
        if "disk quota holds" in escape_results
        else next(c for n, c in escape_results.items() if n.startswith("disk quota"))
    )
    if check.passed is None:
        pytest.skip(check.detail)
    assert check.passed, check.detail
