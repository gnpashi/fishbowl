"""A local port that forwards to a worker's Docker API over TLS we control fully.

docker-py's TLS goes through `requests`, which adds the public CA bundle to what it
trusts and checks host names (a worker's address is not known when its certificate is
made). Instead the admin talks plain HTTP to 127.0.0.1:<port> inside its own container,
and this proxy carries each connection to the worker with an SSL context that trusts
only that worker's CA and presents the control server's certificate.
"""

import asyncio
import contextlib
import ssl
import threading

CHUNK = 65536


async def _pipe(reader, writer) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.IncompleteReadError, ssl.SSLError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class TLSProxy:
    def __init__(self, host: str, port: int, ctx: ssl.SSLContext) -> None:
        self.host, self.port, self.ctx = host, port, ctx
        self.local_port: int | None = None
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.base_events.Server | None = None

    async def _handle(self, reader, writer) -> None:
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, ssl=self.ctx), 15
            )
        except (OSError, TimeoutError, ssl.SSLError):
            writer.close()
            return
        await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.local_port = self._server.sockets[0].getsockname()[1]
        self._ready.set()
        async with self._server:
            with contextlib.suppress(asyncio.CancelledError):
                await self._server.serve_forever()

    def start(self) -> "TLSProxy":
        threading.Thread(target=lambda: asyncio.run(self._main()), name=f"tls-{self.host}",
                         daemon=True).start()  # fmt: skip
        if not self._ready.wait(10):
            raise RuntimeError("the TLS proxy did not start")
        return self

    @property
    def url(self) -> str:
        return f"tcp://127.0.0.1:{self.local_port}"

    def stop(self) -> None:
        if self._loop and self._server:
            self._loop.call_soon_threadsafe(self._server.close)
