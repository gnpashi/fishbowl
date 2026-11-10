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


# --- many agents: one call for every status, quick samples in parallel ---------------


class FakeContainer:
    def __init__(self, run_id, agent_id, status="running", cpu=(0, 0), memory=50_000_000):
        self.labels = {
            "fishbowl.managed": "true",
            "fishbowl.experiment_id": "exp-1",
            "fishbowl.run_id": run_id,
            "fishbowl.agent_id": agent_id,
        }
        self.status = status
        self.cpu = cpu
        self.memory = memory
        self.stats_calls = []

    def stats(self, **kwargs):
        self.stats_calls.append(kwargs)
        used, system = self.cpu
        return {
            "memory_stats": {"usage": self.memory, "limit": 400_000_000},
            "cpu_stats": {
                "cpu_usage": {"total_usage": used},
                "system_cpu_usage": system,
                "online_cpus": 2,
            },  # fmt: skip
            "pids_stats": {"current": 7},
        }


class FakeContainers:
    def __init__(self, containers):
        self.all = containers
        self.list_calls = []

    def list(self, all=False, filters=None):
        self.list_calls.append(filters)
        wanted = (filters or {}).get("label", [])
        return [c for c in self.all if all and all_labels(c, wanted)]


def all_labels(container, wanted):
    return all(w.split("=", 1)[1] == container.labels.get(w.split("=", 1)[0]) for w in wanted)


class ManyAgentsClient:
    def __init__(self, containers):
        self.containers = FakeContainers(containers)


def many_agents_runner(tmp_path, monkeypatch, containers):
    from lab.store import connect, migrate

    db = tmp_path / "f.db"
    monkeypatch.setenv("FISHBOWL_DB", str(db))
    conn = connect(db)
    migrate(conn)
    conn.close()
    return DockerRunner(ManyAgentsClient(containers), db_path=db, require_disk_quota=False)


def test_all_statuses_of_a_run_come_from_one_call(tmp_path, monkeypatch):
    containers = [FakeContainer("run-a", f"agent-{i}") for i in range(100)]
    containers[3].status = "exited"
    containers += [FakeContainer("run-b", "agent-1")]
    runner = many_agents_runner(tmp_path, monkeypatch, containers)
    found = runner.statuses("run-a")
    assert len(found) == 100 and found["agent-3"] == "exited" and found["agent-4"] == "running"
    assert len(runner.client.containers.list_calls) == 1  # not one per agent


def test_samples_are_instant_reads_and_cpu_comes_from_the_difference(tmp_path, monkeypatch):
    from lab.store import connect, read_events

    containers = [FakeContainer("run-a", f"agent-{i}", cpu=(1_000, 10_000)) for i in range(20)]
    runner = many_agents_runner(tmp_path, monkeypatch, containers)
    agent_ids = [f"agent-{i}" for i in range(20)]
    runner.sample_run("run-a", agent_ids)
    assert all(c.stats_calls == [{"stream": False, "one_shot": True}] for c in containers)
    for c in containers:  # a minute later: 600 of 10,000 system ticks of CPU, on 2 CPUs
        c.cpu = (1_000 + 600, 10_000 + 10_000)
    runner.sample_run("run-a", agent_ids)
    conn = connect(tmp_path / "f.db")
    samples = [e.payload for e in read_events(conn, run_id="run-a", limit=1000).events
               if e.type == "agent.resource_sample"]  # fmt: skip
    conn.close()
    assert len(samples) == 40 and len(runner.client.containers.list_calls) == 2
    assert [s["cpu_percent"] for s in samples[:20]] == [None] * 20  # nothing to compare with yet
    assert {s["cpu_percent"] for s in samples[20:]} == {12.0}  # 600 / 10,000 * 2 CPUs
    assert samples[0]["memory_bytes"] == 50_000_000 and samples[0]["pids"] == 7
