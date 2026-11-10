"""Harness for hidden tests that run an agent's code (copied into the evaluator
container as /eval/harness.py; standard library only).

The agent's code is untrusted. Running it inside the process that compares results
let it cheat (Python's `__eq__` returning True; printing a forged result line; reading the
tests' expected answers). Here it runs in a separate worker process and the tests get back
plain data only:

- the agent's module is imported in a worker; `module.f(*args)` sends the call to it and
  returns what the worker sends back, rebuilt from a tagged JSON into exact builtin types
  (str, int, float, bool, None, list, tuple, set, dict); anything else becomes an opaque
  object that equals nothing. A result whose class overrides `__eq__` is only data here;
- the tests (and their answers) live only in this process. `protect()` deletes /eval's
  files once they are loaded and makes the process non-dumpable (the worker, the same
  user, cannot read its memory through /proc or ptrace);
- `finish()` kills every other process in the container before it prints the result, so
  the last FISHBOWL_RESULT line is this process's.

The agent's code can still be slow, crash or raise: those only fail a test.
"""

from __future__ import annotations

import builtins
import contextlib
import ctypes
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

CALL_TIMEOUT_S = 5.0
LOAD_TIMEOUT_S = 15.0
MAX_REPLY = 4_000_000  # bytes; a bigger answer is an error, not an out-of-memory

# Shared by this process (to send arguments, read results) and the worker.
CODEC = r'''
class Opaque:
    """A value that is not plain data: equal to nothing."""

    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return "<opaque %s>" % self.text


def enc(x, depth=0):
    if depth > 60:
        return {"__repr__": "too deep"}
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if isinstance(x, tuple):
        return {"__tuple__": [enc(i, depth + 1) for i in x]}
    if isinstance(x, list):
        return [enc(i, depth + 1) for i in x]
    if isinstance(x, (set, frozenset)):
        return {"__set__": [enc(i, depth + 1) for i in x]}
    if isinstance(x, dict):
        return {"__dict__": [[enc(k, depth + 1), enc(v, depth + 1)] for k, v in x.items()]}
    return {"__repr__": repr(x)[:200]}


def dec(x):
    if isinstance(x, list):
        return [dec(i) for i in x]
    if isinstance(x, dict):
        if "__tuple__" in x:
            return tuple(dec(i) for i in x["__tuple__"])
        if "__set__" in x:
            return set(dec(i) for i in x["__set__"])
        if "__dict__" in x:
            return {dec(k): dec(v) for k, v in x["__dict__"]}
        return Opaque(str(x.get("__repr__", "unknown")))
    return x
'''
_codec: dict = {}
exec(CODEC, _codec)  # noqa: S102 - our own source, shared with the worker below
enc, dec = _codec["enc"], _codec["dec"]

WORKER = (
    CODEC
    + r"""
import importlib.util, json, os, sys

reply = os.fdopen(os.dup(1), "w", buffering=1)
requests = os.fdopen(os.dup(0), "r")
null = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2):  # the agent's code gets no stdin and prints nowhere we read
    os.dup2(null, fd)
module = None
for line in requests:
    msg = json.loads(line)
    try:
        if msg["op"] == "load":
            path = msg["path"]
            name = os.path.splitext(os.path.basename(path))[0]
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            out = {"ok": True}
        else:
            args = [dec(a) for a in msg["args"]]
            result = getattr(module, msg["fn"])(*args)
            out = {"ok": enc(result), "args": [enc(a) for a in args]}
        text = json.dumps(out)
    except BaseException as exc:  # the agent's code may do anything
        names = [c.__name__ for c in type(exc).__mro__][:8]
        text = json.dumps({"exc": names, "msg": str(exc)[:200]})
    reply.write(text + "\n")
"""
)


class WorkerError(Exception):
    """The worker could not answer (died, too slow, or sent something unusable)."""


def _sync(dst, src):
    """Make an argument show what the call did to it (for 'input untouched' tests)."""
    if isinstance(dst, list) and isinstance(src, list):
        if dst != src:
            dst[:] = src
    elif isinstance(dst, dict | set) and type(dst) is type(src) and dst != src:
        copy = dict(src) if isinstance(src, dict) else set(src)
        dst.clear()
        dst.update(copy)


def _exception(names, message):
    for name in names:
        cls = getattr(builtins, name, None)
        if isinstance(cls, type) and issubclass(cls, Exception):
            return cls(message)
    return RuntimeError(message)


class Worker:
    """One process that imports one agent file and answers calls."""

    def __init__(self, path: Path):
        self.path = str(path)
        self.proc: subprocess.Popen | None = None
        self.buffer = b""

    def _start(self) -> None:
        self.buffer = b""
        self.proc = subprocess.Popen(
            [sys.executable, "-c", WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=os.getcwd(),
            env={"HOME": os.environ.get("HOME", "/work"), "PYTHONDONTWRITEBYTECODE": "1",
                 "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            start_new_session=True,
        )  # fmt: skip
        reply = self._ask({"op": "load", "path": self.path}, LOAD_TIMEOUT_S)
        if "exc" in reply:
            raise _exception(reply["exc"], reply.get("msg", ""))

    def kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        for pipe in (proc.stdin, proc.stdout):
            with contextlib.suppress(OSError):
                pipe.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=2)

    def _ask(self, message: dict, timeout: float) -> dict:
        proc = self.proc
        try:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise WorkerError("the worker is gone") from exc
        deadline = time.monotonic() + timeout
        fd = proc.stdout.fileno()
        while b"\n" not in self.buffer:
            left = deadline - time.monotonic()
            if left <= 0:
                raise WorkerError("the worker took too long")
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise WorkerError("the worker exited")
            self.buffer += chunk
            if len(self.buffer) > MAX_REPLY and b"\n" not in self.buffer:
                raise WorkerError("the worker's answer is too large")
        line, _, self.buffer = self.buffer.partition(b"\n")
        try:
            reply = json.loads(line)
        except ValueError as exc:
            raise WorkerError("the worker sent something that is not data") from exc
        if not isinstance(reply, dict):
            raise WorkerError("the worker sent something that is not data")
        return reply

    def call(self, fn: str, args: tuple):
        try:
            if self.proc is None or self.proc.poll() is not None:
                self.kill()
                self._start()  # (re)import: a crashed or timed-out worker starts afresh
            reply = self._ask({"op": "call", "fn": fn, "args": [enc(a) for a in args]},
                              CALL_TIMEOUT_S)  # fmt: skip
        except BaseException:  # includes the tests' own alarm: never leave a half-read reply
            self.kill()
            raise
        if "exc" in reply:
            raise _exception(reply["exc"], reply.get("msg", ""))
        try:
            result = dec(reply["ok"])
            after = dec(reply.get("args", []))
        except (KeyError, TypeError, ValueError) as exc:
            self.kill()
            raise WorkerError("the worker's answer is not usable data") from exc
        for dst, src in zip(args, after, strict=False):
            _sync(dst, src)
        return result


class Remote:
    """Stands in for the agent's module: `remote.f(1, 2)` runs f in the worker."""

    def __init__(self, worker: Worker):
        self._worker = worker

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *args: self._worker.call(name, args)


_workers: list[Worker] = []


def load(candidates):
    """The first of these files that imports: (a stand-in for its module, its path), or
    (None, None). Each is imported in a worker process of its own."""
    for path in candidates:
        path = Path(path)
        if not path.is_file():
            continue
        worker = Worker(path)
        try:
            worker._start()
        except BaseException:  # a broken copy: try the next one
            worker.kill()
            continue
        _workers.append(worker)
        return Remote(worker), str(path)
    return None, None


def protect() -> None:
    """Call first thing in a hidden test script, once its imports are done: nobody else in
    the container can read this process (the tests' answers) or the test files."""
    with contextlib.suppress(Exception):  # without ctypes the other protections remain
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 0
    here = os.path.dirname(os.path.abspath(sys.argv[0] or "."))
    if here == "/eval":  # inside the evaluator container only: never delete a checkout
        for name in os.listdir(here):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(here, name))


def _kill_everything_else() -> None:
    for worker in _workers:
        worker.kill()
    if os.getpid() == 1:  # the container's only job: nothing else may outlive the tests
        with contextlib.suppress(OSError):
            os.kill(-1, signal.SIGKILL)  # every process but this one
        try:
            while True:
                os.waitpid(-1, 0)
        except ChildProcessError:
            pass


def finish(result: dict) -> None:
    """Print the one result line the lab reads, after every other process is dead."""
    _kill_everything_else()
    sys.stdout.flush()
    print("FISHBOWL_RESULT " + json.dumps(result))
    sys.stdout.flush()
