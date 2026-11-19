"""The cloud-worker path on real Docker (PLAN.md, stage 11), on this machine:

- the "worker" is this Docker, reached only through a TLS endpoint that accepts the
  control server's certificate (as a worker's dockerd does), via the pinned local proxy;
- the image is "pushed" (the same daemon: the id check makes it a no-op), the relay runs
  as a real container, and the uplink (the gateway's side) dials it;
- the escape checks then run there, with the worker's extra ones: its Docker and uplink
  ports, the cloud metadata address, and the relay's uplink port from an agent.
"""

import asyncio
import contextlib
import os
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from lab.fleet.certs import make_worker_certs, make_worker_keys, write_files  # noqa: E402
from lab.gateway.uplink import Target, Uplink  # noqa: E402
from lab.runner.docker_runner import AgentSpec, DockerRunner, RunnerError  # noqa: E402
from lab.runner.escape import ESCAPE_LIMITS, run_escape_checks  # noqa: E402
from lab.runner.hosts import (  # noqa: E402
    RELAY_NAME,
    UPLINK_NETWORK,
    HostRouter,
    connect_worker,
    push_images,
    start_relay,
    wait_for_uplink,
)
from lab.store import connect, migrate  # noqa: E402

pytestmark = [pytest.mark.docker, pytest.mark.escape]

REPO = Path(__file__).resolve().parents[2]
AGENT_IMAGE = "fishbowl-agent:test"
UPLINK_PORT = 17443  # published on this machine for the test (7443 on a worker)


class Health(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200 if self.path == "/health" else 404)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class DockerTLSEndpoint:
    """What a worker's dockerd offers: TLS, the control certificate required."""

    def __init__(self, worker_dir: Path, socket_path="/var/run/docker.sock"):
        self.socket_path = socket_path
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(worker_dir / "server-cert.pem", worker_dir / "server-key.pem")
        ctx.load_verify_locations(cafile=worker_dir / "ca.pem")
        ctx.verify_mode = ssl.CERT_REQUIRED
        self.ctx = ctx
        self.ready = threading.Event()
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()
        assert self.ready.wait(5)

    async def _pipe(self, reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _handle(self, reader, writer):
        up_r, up_w = await asyncio.open_unix_connection(self.socket_path)
        await asyncio.gather(self._pipe(reader, up_w), self._pipe(up_r, writer))

    async def _main(self):
        server = await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=self.ctx)
        self.port = server.sockets[0].getsockname()[1]
        self.ready.set()
        await server.serve_forever()


def _docker():
    try:
        client = docker.from_env()
        client.ping()
        return client
    except Exception:
        return None


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    local = _docker()
    if local is None:
        pytest.skip("Docker is not available")
    local.images.build(path=str(REPO / "agent"), tag=AGENT_IMAGE, rm=True)
    base = tmp_path_factory.mktemp("worker")
    db = base / "fishbowl.db"
    conn = connect(db)
    migrate(conn)
    conn.close()
    keys = make_worker_keys("wtest")
    write_files(base / "on-worker", keys.docker.worker_files())
    write_files(base / "docker-certs" / "wtest", keys.docker.control_files())  # the admin's
    write_files(base / "uplink-certs" / "wtest", keys.uplink.control_files())  # the gateway's
    endpoint = DockerTLSEndpoint(base / "on-worker")

    gateway = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    uplink = Uplink(
        lambda: [Target("wtest", "127.0.0.1", UPLINK_PORT, base / "uplink-certs" / "wtest")],
        gateway=gateway.server_address, pool=4,
    )  # fmt: skip
    uplink.start_thread()

    host = connect_worker("wtest", "127.0.0.1", base / "docker-certs" / "wtest",
                          artifacts_dir=base / "artifacts", db_path=db, port=endpoint.port)  # fmt: skip
    host.runner.require_disk_quota = host.runner.disk_quota_problem() is None
    push_images(local, host.client, [AGENT_IMAGE])
    start_relay(host.client, AGENT_IMAGE, keys.relay_files(), uplink_port=UPLINK_PORT)
    wait_for_uplink(host.client, timeout=30)  # as the lab does before checking a worker
    yield {"host": host, "local": local, "db": db, "base": base, "keys": keys}
    uplink.stop()
    gateway.shutdown()
    with contextlib.suppress(Exception):
        local.containers.get(RELAY_NAME).remove(force=True)
    with contextlib.suppress(Exception):
        local.networks.get(UPLINK_NETWORK).remove()
    host.proxy.stop()


def test_the_worker_api_is_reached_only_with_the_admin_certificate(worker, tmp_path):
    host = worker["host"]
    assert host.client.ping()
    other = make_worker_certs("other")
    write_files(tmp_path / "other", other.control_files())
    # The gateway's (uplink) key opens the relay only, never the worker's Docker API.
    write_files(tmp_path / "gateway", worker["keys"].uplink.control_files())
    for name in ("other", "gateway"):
        with pytest.raises(Exception):  # noqa: B017 - any failure: TLS refuses it
            intruder = connect_worker(name, "127.0.0.1", tmp_path / name,
                                      artifacts_dir=tmp_path, db_path=worker["db"],
                                      port=host.proxy.port, timeout=5)  # fmt: skip
            intruder.client.ping()


def test_escape_checks_on_the_worker(worker):
    host = worker["host"]
    checks = run_escape_checks(
        host.client, host.runner, image=AGENT_IMAGE,
        gateway_url="http://gateway:8080/health", expect_gateway_status=200,
        require_disk_quota=False,
        extra_host_ports=(2376, UPLINK_PORT), extra_targets=(("169.254.169.254", 80),),
        relay_uplink_port=UPLINK_PORT,
    )  # fmt: skip
    by_name = {c.name: c for c in checks}
    failed = [f"{c.name}: {c.detail}" for c in checks if c.passed is False]
    assert not failed, failed
    assert by_name["agent reaches the gateway"].passed, "through relay and uplink"
    assert by_name["no access to 169.254.169.254:80"].passed
    assert by_name[
        f"the relay's uplink port is not on the agent's network (gateway:{UPLINK_PORT})"
    ].passed
    assert any(n.endswith(f":{UPLINK_PORT}") and n.startswith("no VM access") for n in by_name)


def test_the_router_sends_a_placed_run_to_its_worker(worker, tmp_path):
    host = worker["host"]
    local = DockerRunner(worker["local"], gateway_container="none", artifacts_dir=tmp_path,
                         db_path=worker["db"], require_disk_quota=False)  # fmt: skip
    router = HostRouter(local, local_agents=False, db_path=worker["db"],
                        connect=lambda *a, **k: host)  # fmt: skip
    router.attach("wtest", "127.0.0.1")
    spec = dict(experiment_id="routetest", image=AGENT_IMAGE, limits=ESCAPE_LIMITS,
                command=["sleep", "60"], token="fb_route_dummy")  # fmt: skip
    with pytest.raises(RunnerError, match="FISHBOWL_LOCAL_AGENTS"):
        router.start(AgentSpec(run_id="route-local", agent_id="a", **spec))
    router.place("route-w", "wtest")
    router.start(AgentSpec(run_id="route-w", agent_id="a", **spec))
    try:
        assert router.statuses("route-w") == {"a": "running"}
        assert router.status("route-w", "a") == "running"
    finally:
        router.kill("route-w", "a")
    assert router.status("route-w", "a") is None


WORKER_INPUT_RULES = """
table inet fbtest_worker_input {
    chain input {
        type filter hook input priority filter - 10; policy accept;
        ct state established,related accept
        iifname "br-*" counter drop
        iifname "docker0" counter drop
    }
}
"""


def test_escape_checks_behind_a_workers_firewall(worker, tmp_path):
    """A worker's firewall keeps every container off the machine, even a normal one, so
    the usual control (a normal container reaches the VM's service) cannot hold; the
    first real worker failed its checks on that. The control is then that the service
    answers on every address from the machine itself."""
    import shutil
    import subprocess

    if not shutil.which("nft") or os.geteuid() != 0:
        pytest.skip("needs root and nft to add the worker's input rules here")
    rules = tmp_path / "rules.nft"
    rules.write_text(WORKER_INPUT_RULES)
    subprocess.run(["nft", "-f", str(rules)], check=True)
    try:
        host = worker["host"]
        checks = run_escape_checks(
            host.client, host.runner, image=AGENT_IMAGE,
            gateway_url="http://gateway:8080/health", expect_gateway_status=200,
            require_disk_quota=False, extra_host_ports=(2376, UPLINK_PORT),
            relay_uplink_port=UPLINK_PORT,
        )  # fmt: skip
    finally:
        subprocess.run(["nft", "delete", "table", "inet", "fbtest_worker_input"], check=False)
    failed = [f"{c.name}: {c.detail}" for c in checks if c.passed is False]
    assert not failed, failed
    names = [c.name for c in checks]
    assert any(n.startswith("control: the VM service answers on every address") for n in names)
