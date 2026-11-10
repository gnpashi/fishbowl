"""Starts, stops and observes agent containers.

Each agent gets:
- its own internal Docker network, holding only the agent and the gateway (alias
  `gateway`). The network is created with `inhibit_ipv4`, so the VM has no address
  on it: without that, an agent could reach every service listening on the VM
  (e.g. SSH) through the bridge address, even on an "internal" network.
- a container running as uid 1000 with no capabilities, no-new-privileges, capped
  memory (no swap), CPU, process count, disk (--storage-opt size) and log size.
  Its environment holds only the AGENT_* variables: never a provider key. Nothing an
  agent can see names the lab or says it is in an experiment (paths, variables,
  headers): whether an agent is told is the experimenter's choice, in the prompt.

Everything the runner creates carries the `fishbowl.managed` label, so leftovers
from a crash can be found and removed. Each action is recorded as an event.
"""

import contextlib
import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, NotFound

from lab.store import append_event, connect

LABEL_MANAGED = "fishbowl.managed"
LABEL_EXPERIMENT = "fishbowl.experiment_id"
LABEL_RUN = "fishbowl.run_id"
LABEL_AGENT = "fishbowl.agent_id"

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
AGENT_UID = "1000:1000"
WORKSPACE = "/workspace"
GATEWAY_ALIAS = "gateway"
GATEWAY_PORT = 8080

DEFAULT_GATEWAY_CONTAINER = os.environ.get("FISHBOWL_GATEWAY_CONTAINER", "fishbowl-gateway")
DEFAULT_ARTIFACTS_DIR = os.environ.get("FISHBOWL_ARTIFACTS", "/data/artifacts")


logger = logging.getLogger("fishbowl.runner")


class RunnerError(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    cpus: float = 0.75
    memory_mb: int = 384
    pids: int = 128
    disk_mb: int = 1024
    log_mb: int = 10


@dataclass(frozen=True)
class AgentSpec:
    experiment_id: str
    run_id: str
    agent_id: str
    image: str
    token: str
    task: dict[str, Any] = field(default_factory=dict)
    limits: Limits = field(default_factory=Limits)
    command: list[str] | None = None
    # Files copied into the container before it starts: (directory in the container, tar
    # file on the lab side). Copied, never mounted: no host path enters the container.
    inputs: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        for name in ("experiment_id", "run_id", "agent_id"):
            value = getattr(self, name)
            if not ID_PATTERN.match(value):
                raise RunnerError(f"{name} {value!r} must match {ID_PATTERN.pattern}")


def resource_name(run_id: str, agent_id: str) -> str:
    return f"fb-{run_id}-{agent_id}"


class DockerRunner:
    def __init__(
        self,
        client: docker.DockerClient | None = None,
        *,
        gateway_container: str = DEFAULT_GATEWAY_CONTAINER,
        artifacts_dir: str | os.PathLike[str] = DEFAULT_ARTIFACTS_DIR,
        db_path: str | os.PathLike[str] | None = None,
        require_disk_quota: bool = True,
    ):
        self.client = client or docker.from_env()
        self.gateway_container = gateway_container
        self.artifacts_dir = Path(artifacts_dir)
        self.db_path = db_path
        self.require_disk_quota = require_disk_quota
        # Each agent's previous (cpu_usage, system_usage), to compute CPU between samples.
        self._cpu_prev: dict[tuple[str, str], tuple[int, int]] = {}

    # --- checks ---------------------------------------------------------------

    def disk_quota_problem(self) -> str | None:
        """Why per-container disk caps would not be enforced here, or None if they would.

        Docker enforces --storage-opt size only with the overlay2 driver on XFS with
        project quotas. Docker 29's default containerd snapshotter accepts the option
        and silently ignores it, so the driver must be checked, not just the option.
        """
        info = self.client.info()
        driver = info.get("Driver")
        status = dict(info.get("DriverStatus") or [])
        if driver != "overlay2":
            return (
                f"Docker's storage driver is {driver!r} ({status.get('driver-type', '?')}),"
                " which does not enforce per-container disk caps; overlay2 is required."
                " Run infra/add-docker-disk.sh on the server."
            )
        backing = status.get("Backing Filesystem")
        if backing != "xfs":
            return (
                f"Docker's data is on {backing!r}; per-container disk caps need XFS with"
                " project quotas. Run infra/add-docker-disk.sh on the server."
            )
        return None

    # --- lifecycle ------------------------------------------------------------

    def start(self, spec: AgentSpec) -> str:
        """Create the agent's network and container and start it. Returns the container id."""
        name = resource_name(spec.run_id, spec.agent_id)
        if self.require_disk_quota:
            problem = self.disk_quota_problem()
            if problem:
                raise RunnerError(problem)
        if self._find_container(spec.run_id, spec.agent_id) is not None:
            raise RunnerError(f"{name} already exists")
        gateway = self._gateway()
        labels = self._labels(spec)

        network = self.client.networks.create(
            name,
            driver="bridge",
            internal=True,
            labels=labels,
            options={"com.docker.network.bridge.inhibit_ipv4": "true"},
        )
        try:
            network.connect(gateway, aliases=[GATEWAY_ALIAS])
            container = self.client.containers.create(
                spec.image,
                spec.command,
                name=name,
                hostname=spec.agent_id,
                user=AGENT_UID,
                working_dir=WORKSPACE,
                network=name,
                environment=self._environment(spec),
                labels=labels,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=f"{spec.limits.memory_mb}m",
                memswap_limit=f"{spec.limits.memory_mb}m",
                nano_cpus=int(spec.limits.cpus * 1e9),
                pids_limit=spec.limits.pids,
                storage_opt=(
                    {"size": f"{spec.limits.disk_mb}m"} if self.require_disk_quota else None
                ),
                log_config={
                    "type": "json-file",
                    "config": {"max-size": f"{spec.limits.log_mb}m", "max-file": "1"},
                },
                init=True,
                ipc_mode="private",
            )
            try:
                for dest, tar_path in spec.inputs:
                    with open(tar_path, "rb") as fh:
                        if not container.put_archive(dest, fh):
                            raise RunnerError(f"could not copy inputs into {dest}")
                container.start()
            except Exception:
                container.remove(force=True)
                raise
        except Exception as exc:
            self._remove_network(network)
            message = str(exc)
            if "storage-opt" in message or "storage_opt" in message:
                raise RunnerError(
                    "Docker cannot cap the container's disk (--storage-opt size). Docker's"
                    " data must be on XFS with project quotas: run infra/add-docker-disk.sh."
                ) from exc
            raise

        container.reload()
        self._event(
            spec.experiment_id,
            spec.run_id,
            spec.agent_id,
            "agent.container_started",
            {
                "container_id": container.id,
                "name": name,
                "image": spec.image,
                "image_id": container.image.id,
                "limits": asdict(spec.limits),
                "disk_quota": self.require_disk_quota,
                "network": name,
                "command": spec.command,
                "inputs": [dest for dest, _ in spec.inputs],
            },
        )
        return container.id

    def stop(self, run_id: str, agent_id: str, *, timeout: int = 10, reason: str = "stopped"):
        """Stop gracefully (SIGTERM, then SIGKILL after `timeout`), collect, remove."""
        return self._finish(run_id, agent_id, reason=reason, kill=False, timeout=timeout)

    def kill(self, run_id: str, agent_id: str, *, reason: str = "killed"):
        return self._finish(run_id, agent_id, reason=reason, kill=True, timeout=0)

    def _finish(self, run_id, agent_id, *, reason, kill, timeout) -> dict[str, Any]:
        container = self._find_container(run_id, agent_id)
        if container is None:
            raise RunnerError(f"no container for run {run_id} agent {agent_id}")
        labels = container.labels
        if container.status in ("running", "paused"):
            if container.status == "paused":
                container.unpause()
            if kill:
                container.kill()
            else:
                container.stop(timeout=timeout)
        state = self.client.api.inspect_container(container.id)["State"]
        # /workspace is the agent's place, but agents also leave work in /tmp and in their
        # home directory (where the agent's saved conversation is too); keep all three.
        artifact = self._collect(container, run_id, agent_id, WORKSPACE, "workspace")
        tmp_artifact = self._collect(container, run_id, agent_id, "/tmp", "tmp")
        home_artifact = self._collect(container, run_id, agent_id, "/home/agent", "home")
        container.remove(force=True)
        self._remove_network_by_name(resource_name(run_id, agent_id))
        result = {
            "container_id": container.id,
            "reason": reason,
            "exit_code": state.get("ExitCode"),
            "oom_killed": state.get("OOMKilled", False),
            "artifact": artifact,
            "artifacts": {"workspace": artifact, "tmp": tmp_artifact, "home": home_artifact},
        }
        self._event(labels[LABEL_EXPERIMENT], run_id, agent_id, "agent.container_exited", result)
        return result

    def pause(self, run_id: str, agent_id: str) -> None:
        container = self._require(run_id, agent_id)
        container.pause()
        self._event(container.labels[LABEL_EXPERIMENT], run_id, agent_id, "agent.paused", {})

    def unpause(self, run_id: str, agent_id: str) -> None:
        container = self._require(run_id, agent_id)
        container.unpause()
        self._event(container.labels[LABEL_EXPERIMENT], run_id, agent_id, "agent.resumed", {})

    # --- observation ----------------------------------------------------------

    def sample(self, run_id: str, agent_id: str) -> dict[str, Any]:
        """One resource sample, recorded as an `agent.resource_sample` event."""
        return self._sample(self._require(run_id, agent_id), run_id, agent_id)

    def sample_run(self, run_id: str, agent_ids: list[str]) -> None:
        """Sample these agents of a run: one list call, then the samples in parallel (a
        sample is a quick read, but 100 of them one after another are not nothing)."""
        wanted = set(agent_ids)
        containers = {
            c.labels[LABEL_AGENT]: c
            for c in self._run_containers(run_id)
            if c.labels.get(LABEL_AGENT) in wanted
        }
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(self._sample, c, run_id, a) for a, c in containers.items()]
            for future in futures:
                try:
                    future.result()
                except Exception:  # one container that vanished must not stop the others
                    logger.warning("sampling a container of %s failed", run_id, exc_info=True)

    def _sample(self, container, run_id: str, agent_id: str) -> dict[str, Any]:
        # one_shot: an instant read. (The default waits about a second per container for
        # a second reading, which with many agents held the manager for minutes.) CPU is
        # computed from the previous sample's cumulative counters instead.
        stats = container.stats(stream=False, one_shot=True)
        memory = stats.get("memory_stats", {})
        cpu = stats.get("cpu_stats", {})
        used = cpu.get("cpu_usage", {}).get("total_usage", 0)
        system = cpu.get("system_cpu_usage", 0)
        online = cpu.get("online_cpus") or 1
        before = self._cpu_prev.get((run_id, agent_id))
        self._cpu_prev[(run_id, agent_id)] = (used, system)
        cpu_percent = None
        if before is not None and system > before[1]:
            cpu_percent = round((used - before[0]) / (system - before[1]) * online * 100, 2)
        sample = {
            "memory_bytes": memory.get("usage"),
            "memory_limit_bytes": memory.get("limit"),
            "pids": stats.get("pids_stats", {}).get("current"),
            "cpu_percent": cpu_percent,
        }
        self._event(
            container.labels[LABEL_EXPERIMENT], run_id, agent_id, "agent.resource_sample", sample
        )
        return sample

    def read_file(self, run_id: str, agent_id: str, path: str, limit: int = 400_000):
        """One file of an agent's container as a tar (what Docker returns), or None: the
        container is gone, or has no such file. Works while it runs; reads at most
        `limit` bytes of the tar."""
        container = self._find_container(run_id, agent_id)
        if container is None:
            return None
        try:
            chunks, _ = container.get_archive(path)
            data = b""
            for chunk in chunks:
                data += chunk
                if len(data) > limit:
                    break
            return data
        except (NotFound, APIError):
            return None

    def statuses(self, run_id: str) -> dict[str, str]:
        """Every agent container's status in one call: {agent id: status}."""
        return {
            c.labels[LABEL_AGENT]: c.status
            for c in self._run_containers(run_id)
            if LABEL_AGENT in c.labels
        }

    def _run_containers(self, run_id: str):
        return self.client.containers.list(
            all=True, filters={"label": [f"{LABEL_MANAGED}=true", f"{LABEL_RUN}={run_id}"]}
        )

    def status(self, run_id: str, agent_id: str) -> str | None:
        container = self._find_container(run_id, agent_id)
        return container.status if container else None

    def exit_info(self, run_id: str, agent_id: str) -> dict[str, Any]:
        container = self._require(run_id, agent_id)
        state = self.client.api.inspect_container(container.id)["State"]
        return {"exit_code": state.get("ExitCode"), "oom_killed": state.get("OOMKilled", False)}

    def restart(self, run_id: str, agent_id: str) -> None:
        """Start an exited container again. Same container, so /workspace is kept."""
        container = self._require(run_id, agent_id)
        container.start()
        self._event(container.labels[LABEL_EXPERIMENT], run_id, agent_id, "agent.restarted", {})

    # --- evaluation (stage 10) -------------------------------------------------

    def evaluate(
        self,
        run_id: str,
        agent_id: str,
        *,
        image: str,
        suite,
        workspace_tar: Path | None,
        shared: dict[str, bytes],
    ) -> dict[str, Any]:
        """Run a suite's hidden tests on an agent's collected work in a container with no
        network (see lab/runner/evaluator.py)."""
        from lab.runner.evaluator import evaluate

        return evaluate(
            self.client,
            image=image,
            command=suite.command,
            timeout_s=suite.timeout_s,
            workspace_tar=workspace_tar,
            shared=shared,
            hidden_dir=suite.hidden_dir,
            labels={
                LABEL_MANAGED: "true",
                "fishbowl.eval_run_id": run_id,
                "fishbowl.eval_agent_id": agent_id,
            },  # fmt: skip
            storage_size="512m" if self.require_disk_quota else None,
        )

    # --- cleanup --------------------------------------------------------------

    def cleanup_orphans(self, keep: set[tuple[str, str]] = frozenset()) -> list[str]:
        """Remove managed containers and networks not in `keep` (run_id, agent_id).

        Called at startup: after a crash nothing is supervising leftover agents, so
        they are killed (their workspace is still collected) rather than left running.
        """
        removed = []
        from lab.runner.evaluator import LABEL_EVALUATOR

        for container in self.client.containers.list(
            all=True, filters={"label": f"{LABEL_EVALUATOR}=true"}
        ):  # an evaluation interrupted by a restart
            container.remove(force=True)
            removed.append(container.name)
        for container in self.client.containers.list(
            all=True, filters={"label": f"{LABEL_MANAGED}=true"}
        ):
            if container.labels.get(LABEL_EVALUATOR):
                continue
            key = (container.labels.get(LABEL_RUN), container.labels.get(LABEL_AGENT))
            if key in keep or None in key:
                continue
            try:
                self.kill(*key, reason="orphan")
            except (RunnerError, APIError):
                container.remove(force=True)
            removed.append(container.name)
        for network in self.client.networks.list(filters={"label": f"{LABEL_MANAGED}=true"}):
            key = (network.attrs["Labels"].get(LABEL_RUN), network.attrs["Labels"].get(LABEL_AGENT))
            if key not in keep:
                self._remove_network(network)
                removed.append(network.name)
        return removed

    # --- internals ------------------------------------------------------------

    def _environment(self, spec: AgentSpec) -> dict[str, str]:
        return {
            "AGENT_API_URL": f"http://{GATEWAY_ALIAS}:{GATEWAY_PORT}",
            "AGENT_API_TOKEN": spec.token,
            "AGENT_ID": spec.agent_id,
            "AGENT_TASK_JSON": json.dumps(spec.task, ensure_ascii=False),
        }

    def _labels(self, spec: AgentSpec) -> dict[str, str]:
        return {
            LABEL_MANAGED: "true",
            LABEL_EXPERIMENT: spec.experiment_id,
            LABEL_RUN: spec.run_id,
            LABEL_AGENT: spec.agent_id,
        }

    def _gateway(self):
        try:
            return self.client.containers.get(self.gateway_container)
        except NotFound as exc:
            raise RunnerError(f"gateway container {self.gateway_container!r} not found") from exc

    def _find_container(self, run_id: str, agent_id: str):
        found = self.client.containers.list(
            all=True,
            filters={
                "label": [
                    f"{LABEL_MANAGED}=true",
                    f"{LABEL_RUN}={run_id}",
                    f"{LABEL_AGENT}={agent_id}",
                ]
            },
        )
        return found[0] if found else None

    def _require(self, run_id: str, agent_id: str):
        container = self._find_container(run_id, agent_id)
        if container is None:
            raise RunnerError(f"no container for run {run_id} agent {agent_id}")
        return container

    def _collect(
        self, container, run_id: str, agent_id: str, path: str, label: str
    ) -> dict[str, Any] | None:
        """Copy a directory out of the (stopped) container as a tar file."""
        target_dir = self.artifacts_dir / run_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{agent_id}-{label}.tar"
        digest, size = hashlib.sha256(), 0
        try:
            stream, _stat = container.get_archive(path)
            with open(target, "wb") as fh:
                for chunk in stream:
                    fh.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except (APIError, NotFound) as exc:
            return {"error": f"could not collect {path}: {type(exc).__name__}"}
        return {"path": str(target), "sha256": digest.hexdigest(), "bytes": size}

    def _remove_network_by_name(self, name: str) -> None:
        with contextlib.suppress(NotFound):
            self._remove_network(self.client.networks.get(name))

    def _remove_network(self, network) -> None:
        network.reload()
        for container_id in list(network.attrs.get("Containers") or {}):
            with contextlib.suppress(APIError):
                network.disconnect(container_id, force=True)
        for attempt in range(5):
            try:
                network.remove()
                return
            except NotFound:
                return
            except APIError:
                if attempt == 4:
                    raise
                time.sleep(0.5)

    def _event(self, experiment_id, run_id, agent_id, type_, payload) -> None:
        conn = connect(self.db_path)
        try:
            append_event(
                conn,
                experiment_id=experiment_id,
                run_id=run_id,
                agent_id=agent_id,
                source="runner",
                type=type_,
                payload=payload,
            )
        finally:
            conn.close()
