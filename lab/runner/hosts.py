"""Where a run's agents run: this machine's Docker, or a cloud worker's (PLAN.md, stage 11).

`HostRouter` has the runner's interface and sends each call to the run's host: the local
DockerRunner, or the DockerRunner of the worker the run was placed on (`runs.worker_id`).
A worker's Docker API is reached through a local TLS proxy pinned to its CA
(lab/fleet/tlsproxy.py); on the worker, agents reach `gateway` through the relay
(lab/runner/relay.py), which the control server's gateway dials (lab/gateway/uplink.py).

Preparing a worker: the images it needs are copied from this machine's Docker (the worker
cannot reach the repository or this machine), its uplink network and its relay are made,
and the escape checks run there with real agent containers before any run is placed on it.
"""

import contextlib
import inspect
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, NotFound

from lab.fleet.certs import client_context
from lab.fleet.tlsproxy import TLSProxy
from lab.runner.docker_runner import DockerRunner, RunnerError

DOCKER_PORT = 2376
UPLINK_PORT = 7443
RELAY_NAME = "fishbowl-relay"
UPLINK_NETWORK = "fishbowl-uplink"
RELAY_LABEL = "fishbowl.relay"

logger = logging.getLogger("fishbowl.hosts")


def relay_source() -> str:
    from lab.runner import relay

    return inspect.getsource(relay)


@dataclass
class WorkerHost:
    worker_id: str
    address: str
    client: docker.DockerClient
    runner: DockerRunner
    proxy: TLSProxy | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def connect_worker(worker_id: str, address: str, cert_dir: Path, *, artifacts_dir, db_path,
                   port: int = DOCKER_PORT, timeout: int = 120) -> WorkerHost:  # fmt: skip
    proxy = TLSProxy(address, port, client_context(cert_dir)).start()
    client = docker.DockerClient(base_url=proxy.url, timeout=timeout)
    runner = DockerRunner(client, gateway_container=RELAY_NAME, artifacts_dir=artifacts_dir,
                          db_path=db_path, require_disk_quota=True)  # fmt: skip
    return WorkerHost(worker_id, address, client, runner, proxy)


class HostRouter:
    def __init__(self, local: DockerRunner, *, local_agents: bool = True,
                 workers_dir: str | os.PathLike[str] | None = None,
                 db_path=None, artifacts_dir=None, connect=connect_worker) -> None:  # fmt: skip
        self.local = local
        self.local_agents = local_agents
        self.workers_dir = Path(
            workers_dir or os.environ.get("FISHBOWL_WORKERS_DIR", "/data/workers")
        )
        self.db_path = db_path
        self.artifacts_dir = artifacts_dir or local.artifacts_dir
        self._connect = connect
        self.hosts: dict[str, WorkerHost] = {}
        self.placement: dict[str, str | None] = {}
        self._lock = threading.RLock()

    # --- workers ------------------------------------------------------------------

    def attach(self, worker_id: str, address: str) -> WorkerHost:
        with self._lock:
            host = self.hosts.get(worker_id)
            if host and host.address == address:
                return host
            if host:
                self.detach(worker_id)
            host = self._connect(
                worker_id, address, self.workers_dir / worker_id,
                artifacts_dir=self.artifacts_dir, db_path=self.db_path,
            )  # fmt: skip
            self.hosts[worker_id] = host
            return host

    def detach(self, worker_id: str) -> None:
        with self._lock:
            host = self.hosts.pop(worker_id, None)
            for run_id in [r for r, w in self.placement.items() if w == worker_id]:
                self.placement.pop(run_id)
        if host:
            with contextlib.suppress(Exception):
                host.client.close()
            if host.proxy:
                host.proxy.stop()

    def place(self, run_id: str, worker_id: str | None) -> None:
        with self._lock:
            self.placement[run_id] = worker_id

    def worker_of(self, run_id: str) -> str | None:
        with self._lock:
            if run_id not in self.placement:
                self.placement[run_id] = self._worker_from_db(run_id)
            return self.placement[run_id]

    def _worker_from_db(self, run_id: str) -> str | None:
        from lab.store import connect

        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT worker_id FROM runs WHERE id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        return row["worker_id"] if row else None

    def _runner(self, run_id: str):
        worker_id = self.worker_of(run_id)
        if worker_id is None:
            return self.local
        host = self.hosts.get(worker_id)
        if host is None:
            raise RunnerError(f"worker {worker_id} of run {run_id} is not connected")
        return host.runner

    def push(self, worker_id: str, images: list[str]) -> None:
        """The images a run needs, on its (already prepared) worker: a no-op if there."""
        push_images(self.local.client, self.hosts[worker_id].client, images)

    def prepare(self, worker_id: str, images: list[str], certs: dict[str, bytes]) -> None:
        """Images, the uplink network and the relay on a connected worker."""
        host = self.hosts[worker_id]
        push_images(self.local.client, host.client, images)
        start_relay(host.client, images[0], certs)
        wait_for_uplink(host.client)

    def check(self, worker_id: str, image: str, log=lambda _m: None):
        from lab.runner.escape import run_escape_checks

        host = self.hosts[worker_id]
        return run_escape_checks(
            host.client, host.runner, image=image, require_disk_quota=True, log=log,
            extra_host_ports=(DOCKER_PORT, UPLINK_PORT), extra_targets=(("169.254.169.254", 80),),
            relay_uplink_port=UPLINK_PORT,
        )  # fmt: skip

    # --- the runner's interface, routed -----------------------------------------------

    def start(self, spec):
        if self.worker_of(spec.run_id) is None and not self.local_agents:
            raise RunnerError("agents do not run on this server (FISHBOWL_LOCAL_AGENTS=0): "
                              "the run needs a cloud worker")  # fmt: skip
        return self._runner(spec.run_id).start(spec)

    def stop(self, run_id, agent_id, **kw):
        return self._runner(run_id).stop(run_id, agent_id, **kw)

    def kill(self, run_id, agent_id, **kw):
        return self._runner(run_id).kill(run_id, agent_id, **kw)

    def pause(self, run_id, agent_id):
        return self._runner(run_id).pause(run_id, agent_id)

    def unpause(self, run_id, agent_id):
        return self._runner(run_id).unpause(run_id, agent_id)

    def sample(self, run_id, agent_id):
        return self._runner(run_id).sample(run_id, agent_id)

    def sample_run(self, run_id, agent_ids):
        return self._runner(run_id).sample_run(run_id, agent_ids)

    def read_file(self, run_id, agent_id, path, limit=400_000):
        return self._runner(run_id).read_file(run_id, agent_id, path, limit)

    def statuses(self, run_id):
        return self._runner(run_id).statuses(run_id)

    def status(self, run_id, agent_id):
        return self._runner(run_id).status(run_id, agent_id)

    def exit_info(self, run_id, agent_id):
        return self._runner(run_id).exit_info(run_id, agent_id)

    def restart(self, run_id, agent_id):
        return self._runner(run_id).restart(run_id, agent_id)

    def evaluate(self, run_id, agent_id, **kw):
        if self.worker_of(run_id) is None and not self.local_agents:
            raise RunnerError("evaluations do not run on this server (FISHBOWL_LOCAL_AGENTS=0)")
        return self._runner(run_id).evaluate(run_id, agent_id, **kw)

    def cleanup_orphans(self, keep=frozenset()):
        return self.local.cleanup_orphans(keep)

    def disk_quota_problem(self):
        return self.local.disk_quota_problem()

    @property
    def client(self):
        return self.local.client

    @property
    def require_disk_quota(self):
        return self.local.require_disk_quota


def image_fingerprint(image) -> tuple:
    """What an image is, the same in both of Docker's image stores: its layers (digests of
    their uncompressed contents) and how it runs. Image ids are not: the control server's
    Docker may use the containerd store (the id is the manifest's digest), a worker uses
    the classic one (the config's digest), so the same image has two ids."""
    config = image.attrs.get("Config") or {}
    keys = ("Cmd", "Entrypoint", "Env", "User", "WorkingDir")
    return (tuple(image.attrs["RootFS"]["Layers"]),
            tuple(json.dumps(config.get(k), sort_keys=True) for k in keys))  # fmt: skip


def push_images(
    source: docker.DockerClient, target: docker.DockerClient, images: list[str]
) -> None:
    """Copy each image to the worker unless it already has the same one (same layers and
    run settings: see image_fingerprint)."""
    for name in dict.fromkeys(images):
        local = source.images.get(name)
        want = image_fingerprint(local)
        try:
            if image_fingerprint(target.images.get(name)) == want:
                continue
        except NotFound:
            pass
        logger.info("copying image %s (%s) to the worker", name, local.short_id)
        target.images.load(local.save(named=True))
        if image_fingerprint(target.images.get(name)) != want:
            raise RunnerError(f"image {name} on the worker is not the one sent")


def wait_for_uplink(client: docker.DockerClient, timeout: float = 90) -> None:
    """The gateway dials the relay (lab/gateway/uplink.py): wait until it has, so that the
    checks (and agents) find the gateway behind the relay."""
    import time

    relay = client.containers.get(RELAY_NAME)
    end = time.time() + timeout
    while time.time() < end:
        if "relay: uplink connected" in relay.logs().decode(errors="replace"):
            return
        time.sleep(1)
    raise RunnerError(
        f"the gateway did not connect to the relay in {timeout:.0f} s: is FISHBOWL_UPLINK=1"
        " on the gateway, and can the control server reach the worker's port 7443?"
    )


def start_relay(client: docker.DockerClient, image: str, certs: dict[str, bytes],
                uplink_port: int = UPLINK_PORT) -> None:  # fmt: skip
    """The relay: on the uplink network (the only one with a way out, and only for the
    published uplink port), as uid 1000, read-only, no capabilities, small."""
    with contextlib.suppress(NotFound):
        client.containers.get(RELAY_NAME).remove(force=True)
    try:
        client.networks.get(UPLINK_NETWORK)
    except NotFound:
        client.networks.create(UPLINK_NETWORK, driver="bridge", labels={RELAY_LABEL: "true"})
    client.containers.run(
        image,
        ["python3", "-c", relay_source()],
        name=RELAY_NAME,
        detach=True,
        user="1000:1000",
        read_only=True,
        tmpfs={"/tmp": "size=1m,mode=1777"},
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
        mem_limit="128m",
        pids_limit=64,
        network=UPLINK_NETWORK,
        ports={f"{uplink_port}/tcp": uplink_port},
        environment={
            "RELAY_CA": certs["ca.pem"].decode(),
            "RELAY_CERT": certs["server-cert.pem"].decode(),
            "RELAY_KEY": certs["server-key.pem"].decode(),
            "RELAY_UPLINK_PORT": str(uplink_port),
        },
        labels={RELAY_LABEL: "true"},
        restart_policy={"Name": "unless-stopped"},
        log_config={"type": "json-file", "config": {"max-size": "1m", "max-file": "1"}},
    )
    relay = client.containers.get(RELAY_NAME)
    for _ in range(50):
        relay.reload()
        logs = relay.logs().decode(errors="replace")
        if "relay: agents on" in logs:
            return
        if relay.status in ("exited", "dead"):
            break
        import time

        time.sleep(0.2)
    raise RunnerError(f"the relay did not start: {relay.logs().decode(errors='replace')[-400:]}")


__all__ = ["HostRouter", "WorkerHost", "connect_worker", "push_images", "start_relay",
           "APIError"]  # fmt: skip
