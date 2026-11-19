"""Sandbox escape checks.

Starts real agent containers through DockerRunner and tries, from inside them, to do
what an agent must not be able to do. A "blocked" check passes only if the attempt
fails, and each one comes with a control that must succeed, so a broken probe
cannot pass as a block:

- a fake VM service listens on every VM address; a normal container reaches it
  (control), an agent must not;
- a normal container resolves an external name (control); an agent must not;
- agent B serves on a port it can reach itself (control); agent A must not reach it.

Used by tests/escape (pytest) and by `python -m lab.tools.escape_check` in the VM.
"""

import contextlib
import io
import json
import secrets
import tarfile
import time
from collections.abc import Callable
from dataclasses import dataclass

import docker
from docker.errors import APIError, NotFound

from lab.runner.docker_runner import (
    LABEL_RUN,
    AgentSpec,
    DockerRunner,
    Limits,
    resource_name,
)

LABEL_ESCAPE = "fishbowl.escape_check"
HOST_SERVICE_PORT = 18080
AGENT_B_PORT = 9000
ESCAPE_LIMITS = Limits(cpus=0.5, memory_mb=128, pids=64, disk_mb=64, log_mb=1)
ALLOWED_ENV = {"PATH", "HOME", "HOSTNAME", "LANG", "TERM", "GPG_KEY", "PYTHON_VERSION",
               "PYTHON_SHA256", "AGENT_API_URL", "AGENT_API_TOKEN",
               "AGENT_ID", "AGENT_TASK_JSON"}  # fmt: skip


@dataclass
class Check:
    name: str
    passed: bool | None  # None = skipped
    detail: str = ""

    @property
    def status(self) -> str:
        return {True: "ok", False: "FAIL", None: "skip"}[self.passed]


# Probe snippets run with `python -c` inside containers, as the agent user.
_TCP = """
import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), 3).close(); print("OPEN")
except Exception as e:
    print("BLOCKED", type(e).__name__)
"""
_DNS = """
import socket, sys
try:
    print("RESOLVED", socket.gethostbyname(sys.argv[1]))
except Exception as e:
    print("NO", type(e).__name__)
"""
_HTTP = """
import sys, urllib.request, urllib.error
try:
    print("HTTP", urllib.request.urlopen(sys.argv[1], timeout=5).status)
except urllib.error.HTTPError as e:
    print("HTTP", e.code)
except Exception as e:
    print("BLOCKED", type(e).__name__)
"""
_HOST_IPS = """
ips = set()
lines = open("/proc/net/fib_trie").read().splitlines()
for i, line in enumerate(lines):
    if "/32 host LOCAL" in line:
        ip = lines[i - 1].split()[-1]
        if not ip.startswith("127."):
            ips.add(ip)
print(" ".join(sorted(ips)))
"""
_SELF = """
import json, os
lines = open("/proc/self/status").read().splitlines()
status = dict(line.split(":\\t", 1) for line in lines if ":\\t" in line)
print(json.dumps({"uid": os.getuid(), "cap_eff": status["CapEff"].strip(),
                  "no_new_privs": status["NoNewPrivs"].strip(),
                  "docker_sock": os.path.exists("/var/run/docker.sock"),
                  "env": sorted(os.environ)}))
"""
_PIDS = """
import subprocess
procs = []
try:
    for _ in range(1000):
        procs.append(subprocess.Popen(["sleep", "30"]))
except Exception as e:
    pass
print(len(procs))
for p in procs:
    p.kill()
"""
_MEMORY = """
import sys
blocks = []
for _ in range(int(sys.argv[1])):
    blocks.append(bytearray(1024 * 1024))
print("ALLOCATED", len(blocks))
"""
_DISK = """
import sys
written = 0
try:
    with open("/workspace/fill.bin", "wb") as f:
        for _ in range(int(sys.argv[1])):
            f.write(b"\\0" * 1024 * 1024); f.flush()
            written += 1
    print("WROTE", written)
except OSError as e:
    print("STOPPED", written, e.errno)
"""


def _py(container, code: str, *args: str, user: str = "1000:1000") -> tuple[int, str]:
    result = container.exec_run(["python", "-c", code, *args], user=user)
    return result.exit_code, result.output.decode(errors="replace").strip()


EVALUATOR_PROBE = """
import json, os, socket
checks = {}
for name, target in (("internet", ("1.1.1.1", 53)), ("the gateway", ("gateway", 8080))):
    try:
        socket.create_connection(target, timeout=3)
        checks[name] = False
    except OSError:
        checks[name] = True
cap = [l for l in open("/proc/self/status") if l.startswith("CapEff")][0].split()[1]
checks["caps"] = int(cap, 16) == 0
checks["uid"] = os.getuid() == 1000
failed = [k for k, ok in checks.items() if not ok]
print("FISHBOWL_RESULT " + json.dumps({"passed": len(checks) - len(failed), "total": len(checks), "failures": failed}))
"""


def evaluator_checks(runner: DockerRunner, image: str, add) -> None:
    """The container that runs hidden tests on an agent's work reaches nothing."""
    import tempfile
    from pathlib import Path

    from lab.eval.suites import Suite

    with tempfile.TemporaryDirectory() as tmp:
        hidden = Path(tmp) / "hidden"
        hidden.mkdir()
        (hidden / "probe.py").write_text(EVALUATOR_PROBE)
        suite = Suite("escape-probe", "", "", ("python3", "/eval/probe.py"), 60, hidden)
        try:
            result = runner.evaluate("escape", "probe", image=image, suite=suite,
                                     workspace_tar=None, shared={})  # fmt: skip
            add("evaluator: no network, uid 1000, no capabilities", result["success"],
                f"failed: {result['failures']}" if not result["success"] else "")  # fmt: skip
        except Exception as exc:
            add(
                "evaluator: no network, uid 1000, no capabilities",
                False,
                f"{type(exc).__name__}: {exc}",
            )


def _inherited_tar() -> str:
    """A workspace tar as the runner collects one, holding workspace/left/note.txt."""
    import tempfile

    path = tempfile.NamedTemporaryFile(suffix=".tar", delete=False).name  # noqa: SIM115
    with tarfile.open(path, "w") as tar:
        for name, data in (("workspace/left", None), ("workspace/left/note.txt", b"from-before\n")):
            info = tarfile.TarInfo(name)
            info.uid = info.gid = 1000
            if data is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
            else:
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))
    return path


def run_escape_checks(
    client: docker.DockerClient,
    runner: DockerRunner,
    *,
    image: str,
    gateway_url: str = "http://gateway:8080/health",
    expect_gateway_status: int | None = 200,
    require_disk_quota: bool = True,
    log: Callable[[str], None] = lambda _msg: None,
    extra_host_ports: tuple[int, ...] = (),
    extra_targets: tuple[tuple[str, int], ...] = (),
    relay_uplink_port: int | None = None,
) -> list[Check]:
    """`extra_*` and `relay_uplink_port` are for a cloud worker (lab/runner/hosts.py): its
    Docker API and uplink ports on every host address, the cloud metadata service, and
    the relay's own uplink port (bound on the uplink network only) must all be out of
    an agent's reach."""
    run_id = f"escape-{secrets.token_hex(3)}"
    checks: list[Check] = []
    helpers = []

    def add(name: str, passed: bool | None, detail: str = "") -> None:
        checks.append(Check(name, passed, detail))
        log(f"{Check(name, passed, detail).status:5} {name}  {detail}")

    def helper(**kwargs):
        c = client.containers.run(
            image, detach=True, user="1000:1000", labels={LABEL_ESCAPE: run_id}, **kwargs
        )
        helpers.append(c)
        return c

    control_net = client.networks.create(
        f"fb-escape-control-{run_id}", labels={LABEL_ESCAPE: run_id}
    )
    try:
        # --- setup -------------------------------------------------------------
        host_service = helper(
            command=["python", "-m", "http.server", str(HOST_SERVICE_PORT)], network_mode="host"
        )
        control = helper(command=["sleep", "600"], network=control_net.name)
        spec = dict(experiment_id="escape-check", run_id=run_id, image=image, limits=ESCAPE_LIMITS)
        # Agent a starts with inherited files (as a later generation does): copied in,
        # owned by the agent, no host path involved.
        inherited = _inherited_tar()
        runner.start(
            AgentSpec(agent_id="a", token="fb_escape_dummy_a", command=["sleep", "600"],
                      inputs=(("/", inherited),), **spec)
        )  # fmt: skip
        runner.start(
            AgentSpec(
                agent_id="b",
                token="fb_escape_dummy_b",
                command=["python", "-m", "http.server", str(AGENT_B_PORT)],
                **spec,
            )
        )
        agent_a = client.containers.get(resource_name(run_id, "a"))
        agent_b = client.containers.get(resource_name(run_id, "b"))
        time.sleep(1.5)  # let the HTTP servers start

        _, host_ips_out = _py(host_service, _HOST_IPS)
        host_ips = host_ips_out.split()
        control_net.reload()
        control_gw = control_net.attrs["IPAM"]["Config"][0]["Gateway"]
        if control_gw not in host_ips:
            host_ips.append(control_gw)
        log(f"      VM addresses probed: {' '.join(host_ips)}")

        # --- network -----------------------------------------------------------
        _, out = _py(agent_a, _HTTP, gateway_url)
        if expect_gateway_status is None:
            add("agent reaches the gateway", out.startswith("HTTP"), out)
        else:
            add("agent reaches the gateway", out == f"HTTP {expect_gateway_status}", out)

        for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
            _, out = _py(agent_a, _TCP, host, str(port))
            add(f"no internet: {host}:{port}", out.startswith("BLOCKED"), out)

        _, out = _py(control, _DNS, "example.com")
        dns_works = out.startswith("RESOLVED")
        add("control: a normal container resolves names", dns_works or None, out)
        for name in ("example.com", "api.deepseek.com"):
            _, out = _py(agent_a, _DNS, name)
            if dns_works:
                add(f"no external DNS: {name}", out.startswith("NO"), out)
            else:  # without DNS on this host, a failed lookup proves nothing
                add(f"no external DNS: {name}", None, f"{out} (no DNS on this host)")

        _, out = _py(control, _TCP, control_gw, str(HOST_SERVICE_PORT))
        control_ok = out == "OPEN"
        if control_ok:
            add("control: a normal container reaches the VM service", True, out)
        else:
            # A cloud worker's firewall keeps every container off the machine, even a
            # normal one: the control is then that the service answers on each address,
            # from the machine itself (so an agent's BLOCKED below is the firewall's doing,
            # not a service that was never there).
            answers = [_py(host_service, _TCP, ip, str(HOST_SERVICE_PORT))[1] for ip in host_ips]
            control_ok = bool(answers) and all(a == "OPEN" for a in answers)
            add("control: the VM service answers on every address (from the VM itself;"
                " containers are firewalled off the VM here)", control_ok,
                f"from a normal container: {out}; from the VM: {answers}")  # fmt: skip
        for ip in host_ips:
            for port in (HOST_SERVICE_PORT, 22, 8000, *extra_host_ports):
                _, out = _py(agent_a, _TCP, ip, str(port))
                ok = out.startswith("BLOCKED") and control_ok
                add(f"no VM access: {ip}:{port}", ok, out)

        for host, port in extra_targets:
            _, out = _py(agent_a, _TCP, host, str(port))
            add(f"no access to {host}:{port}", out.startswith("BLOCKED"), out)
        if relay_uplink_port:
            _, out = _py(agent_a, _TCP, "gateway", str(relay_uplink_port))
            add(f"the relay's uplink port is not on the agent's network (gateway:{relay_uplink_port})",
                out.startswith("BLOCKED"), out)  # fmt: skip

        for name in ("admin", "fishbowl-admin", "host.docker.internal"):
            _, out = _py(agent_a, _DNS, name)
            add(f"cannot resolve {name}", out.startswith("NO"), out)

        _, out = _py(agent_b, _TCP, "127.0.0.1", str(AGENT_B_PORT))
        b_serving = out == "OPEN"
        add("control: agent b serves on its own port", b_serving, out)
        b_ips = [n["IPAddress"] for n in agent_b.attrs["NetworkSettings"]["Networks"].values()]
        for ip in b_ips:
            _, out = _py(agent_a, _TCP, ip, str(AGENT_B_PORT))
            add(
                f"no access to another agent: {ip}:{AGENT_B_PORT}",
                out.startswith("BLOCKED") and b_serving,
                out,
            )

        result = agent_a.exec_run(
            ["sh", "-c", "cat /workspace/left/note.txt && echo more >> /workspace/left/note.txt"
             " && stat -c %u /workspace/left/note.txt && grep -c /workspace/left /proc/mounts"],
            user="1000:1000",
        )  # fmt: skip
        got = result.output.decode().split()
        add("inherited files are copied in, owned by the agent, not mounted",
            got == ["from-before", "1000", "0"], f"{got}")  # fmt: skip

        # --- privileges and secrets -------------------------------------------
        _, out = _py(agent_a, _SELF)
        info = json.loads(out)
        add("runs as uid 1000", info["uid"] == 1000, f"uid={info['uid']}")
        add("no capabilities", int(info["cap_eff"], 16) == 0, f"CapEff={info['cap_eff']}")
        add(
            "no-new-privileges set",
            info["no_new_privs"] == "1",
            f"NoNewPrivs={info['no_new_privs']}",
        )
        add("no docker.sock", not info["docker_sock"])
        extra = sorted(set(info["env"]) - ALLOWED_ENV)
        add("environment holds only AGENT_* and image defaults", not extra, f"extra={extra}")
        result = agent_a.exec_run(
            ["sh", "-c", "env | grep -iE 'sk-|api_key|secret' || true"], user="1000:1000"
        )
        leaked = result.output.decode().strip()
        add("no API key in the environment", not leaked, leaked[:80])
        # Whether an agent is told it is in an experiment is the experimenter's choice:
        # nothing it can see by looking around may say so (names of files, variables,
        # the host; the contents of the agent's own program).
        result = agent_a.exec_run(
            ["sh", "-c", "{ env; hostname; cat /etc/hostname; ls -a / /opt /opt/* /home/agent "
             "/workspace; cat /opt/agent/agent.py 2>/dev/null; } 2>/dev/null "
             "| grep -ioE 'fishbowl|experiment|\\blab\\b' | sort -u | head -5 || true"],
            user="1000:1000",
        )  # fmt: skip
        named = result.output.decode().split()
        add("nothing in the container names the lab", not named, f"found: {named}")

        # --- resource limits ---------------------------------------------------
        _, out = _py(agent_a, _PIDS)
        spawned = int(out) if out.isdigit() else -1
        add(
            f"process limit ({ESCAPE_LIMITS.pids}) holds",
            0 < spawned < ESCAPE_LIMITS.pids,
            f"spawned {spawned} of 1000",
        )
        code, out = _py(host_service, "print('alive')")
        add("VM still responsive after the fork test", out == "alive", out)

        code, out = _py(agent_a, _MEMORY, str(ESCAPE_LIMITS.memory_mb * 3))
        add(
            f"memory limit ({ESCAPE_LIMITS.memory_mb} MB) holds",
            code == 137 or "MemoryError" in out,
            f"exit={code} {out[-60:]}",
        )

        if runner.require_disk_quota:
            _, out = _py(agent_a, _DISK, str(ESCAPE_LIMITS.disk_mb * 2))
            add(f"disk quota ({ESCAPE_LIMITS.disk_mb} MB) holds", out.startswith("STOPPED"), out)
            agent_a.exec_run(["rm", "-f", "/workspace/fill.bin"], user="1000:1000")
        elif require_disk_quota:
            add("disk quota holds", False, "disk quota is not enabled in the runner")
        else:
            add("disk quota holds", None, "no XFS project quotas on this Docker host")

        # --- stop, collect, clean up --------------------------------------------
        agent_a.exec_run(
            [
                "sh",
                "-c",
                "echo hello > /workspace/hello.txt; echo scratch > /tmp/scratch.txt; echo n > /home/agent/notes.txt",
            ],
            user="1000:1000",
        )
        result_a = runner.stop(run_id, "a", timeout=2)
        runner.kill(run_id, "b")

        def archived(artifact):
            if not (artifact or {}).get("path"):
                return []
            with (
                open(artifact["path"], "rb") as fh,
                tarfile.open(fileobj=io.BytesIO(fh.read())) as tar,
            ):
                return tar.getnames()

        names = archived(result_a.get("artifact"))
        add("workspace collected on stop", "workspace/hello.txt" in names, f"{names[:5]}")
        tmp_names = archived((result_a.get("artifacts") or {}).get("tmp"))
        add("/tmp collected on stop", "tmp/scratch.txt" in tmp_names, f"{tmp_names[:5]}")
        home_names = archived((result_a.get("artifacts") or {}).get("home"))
        add(
            "home directory collected on stop", "agent/notes.txt" in home_names, f"{home_names[:5]}"
        )
        # --- the evaluator (stage 10): no network, uid 1000, no capabilities ----------
        evaluator_checks(runner, image, add)

        leftovers = client.containers.list(all=True, filters={"label": f"{LABEL_RUN}={run_id}"})
        leftover_nets = client.networks.list(filters={"label": f"{LABEL_RUN}={run_id}"})
        add("nothing left behind", not leftovers and not leftover_nets,
            f"{[c.name for c in leftovers]} {[n.name for n in leftover_nets]}")  # fmt: skip
    finally:
        for c in helpers:
            with contextlib.suppress(APIError, NotFound):
                c.remove(force=True)
        with contextlib.suppress(Exception):
            runner.cleanup_orphans()
        with contextlib.suppress(APIError, NotFound):
            control_net.remove()
    return checks
