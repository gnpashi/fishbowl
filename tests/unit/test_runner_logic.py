"""Runner logic that needs no Docker daemon (the containers themselves are covered by
tests/escape)."""

import pytest

from lab.runner.docker_runner import AgentSpec, DockerRunner, RunnerError, resource_name


class FakeClient:
    def __init__(self, driver, status):
        self._info = {"Driver": driver, "DriverStatus": status}

    def info(self):
        return self._info


def runner(driver, status):
    return DockerRunner(FakeClient(driver, status), require_disk_quota=True)


def test_quota_ok_on_overlay2_xfs():
    assert runner("overlay2", [["Backing Filesystem", "xfs"]]).disk_quota_problem() is None


@pytest.mark.parametrize(
    ("driver", "status", "expected"),
    [
        ("overlayfs", [["driver-type", "io.containerd.snapshotter.v1"]], "overlay2 is required"),
        ("overlay2", [["Backing Filesystem", "extfs"]], "XFS"),
        ("vfs", [], "overlay2 is required"),
    ],
)
def test_quota_problem_detected(driver, status, expected):
    assert expected in runner(driver, status).disk_quota_problem()


def test_start_refuses_without_enforceable_quota():
    r = runner("overlayfs", [["driver-type", "io.containerd.snapshotter.v1"]])
    spec = AgentSpec(experiment_id="e", run_id="r", agent_id="a", image="x", token="t")
    with pytest.raises(RunnerError, match="overlay2"):
        r.start(spec)


@pytest.mark.parametrize("bad", ["", "A", "a b", "a/b", "../x", "-a", "a" * 41, "a;rm", "ä"])
def test_ids_are_validated(bad):
    with pytest.raises(RunnerError):
        AgentSpec(experiment_id="e", run_id="r", agent_id=bad, image="x", token="t")


def test_resource_name():
    assert resource_name("run-1", "agent_a") == "fb-run-1-agent_a"
