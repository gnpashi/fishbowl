"""The relay: what agents on a cloud worker reach as `gateway` (PLAN.md, stage 11).

It runs on the worker in a container of its own, attached to every agent's internal
network with the alias `gateway`, and forwards each connection an agent opens to the
control server's gateway. The worker never connects to the control server: the control
server keeps a few connections open to the relay's uplink port (TLS, its certificate
signed by this worker's CA), and the relay hands each new agent connection to one of
them. So the control server needs no open port, and nothing on the worker can reach
anything else on the control side.

Standard library only: it runs from the agent's image with `python3 -c`, read-only, as
uid 1000 with no capabilities. Its certificates come in its environment (visible only to
the worker's Docker API, which only the control server can reach) and are written to its
tmpfs: no host path is mounted.

Uplink protocol, per connection, from the relay to the control server: b"\\0" every
PING_S while idle (the control server ignores it), then b"\\1" when an agent connection
is handed over; after that, bytes flow both ways unchanged until either side closes.
"""

import asyncio
import contextlib
import fcntl
import os
import socket
import ssl
import struct
import sys

PING_S = 20
WAIT_FOR_UPLINK_S = 15
CHUNK = 65536


def default_route_address() -> str:
    """This container's address on the network with the default route (the uplink
    network): agent networks are internal and have none, so the uplink port is never
    bound on them."""
    with open("/proc/net/route") as fh:
        for line in fh.readlines()[1:]:
            fields = line.split()
            if fields[1] == "00000000":
                iface = fields[0]
                break
        else:
            raise SystemExit("relay: no default route (is the uplink network attached first?)")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", iface.encode()[:15]))
    finally:
        s.close()
    return socket.inet_ntoa(packed[20:24])


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.IncompleteReadError, ssl.SSLError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class Relay:
    def __init__(self) -> None:
        self.idle: asyncio.Queue[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = (
            asyncio.Queue()
        )
        self.handed = 0
        self.uplinked = False

    async def on_uplink(self, reader, writer) -> None:
        """A connection from the control server: idle until an agent needs it."""
        if not self.uplinked:  # the lab waits for this line before it checks the worker
            self.uplinked = True
            print("relay: uplink connected", flush=True)
        await self.idle.put((reader, writer))

    async def pinger(self) -> None:
        while True:
            await asyncio.sleep(PING_S)
            alive = []
            while not self.idle.empty():
                reader, writer = self.idle.get_nowait()
                try:
                    writer.write(b"\0")
                    await writer.drain()
                    alive.append((reader, writer))
                except (ConnectionError, OSError, ssl.SSLError):
                    writer.close()
            for item in alive:
                await self.idle.put(item)

    async def take_uplink(self):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + WAIT_FOR_UPLINK_S
        while (left := deadline - loop.time()) > 0:
            try:
                reader, writer = await asyncio.wait_for(self.idle.get(), left)
            except TimeoutError:
                return None
            if reader.at_eof() or writer.is_closing():
                continue
            try:
                writer.write(b"\1")
                await writer.drain()
                return reader, writer
            except (ConnectionError, OSError, ssl.SSLError):
                writer.close()
        return None

    async def on_agent(self, reader, writer) -> None:
        uplink = await self.take_uplink()
        if uplink is None:  # the control server is not connected: the agent sees a reset
            writer.close()
            return
        self.handed += 1
        up_reader, up_writer = uplink
        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))


async def main() -> None:
    agent_port = int(os.environ.get("RELAY_AGENT_PORT", "8080"))
    uplink_port = int(os.environ.get("RELAY_UPLINK_PORT", "7443"))
    certs = os.environ.get("RELAY_CERTS", "/tmp/relay")
    if os.environ.get("RELAY_CA"):  # given in the environment: write them where we can
        os.makedirs(certs, mode=0o700, exist_ok=True)
        for name, var in (("ca.pem", "RELAY_CA"), ("server-cert.pem", "RELAY_CERT"),
                          ("server-key.pem", "RELAY_KEY")):  # fmt: skip
            fd = os.open(f"{certs}/{name}", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(os.environ[var])
    uplink_host = os.environ.get("RELAY_UPLINK_HOST") or default_route_address()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(f"{certs}/server-cert.pem", f"{certs}/server-key.pem")
    ctx.load_verify_locations(cafile=f"{certs}/ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED  # only the control server's certificate
    relay = Relay()
    agents = await asyncio.start_server(relay.on_agent, "0.0.0.0", agent_port)
    uplinks = await asyncio.start_server(relay.on_uplink, uplink_host, uplink_port, ssl=ctx)
    print(f"relay: agents on :{agent_port}, uplink on {uplink_host}:{uplink_port}", flush=True)
    async with agents, uplinks:
        await asyncio.gather(agents.serve_forever(), uplinks.serve_forever(), relay.pinger())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
