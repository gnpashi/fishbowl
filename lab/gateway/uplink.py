"""The control server's side of the relay (lab/runner/relay.py; PLAN.md, stage 11).

For each worker that is up, keep POOL connections open to its relay's uplink port (TLS,
pinned to that worker's CA, with the control server's certificate). When the relay hands
one over (b"\\1"), connect it to this gateway and pipe both ways, and open a new idle one.
Agents on the worker so reach the gateway as if it were next to them; the gateway's own
checks (the agent's token, budget, messages) apply unchanged.

Runs in the gateway's process, on its own thread and event loop. The workers to connect
to come from the `workers` table (written by the fleet service); their certificates from
the data volume.
"""

import asyncio
import contextlib
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lab.fleet.certs import client_context

POOL = int(os.environ.get("FISHBOWL_UPLINK_POOL", "8"))
REFRESH_S = 5
CHUNK = 65536

logger = logging.getLogger("fishbowl.uplink")


@dataclass(frozen=True)
class Target:
    worker_id: str
    host: str
    port: int
    cert_dir: Path


async def _pipe(reader, writer) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.IncompleteReadError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class Uplink:
    def __init__(
        self,
        targets: Callable[[], list[Target]],
        gateway: tuple[str, int] = ("127.0.0.1", 8080),
        pool: int = POOL,
    ) -> None:
        self.targets = targets
        self.gateway = gateway
        self.pool = pool
        self.tasks: dict[str, list[asyncio.Task]] = {}
        self.handed: dict[str, int] = {}
        # The connections being served. asyncio keeps only a weak reference to a task, so
        # one nobody else holds can be garbage-collected mid-request, closing both of its
        # connections: in the round-2 runs, about 60% of model replies were lost so (the
        # gateway answered and charged, the agent saw "Remote end closed connection").
        self.serving: set[asyncio.Task] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None

    async def _slot(self, target: Target) -> None:
        """One idle connection to the worker, again and again."""
        ctx = client_context(target.cert_dir)
        backoff = 1.0
        while True:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(target.host, target.port, ssl=ctx), 10
                )
            except (OSError, TimeoutError) as exc:
                logger.debug("uplink to %s: %s", target.worker_id, exc)
                await asyncio.sleep(backoff)
                # Short: a worker's relay starts minutes after it boots, and must be
                # reached soon after (the lab waits for it before its checks).
                backoff = min(backoff * 2, 5)
                continue
            backoff = 1.0
            try:
                while (signal := await reader.readexactly(1)) == b"\0":
                    pass  # a ping while idle
            except (asyncio.IncompleteReadError, OSError):
                writer.close()
                continue
            if signal != b"\1":
                writer.close()
                continue
            self.handed[target.worker_id] = self.handed.get(target.worker_id, 0) + 1
            task = asyncio.get_running_loop().create_task(self._serve(reader, writer))
            self.serving.add(task)
            task.add_done_callback(self.serving.discard)

    async def _serve(self, reader, writer) -> None:
        try:
            g_reader, g_writer = await asyncio.open_connection(*self.gateway)
        except OSError:
            writer.close()
            return
        await asyncio.gather(_pipe(reader, g_writer), _pipe(g_reader, writer))

    def _sync(self) -> None:
        try:
            wanted = {t.worker_id: t for t in self.targets()}
        except Exception:
            logger.exception("reading the workers failed")
            return
        for worker_id in list(self.tasks):
            if worker_id not in wanted:
                for task in self.tasks.pop(worker_id):
                    task.cancel()
        for worker_id, target in wanted.items():
            if worker_id not in self.tasks:
                logger.info("uplink: connecting to %s (%s)", worker_id, target.host)
                self.tasks[worker_id] = [
                    asyncio.get_running_loop().create_task(self._slot(target))
                    for _ in range(self.pool)
                ]

    async def run(self) -> None:
        self._stop = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            self._sync()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), REFRESH_S)
        for tasks in self.tasks.values():
            for task in tasks:
                task.cancel()

    def start_thread(self) -> threading.Thread:
        thread = threading.Thread(
            target=lambda: asyncio.run(self.run()), name="uplink", daemon=True
        )
        thread.start()
        return thread

    def stop(self) -> None:
        if self.loop and self._stop:
            self.loop.call_soon_threadsafe(self._stop.set)


def targets_from_db(data_dir: Path | None = None) -> Callable[[], list[Target]]:
    """Workers whose relay should be connected: from the workers table."""
    from lab.store import connect

    base = data_dir or Path(os.environ.get("FISHBOWL_WORKERS_DIR", "/data/workers"))

    def read() -> list[Target]:
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT id, address FROM workers WHERE address IS NOT NULL"
                " AND state IN ('preparing', 'ready', 'busy', 'idle')"
            ).fetchall()
        finally:
            conn.close()
        return [Target(r["id"], r["address"], 7443, base / r["id"]) for r in rows
                if (base / r["id"] / "cert.pem").exists()]  # fmt: skip

    return read
