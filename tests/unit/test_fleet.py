"""The fleet service with a fake provider: lifecycle, limits under ceilings, reaper, cost."""

import json

import pytest

from lab.fleet.providers import FakeProvider
from lab.fleet.service import Fleet, FleetBusy, FleetError
from lab.store import connect, read_events

TOKEN = "dop_v1_" + "a" * 40


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def setup(db_file, tmp_path):
    provider = FakeProvider()
    clock = Clock()
    fleet = Fleet(state_dir=tmp_path / "fleet", docker_certs_dir=tmp_path / "docker-certs",
                  uplink_certs_dir=tmp_path / "uplink-certs", control_ip="198.51.100.7",
                  db_path=db_file, provider_factory=lambda token: provider, clock=clock,
                  ceilings={"max_workers": 2, "max_price_hourly": 0.3, "max_hours": 4,
                            "max_usd_per_experiment": 3, "max_usd_per_month": 10})  # fmt: skip
    fleet.set_token(TOKEN)
    fleet.set_limits({"default_size": "s-2vcpu-4gb", "max_workers": 1})
    return fleet, provider, clock


def _events(db_file, type_=None):
    conn = connect(db_file)
    try:
        evs = read_events(conn, limit=1000).events
    finally:
        conn.close()
    return [e for e in evs if not type_ or e.type == type_]


def test_a_worker_boots_is_prepared_used_and_deleted(setup, db_file, tmp_path):
    fleet, provider, clock = setup
    w = fleet.request(run_id="run-1", experiment_id="exp-1")
    assert w["state"] == "booting" and w["size"] == "s-2vcpu-4gb"
    assert provider.firewall == {"control_ip": "198.51.100.7", "ports": [2376, 7443]}
    user_data = provider.created[0]["user_data"]
    assert "198.51.100.7" in user_data and "@CONTROL_IP@" not in user_data
    # The certificates: the admin's and the gateway's in different places; the relay's kept.
    assert (tmp_path / "docker-certs" / w["id"] / "key.pem").exists()
    assert (tmp_path / "uplink-certs" / w["id"] / "key.pem").exists()
    assert set(fleet.relay_files(w["id"])) == {"ca.pem", "server-cert.pem", "server-key.pem"}

    fleet.tick()
    w = fleet.get(w["id"])
    assert w["state"] == "preparing" and w["address"].startswith("203.0.113.")
    fleet.mark_ready(w["id"], {"passed": 40})
    assert fleet.get(w["id"])["state"] == "busy"

    clock.t += 1800
    fleet.release(w["id"])
    assert fleet.get(w["id"])["state"] == "idle"
    clock.t += 11 * 60  # past the idle timeout
    fleet.tick()
    assert fleet.get(w["id"])["state"] == "deleting"
    fleet.tick()
    row = fleet.get(w["id"])
    assert row["state"] == "destroyed" and not provider.machines
    assert not (tmp_path / "docker-certs" / w["id"]).exists()
    destroyed = _events(db_file, "worker.destroyed")[-1]
    hours = (1800 + 660) / 3600
    assert destroyed.payload["cost_usd"] == round(hours * 0.03571, 4)
    assert destroyed.run_id == "run-1" and destroyed.experiment_id == "exp-1"


def test_an_idle_worker_is_reused_by_the_next_run(setup):
    fleet, provider, clock = setup
    w = fleet.request(run_id="run-1", experiment_id="exp-1")
    fleet.tick()
    fleet.mark_ready(w["id"])
    fleet.release(w["id"])
    again = fleet.request(run_id="run-2", experiment_id="exp-1")
    assert again["id"] == w["id"] and again["state"] == "busy" and again["run_id"] == "run-2"
    assert len(provider.created) == 1


def test_the_most_workers_at_once(setup):
    fleet, provider, _ = setup
    fleet.request(run_id="run-1", experiment_id="exp-1")
    with pytest.raises(FleetBusy):
        fleet.request(run_id="run-2", experiment_id="exp-1")
    assert len(provider.created) == 1


def test_limits_cannot_pass_their_ceilings(setup, db_file):
    fleet, _, _ = setup
    with pytest.raises(FleetError, match="ceiling"):
        fleet.set_limits({"max_workers": 3})
    with pytest.raises(FleetError, match="ceiling"):
        fleet.set_limits({"max_usd_per_month": 100})
    limits = fleet.set_limits({"max_workers": 2, "max_hours": 2})
    assert limits.max_workers == 2 and limits.max_hours == 2
    assert _events(db_file, "fleet.limits_changed")[-1].payload["limits"]["max_workers"] == 2
    # A ceiling lowered at install wins over a limit stored before.
    fleet.ceilings["max_workers"] = 1
    assert fleet.limits().max_workers == 1


def test_sizes_over_the_price_limit_are_refused(setup):
    fleet, provider, _ = setup
    fleet.set_limits({"max_price_hourly": 0.2})
    sizes = {s["slug"]: s for s in fleet.sizes()}
    assert sizes["s-2vcpu-4gb"]["allowed"] and not sizes["m-4vcpu-32gb"]["allowed"]  # $0.25
    fleet.set_limits({"max_price_hourly": 0.1})
    with pytest.raises(FleetError, match="not allowed"):
        fleet.request(run_id="run-1", experiment_id="exp-1", size="s-8vcpu-16gb")
    assert not provider.created


def test_cost_limits_count_the_worst_case(setup):
    fleet, provider, _ = setup
    fleet.set_limits({"max_usd_per_experiment": 0.1, "max_hours": 4})
    with pytest.raises(FleetError, match="experiment's machine cost"):  # 4 h x $0.0357 = $0.14
        fleet.request(run_id="run-1", experiment_id="exp-1")
    fleet.set_limits({"max_usd_per_experiment": 3, "max_usd_per_month": 0.1})
    with pytest.raises(FleetError, match="month's machine cost"):
        fleet.request(run_id="run-1", experiment_id="exp-1")
    assert not provider.created


def test_the_deadline_deletes_whatever_happens(setup):
    fleet, provider, clock = setup
    w = fleet.request(run_id="run-1", experiment_id="exp-1")
    fleet.tick()
    fleet.mark_ready(w["id"])  # busy, never released
    clock.t += 4 * 3600 + 1
    fleet.tick()
    fleet.tick()
    assert fleet.get(w["id"])["state"] == "destroyed" and not provider.machines


def test_a_failed_worker_is_deleted(setup):
    fleet, provider, _ = setup
    w = fleet.request(run_id="run-1", experiment_id="exp-1")
    fleet.tick()
    fleet.mark_failed(w["id"], "escape check failed: no access to 169.254.169.254:80")
    fleet.tick()
    fleet.tick()
    row = fleet.get(w["id"])
    assert row["state"] == "destroyed" and "escape check" in row["detail"]


def test_strays_at_the_provider_are_deleted(setup, db_file):
    fleet, provider, _ = setup
    provider.create(name="wkr-forgotten", size="s-2vcpu-4gb", region="fra1", user_data="")
    fleet.tick()
    assert not provider.machines
    assert _events(db_file, "worker.stray_deleted")[-1].payload["worker_id"] == "wkr-forgotten"


def test_a_provider_refusal_fails_the_worker_and_says_why(setup):
    fleet, provider, _ = setup
    provider.fail_create = True
    with pytest.raises(FleetError, match="no capacity"):
        fleet.request(run_id="run-1", experiment_id="exp-1")
    assert fleet.list_workers()[0]["state"] == "failed"
    fleet.tick()  # and it is cleaned up
    assert fleet.list_workers()[0]["state"] == "destroyed"
    assert fleet.list_workers()[0]["cost_usd"] == 0  # never created at the provider: nothing billed


def test_the_token_is_never_returned_or_recorded(setup, db_file, tmp_path):
    fleet, _, _ = setup
    status = fleet.status()
    assert status["token"]["set"] and TOKEN not in json.dumps(status)
    assert all(TOKEN not in json.dumps(e.payload) and TOKEN[-4:] not in json.dumps(e.payload)
               for e in _events(db_file))  # fmt: skip
    assert oct((tmp_path / "fleet" / "digitalocean.token").stat().st_mode & 0o777) == "0o600"
    assert fleet.remove_token() and not fleet.status()["token"]["set"]
    with pytest.raises(FleetError, match="no cloud token"):
        fleet.request(run_id="run-1", experiment_id="exp-1")


def test_the_admin_client_and_the_api_agree(setup):
    from fastapi.testclient import TestClient

    from lab.fleet import app as fleet_app
    from lab.fleet.client import FleetClient

    fleet, provider, _ = setup
    fleet_app.app.state.fleet = fleet
    client = FleetClient("http://fleet")
    client.http = TestClient(fleet_app.app)  # no lifespan: no loop, the fleet given above
    w = client.request(run_id="run-1", experiment_id="exp-1")
    assert w["state"] == "booting"
    with pytest.raises(FleetBusy):
        client.request(run_id="run-2", experiment_id="exp-1")
    with pytest.raises(FleetError, match="ceiling"):
        client.set_limits({"max_workers": 9})
    fleet.tick()
    assert client.get(w["id"])["state"] == "preparing"
    assert set(client.relay_files(w["id"])) == {"ca.pem", "server-cert.pem", "server-key.pem"}
    client.mark_ready(w["id"], {"passed": 1})
    client.release(w["id"])
    assert client.list_workers()[0]["state"] == "idle"
    assert TOKEN not in json.dumps(client.status())


def test_a_run_longer_than_a_workers_lifetime_is_refused_not_cut_short(setup):
    fleet, provider, _ = setup
    with pytest.raises(FleetError, match="over the limit of 4 h"):
        fleet.request(run_id="run-1", experiment_id="exp-1", hours=24.75)
    assert not provider.created


def test_an_unexpected_fault_fails_the_worker_and_says_what_it_was(setup, monkeypatch):
    """The first real run: the boot script was not in the image (FileNotFoundError), the
    admin only saw 'Internal Server Error' and the worker row stayed 'requested'."""
    from lab.fleet import service

    fleet, provider, _ = setup

    def missing(**kw):
        raise FileNotFoundError("/app/infra/worker-init.sh")

    monkeypatch.setattr(service, "render", missing)
    with pytest.raises(FleetError, match="FileNotFoundError: /app/infra/worker-init.sh"):
        fleet.request(run_id="run-1", experiment_id="exp-1")
    row = fleet.list_workers()[0]
    assert row["state"] == "failed" and "FileNotFoundError" in row["detail"]
    assert not provider.created


def test_a_worker_stuck_as_requested_is_failed_then_cleaned_up(setup, db_file):
    fleet, _, clock = setup
    conn = connect(db_file)
    conn.execute(
        "INSERT INTO workers (id, provider, size, region, state, created_at, deadline)"
        " VALUES ('wkr-stuck', 'fake', 's-2vcpu-4gb', 'fra1', 'requested', ?, ?)",
        ("2027-01-15T08:00:00+00:00", int(clock()) + 99999),
    )
    conn.commit()
    conn.close()
    clock.t = 1_800_000_000.0 + 700
    import datetime as dt

    conn = connect(db_file)
    conn.execute("UPDATE workers SET created_at = ? WHERE id = 'wkr-stuck'",
                 (dt.datetime.fromtimestamp(1_800_000_000, dt.UTC).isoformat(),))  # fmt: skip
    conn.commit()
    conn.close()
    fleet.tick()
    assert fleet.get("wkr-stuck")["state"] == "failed"
    fleet.tick()
    assert fleet.get("wkr-stuck")["state"] == "destroyed"


def test_the_lab_image_holds_the_workers_boot_script():
    from pathlib import Path

    dockerfile = (Path(__file__).resolve().parents[2] / "Dockerfile").read_text()
    assert "COPY infra/worker-init.sh ./infra/worker-init.sh" in dockerfile


def test_at_the_limit_a_bigger_idle_worker_is_taken_instead_of_waiting(setup):
    fleet, provider, _ = setup  # at most one worker
    big = fleet.request(run_id="run-1", experiment_id="exp-1", size="s-8vcpu-16gb")
    fleet.tick()
    fleet.mark_ready(big["id"])
    fleet.release(big["id"])  # idle
    small = fleet.request(run_id="run-2", experiment_id="exp-2")  # the default size, smaller
    assert small["id"] == big["id"] and small["state"] == "busy" and small["run_id"] == "run-2"
    assert len(provider.created) == 1


def test_at_the_limit_a_smaller_idle_worker_makes_room_for_the_right_size(setup):
    fleet, provider, _ = setup  # at most one worker
    small = fleet.request(run_id="run-1", experiment_id="exp-1")  # s-2vcpu-4gb
    fleet.tick()
    fleet.mark_ready(small["id"])
    fleet.release(small["id"])  # idle
    big = fleet.request(run_id="run-2", experiment_id="exp-2", size="s-8vcpu-16gb")
    assert big["id"] != small["id"] and big["size"] == "s-8vcpu-16gb"  # never the small one
    assert fleet.get(small["id"])["state"] in ("deleting", "destroyed")
    assert "too small" in fleet.get(small["id"])["detail"]
