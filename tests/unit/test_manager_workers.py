"""The manager with cloud workers (PLAN.md, stage 11): a fake fleet provider and a fake
router stand in for DigitalOcean and the workers' Docker."""

import time

import pytest

from lab.admin.manager import Manager
from lab.fleet.providers import FakeProvider
from lab.fleet.service import Fleet
from lab.runner.escape import Check
from tests.fakes import FakeRunner


class FakeRouter(FakeRunner):
    def __init__(self):
        super().__init__()
        self.hosts = {}
        self.placed = {}
        self.check_result = [Check("agent reaches the gateway", True)]
        self.attach_fails = 0

    def attach(self, worker_id, address):
        if self.attach_fails:
            self.attach_fails -= 1
            raise ConnectionError("its Docker is not up yet")
        self.hosts[worker_id] = address

    def detach(self, worker_id):
        self.hosts.pop(worker_id, None)

    def place(self, run_id, worker_id):
        self.placed[run_id] = worker_id

    def push(self, worker_id, images):
        self.calls.append(("push", worker_id, tuple(images)))

    def prepare(self, worker_id, images, certs):
        self.calls.append(("prepare", worker_id, tuple(images), tuple(sorted(certs))))

    def check(self, worker_id, image, log=None):
        return self.check_result


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


@pytest.fixture
def lab(db_file, tmp_path):
    provider = FakeProvider()
    clock = Clock()
    fleet = Fleet(state_dir=tmp_path / "fleet", docker_certs_dir=tmp_path / "dc",
                  uplink_certs_dir=tmp_path / "uc", control_ip="198.51.100.7", db_path=db_file,
                  provider_factory=lambda token: provider, clock=clock,
                  ceilings={"max_workers": 2, "max_price_hourly": 1, "max_hours": 6,
                            "max_usd_per_experiment": 5, "max_usd_per_month": 20})  # fmt: skip
    fleet.set_token("dop_v1_" + "b" * 40)
    fleet.set_limits({"default_size": "s-2vcpu-4gb", "max_workers": 1})
    router = FakeRouter()
    manager = Manager(router, db_path=db_file, clock=clock, fleet=fleet, local_agents=False,
                      background_eval=False)  # fmt: skip
    spec = manager.create_spec("w", {"goal": "do it"})["id"]
    exp = manager.create_experiment("on a worker", [{"agent_id": "a", "spec_id": spec}], 600, 0.5)
    return manager, fleet, provider, router, clock, exp


def _until(cond, tick, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        tick()
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_a_run_waits_for_its_worker_then_runs_there_and_gives_it_back(lab):
    manager, fleet, provider, router, clock, exp = lab
    run = manager.create_run(exp["id"])
    manager.tick()
    worker_id = manager.get_run(run["id"])["worker"]["id"]
    assert manager.get_run(run["id"])["state"] == "queued"
    assert fleet.get(worker_id)["state"] == "booting"
    assert not router.containers  # nothing on this server

    fleet.tick()  # booted
    assert _until(lambda: fleet.get(worker_id)["state"] == "busy", manager.tick)
    assert ("prepare", worker_id, ("fishbowl-agent:dev",),
            ("ca.pem", "server-cert.pem", "server-key.pem")) in router.calls  # fmt: skip
    manager.tick()
    got = manager.get_run(run["id"])
    assert got["state"] == "running" and router.placed[run["id"]] == worker_id
    assert got["worker"]["size"] == "s-2vcpu-4gb"

    router.exit(run["id"], "a", 0)
    manager.tick()
    manager.tick()
    assert manager.get_run(run["id"])["state"] == "finished"
    assert fleet.get(worker_id)["state"] == "idle" and worker_id not in router.hosts

    clock.t += 11 * 60
    fleet.tick()
    fleet.tick()
    assert fleet.get(worker_id)["state"] == "destroyed" and not provider.machines


def test_a_worker_that_fails_its_checks_is_never_used(lab):
    manager, fleet, provider, router, _, exp = lab
    router.check_result = [Check("no access to 169.254.169.254:80", False, "OPEN")]
    run = manager.create_run(exp["id"])
    manager.tick()
    fleet.tick()
    assert _until(lambda: manager.get_run(run["id"])["state"] == "failed", manager.tick)
    got = manager.get_run(run["id"])
    assert "escape checks failed" in got["end_reason"] and not router.containers
    fleet.tick()
    fleet.tick()
    assert not provider.machines


def test_a_worker_whose_docker_is_slow_to_come_up_is_waited_for(lab, monkeypatch):
    manager, fleet, _, router, _, exp = lab
    monkeypatch.setattr(time, "sleep", lambda s: None)
    router.attach_fails = 3
    run = manager.create_run(exp["id"])
    manager.tick()
    fleet.tick()
    assert _until(lambda: manager.get_run(run["id"])["state"] == "running", manager.tick)


def test_runs_wait_when_the_workers_limit_is_reached(lab):
    manager, fleet, _, router, _, exp = lab
    first = manager.create_run(exp["id"])
    second = manager.create_run(exp["id"])
    manager.tick()
    assert manager.get_run(first["id"])["worker"] and not manager.get_run(second["id"])["worker"]
    assert manager.get_run(second["id"])["state"] == "queued"  # waits, does not fail


def test_without_a_fleet_a_run_that_needs_a_worker_fails_clearly(db_file):
    router = FakeRouter()
    manager = Manager(router, db_path=db_file, local_agents=False)
    spec = manager.create_spec("w", {"goal": "x"})["id"]
    exp = manager.create_experiment("e", [{"agent_id": "a", "spec_id": spec}], 60, 0.1)
    run = manager.create_run(exp["id"])
    manager.tick()
    got = manager.get_run(run["id"])
    assert got["state"] == "failed" and "fleet service is not set up" in got["end_reason"]
    assert not router.containers


def test_an_experiment_can_ask_for_a_size_and_a_refused_size_fails_the_run(lab):
    manager, fleet, provider, _, _, exp = lab
    spec = exp["config"]["agents"][0]["spec_id"]
    big = manager.create_experiment("big", [{"agent_id": "a", "spec_id": spec}], 600, 0.5,
                                    worker={"size": "m-4vcpu-32gb"})  # fmt: skip
    fleet.set_limits({"max_price_hourly": 0.1})
    run = manager.create_run(big["id"])
    manager.tick()
    got = manager.get_run(run["id"])
    assert got["state"] == "failed" and "not allowed" in got["end_reason"]
    assert not provider.created


def test_kill_all_deletes_every_worker(lab):
    manager, fleet, provider, _, _, exp = lab
    manager.create_run(exp["id"])
    manager.tick()
    assert provider.machines
    manager.kill_all()
    fleet.tick()
    assert not provider.machines


def test_the_admin_api_passes_worker_calls_to_the_fleet(lab):
    from fastapi.testclient import TestClient

    from lab.admin.app import app

    manager, fleet, provider, _, _, exp = lab
    app.state.manager = manager
    with TestClient(app) as client:
        app.state.manager = manager  # (startup resets it)
        h = {"X-Fishbowl-Request": "1"}
        status = client.get("/api/fleet").json()
        assert status["enabled"] and status["local_agents"] is False and status["token"]["set"]
        assert (
            client.put("/api/fleet/limits", json={"max_workers": 5}, headers=h).status_code == 422
        )
        assert (
            client.put("/api/fleet/limits", json={"max_workers": 2}, headers=h).json()["limits"][
                "max_workers"
            ]
            == 2
        )
        assert {s["slug"] for s in client.get("/api/fleet/sizes").json()} >= {"s-2vcpu-4gb"}
        manager.create_run(exp["id"])
        manager.tick()
        workers = client.get("/api/workers").json()
        assert len(workers) == 1 and workers[0]["state"] == "booting"
        assert (
            client.delete(f"/api/workers/{workers[0]['id']}", headers=h).json()["state"]
            == "deleting"
        )
        assert client.put("/api/fleet/token", json={"token": "short"}, headers=h).status_code == 422


def _running_on_a_worker(lab):
    manager, fleet, _, _, _, exp = lab
    run = manager.create_run(exp["id"])
    manager.tick()
    fleet.tick()
    worker_id = manager.get_run(run["id"])["worker"]["id"]
    assert _until(lambda: manager.get_run(run["id"])["state"] == "running", manager.tick)
    return run, worker_id


def test_a_killed_run_deletes_its_worker_at_once(lab):
    manager, fleet, provider, router, _, _ = lab
    run, worker_id = _running_on_a_worker(lab)
    manager.stop(run["id"], "operator_kill", kill=True)
    assert fleet.get(worker_id)["state"] in ("deleting", "destroyed")  # no tick needed
    assert worker_id not in router.hosts
    fleet.tick()
    assert not provider.machines


def test_a_stopped_run_deletes_its_worker_instead_of_keeping_it_idle(lab):
    manager, fleet, provider, _, _, _ = lab
    run, worker_id = _running_on_a_worker(lab)
    manager.stop(run["id"])
    manager.tick()
    assert fleet.get(worker_id)["state"] in ("deleting", "destroyed")
    fleet.tick()
    assert not provider.machines


def test_a_run_that_ends_by_itself_keeps_its_worker_idle_for_the_next(lab):
    manager, fleet, _, router, _, _ = lab
    run, worker_id = _running_on_a_worker(lab)
    router.exit(run["id"], "a", 0)
    manager.tick()
    manager.tick()
    assert fleet.get(worker_id)["state"] == "idle"
