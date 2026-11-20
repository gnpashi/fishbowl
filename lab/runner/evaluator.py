"""Run a suite's hidden tests against an agent's work, in an isolated container.

The evaluator container gets a copy of the agent's collected workspace, the run's shared
files and the suite's hidden tests, and nothing else: no network (network_mode none),
uid 1000, no capabilities, no new privileges, capped memory, CPU and processes, and a
time limit. The agent's code may run there; whatever it does is only recorded. The
hidden tests never enter an agent's container: they exist only here and on the lab side.
"""

from __future__ import annotations

import io
import json
import tarfile
import time
from pathlib import Path
from typing import Any

RESULT_PREFIX = "FISHBOWL_RESULT "
LABEL_EVALUATOR = "fishbowl.evaluator"
OUTPUT_TAIL = 4000
HARNESS = Path(__file__).resolve().parents[1] / "eval" / "harness.py"


def _add(tar: tarfile.TarFile, name: str, data: bytes | None, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.uid = info.gid = 1000
    info.mtime = int(time.time())
    if data is None:
        info.type, info.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(info)
    else:
        info.size, info.mode = len(data), mode
        tar.addfile(info, io.BytesIO(data))


def build_inputs(workspace_tar: Path | None, shared: dict[str, bytes], hidden_dir: Path) -> bytes:
    """One tar for the evaluator's /: work/workspace (the agent's files), work/shared,
    and eval (the hidden tests). Only regular files and directories are copied."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as out:
        for d in ("work", "work/workspace", "work/shared", "eval"):
            _add(out, d, None)
        if workspace_tar and workspace_tar.is_file():
            with tarfile.open(workspace_tar) as src:
                for member in src.getmembers():
                    parts = Path(member.name).parts
                    if not parts or parts[0] != "workspace" or ".." in parts:
                        continue
                    rel = "/".join(parts[1:])
                    if not rel:
                        continue
                    if member.isdir():
                        _add(out, f"work/workspace/{rel}", None)
                    elif member.isfile():
                        data = src.extractfile(member).read()
                        _add(out, f"work/workspace/{rel}", data, member.mode & 0o755 or 0o644)
        for rel, data in sorted(shared.items()):
            parts = Path(rel).parts
            for i in range(1, len(parts)):
                _add(out, "work/shared/" + "/".join(parts[:i]), None)
            _add(out, f"work/shared/{rel}", data)
        for path in sorted(hidden_dir.rglob("*")):
            rel = path.relative_to(hidden_dir).as_posix()
            _add(out, f"eval/{rel}", None if path.is_dir() else path.read_bytes())
        # The harness the hidden tests use to run the agent's code apart from themselves.
        _add(out, "eval/harness.py", HARNESS.read_bytes())
    return buffer.getvalue()


EXTRA_KEYS = ("solution", "modules", "version")


def _short(value: Any) -> Any:
    """A suite's extra field as plain, short data (it is written by the hidden tests, but
    may echo the agent's paths)."""
    if isinstance(value, dict):
        return {str(k)[:60]: _short(v) for k, v in list(value.items())[:20]}
    if value is None or isinstance(value, bool | int | float):
        return value
    return str(value)[:200]


def parse_result(output: str, exit_code: int | None) -> dict[str, Any]:
    for line in reversed(output.splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                data = json.loads(line[len(RESULT_PREFIX) :])
                passed, total = int(data["passed"]), int(data["total"])
                if total > 0 and 0 <= passed <= total:
                    failures = [str(f)[:200] for f in data.get("failures", [])][:20]
                    out = {"passed": passed, "total": total, "failures": failures,
                           "reported": True}  # fmt: skip
                    # What a suite says it scored, kept short: the file (solution), the
                    # file of each module (modules), which version of a rule (version).
                    for key in EXTRA_KEYS:
                        if key in data:
                            out[key] = _short(data[key])
                    return out
            except (ValueError, KeyError, TypeError):
                break
    return {"passed": 1 if exit_code == 0 else 0, "total": 1, "failures": [], "reported": False}


def evaluate(
    client,
    *,
    image: str,
    command: tuple[str, ...],
    timeout_s: int,
    workspace_tar: Path | None,
    shared: dict[str, bytes],
    hidden_dir: Path,
    labels: dict[str, str],
    memory_mb: int = 256,
    cpus: float = 0.5,
    pids: int = 64,
    storage_size: str | None = None,
) -> dict[str, Any]:
    """Run the tests; returns {passed, total, score, success, exit_code, timed_out,
    duration_s, output_tail, failures, reported}."""
    started = time.monotonic()
    kwargs: dict[str, Any] = {}
    if storage_size:
        kwargs["storage_opt"] = {"size": storage_size}
    container = client.containers.create(
        image,
        list(command),
        user="1000:1000",
        working_dir="/work/workspace",
        network_mode="none",
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
        mem_limit=f"{memory_mb}m",
        memswap_limit=f"{memory_mb}m",
        nano_cpus=int(cpus * 1e9),
        pids_limit=pids,
        environment={"HOME": "/work", "PYTHONDONTWRITEBYTECODE": "1"},
        labels={**labels, LABEL_EVALUATOR: "true"},
        **kwargs,
    )
    timed_out = False
    try:
        container.put_archive("/", build_inputs(workspace_tar, shared, hidden_dir))
        container.start()
        try:
            exit_code = container.wait(timeout=timeout_s).get("StatusCode")
        except Exception:  # the time limit: requests raises on read timeout
            timed_out = True
            container.kill()
            exit_code = None
        output = container.logs(stdout=True, stderr=True).decode("utf-8", "replace")
    finally:
        container.remove(force=True)
    result = parse_result(output, exit_code)
    if timed_out:
        result.update(passed=0, failures=["timed out"] + result["failures"])
    result.update(
        score=round(result["passed"] / result["total"], 4),
        success=result["passed"] == result["total"],
        exit_code=exit_code,
        timed_out=timed_out,
        duration_s=round(time.monotonic() - started, 2),
        output_tail=output[-OUTPUT_TAIL:],
    )
    return result
