"""The relay (worker side) and the uplink (control side): agent → relay → uplink → gateway."""

import asyncio
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lab.fleet.certs import make_worker_certs, write_files
from lab.gateway.uplink import Target, Uplink
from lab.runner import relay as relay_mod


class Hello(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = f"gateway saw {self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Hello)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address
    server.shutdown()


def _server_ctx(worker_dir):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(worker_dir / "server-cert.pem", worker_dir / "server-key.pem")
    ctx.load_verify_locations(cafile=worker_dir / "ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class RelayThread:
    """The relay on its own loop, bound to 127.0.0.1 (the test's 'worker')."""

    def __init__(self, worker_dir):
        self.ready = threading.Event()
        self.relay = relay_mod.Relay()
        self.worker_dir = worker_dir
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()
        assert self.ready.wait(5)

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        agents = await asyncio.start_server(self.relay.on_agent, "127.0.0.1", 0)
        uplinks = await asyncio.start_server(
            self.relay.on_uplink, "127.0.0.1", 0, ssl=_server_ctx(self.worker_dir)
        )
        self.agent_port = agents.sockets[0].getsockname()[1]
        self.uplink_port = uplinks.sockets[0].getsockname()[1]
        self.ready.set()
        await asyncio.Event().wait()


def _http_get(port, path="/health", timeout=10):
    import socket

    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall(f"GET {path} HTTP/1.0\r\nHost: gateway\r\n\r\n".encode())
    data = b""
    while chunk := s.recv(4096):
        data += chunk
    s.close()
    return data.decode()


def _wait(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_an_agent_reaches_the_gateway_through_relay_and_uplink(tmp_path, gateway):
    certs = make_worker_certs("w1")
    write_files(tmp_path / "worker", certs.worker_files())
    write_files(tmp_path / "control", certs.control_files())
    relay = RelayThread(tmp_path / "worker")
    target = Target("w1", "127.0.0.1", relay.uplink_port, tmp_path / "control")
    uplink = Uplink(lambda: [target], gateway=gateway, pool=2)
    uplink.start_thread()
    try:
        assert _wait(lambda: relay.relay.idle.qsize() == 2)
        replies = [_http_get(relay.agent_port, f"/call/{i}") for i in range(5)]
        assert all(f"gateway saw /call/{i}" in r for i, r in enumerate(replies))
        assert relay.relay.handed == 5
        assert _wait(lambda: relay.relay.idle.qsize() == 2)  # each one used is replaced
    finally:
        uplink.stop()


def test_the_uplink_port_refuses_anyone_without_the_control_certificate(tmp_path, gateway):
    certs = make_worker_certs("w1")
    other = make_worker_certs("w2")  # another worker's CA: must not be accepted
    write_files(tmp_path / "worker", certs.worker_files())
    write_files(tmp_path / "intruder", other.control_files())
    relay = RelayThread(tmp_path / "worker")
    import socket

    from lab.fleet.certs import client_context

    def refused(ctx) -> bool:
        raw = socket.create_connection(("127.0.0.1", relay.uplink_port), timeout=5)
        try:
            # TLS 1.3 reports a rejected client certificate after the handshake: as an
            # error or as the connection closing on the first read.
            return ctx.wrap_socket(raw).recv(1) == b""
        except (ssl.SSLError, ConnectionError, OSError):
            return True

    assert refused(client_context(tmp_path / "intruder")), "another worker's certificate"
    plain = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    plain.check_hostname = False
    plain.verify_mode = ssl.CERT_NONE
    assert refused(plain), "no certificate at all"
    time.sleep(0.2)
    assert relay.relay.idle.qsize() == 0  # nothing was taken as an uplink


def test_the_control_side_refuses_a_worker_with_another_ca(tmp_path, gateway):
    """The uplink pins this worker's CA: a relay presenting another worker's certificate
    gets no connection to the gateway."""
    certs = make_worker_certs("w1")
    other = make_worker_certs("w2")
    write_files(tmp_path / "impostor", other.worker_files())
    write_files(tmp_path / "control", certs.control_files())
    relay = RelayThread(tmp_path / "impostor")
    uplink = Uplink(lambda: [Target("w1", "127.0.0.1", relay.uplink_port, tmp_path / "control")],
                    gateway=gateway, pool=2)  # fmt: skip
    uplink.start_thread()
    try:
        time.sleep(1.5)
        assert relay.relay.idle.qsize() == 0
    finally:
        uplink.stop()


def test_without_an_uplink_the_agent_connection_is_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_mod, "WAIT_FOR_UPLINK_S", 0.5)
    certs = make_worker_certs("w1")
    write_files(tmp_path / "worker", certs.worker_files())
    relay = RelayThread(tmp_path / "worker")
    assert _http_get(relay.agent_port, timeout=5) == ""


def test_the_ca_key_is_not_kept():
    certs = make_worker_certs("w1")
    files = {**certs.control_files(), **certs.worker_files()}
    assert not any(
        b"BEGIN" in v and b"PRIVATE KEY" in v and k == "ca.pem" for k, v in files.items()
    )
    assert set(files) == {"ca.pem", "cert.pem", "key.pem", "server-cert.pem", "server-key.pem"}


def test_an_image_fingerprint_ignores_the_id_and_sees_the_content():
    from types import SimpleNamespace

    from lab.runner.hosts import image_fingerprint

    def image(id_, layers, cmd):
        return SimpleNamespace(id=id_, attrs={"Id": id_, "RootFS": {"Layers": layers},
                                              "Config": {"Cmd": cmd, "User": "agent"}})  # fmt: skip

    containerd = image("sha256:manifest", ["sha256:l1", "sha256:l2"], ["python3", "a.py"])
    classic = image("sha256:config", ["sha256:l1", "sha256:l2"], ["python3", "a.py"])
    assert image_fingerprint(containerd) == image_fingerprint(classic)
    assert image_fingerprint(image("x", ["sha256:l1"], ["python3", "a.py"])) != image_fingerprint(
        classic
    )
    assert image_fingerprint(image("x", ["sha256:l1", "sha256:l2"], ["sh"])) != image_fingerprint(
        classic
    )


class Slow(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        time.sleep(0.5)  # a model call: the connection stays open while the gateway works
        body = b"x" * 20000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_connections_survive_garbage_collection_while_the_gateway_works(tmp_path):
    """A served connection's task must be held: asyncio keeps only a weak reference to a
    task, and a collected one closes both connections mid-request (round 2: about 60% of
    model replies lost, each one charged)."""
    import gc
    from concurrent.futures import ThreadPoolExecutor

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    certs = make_worker_certs("w1")
    write_files(tmp_path / "worker", certs.worker_files())
    write_files(tmp_path / "control", certs.control_files())
    relay = RelayThread(tmp_path / "worker")
    target = Target("w1", "127.0.0.1", relay.uplink_port, tmp_path / "control")
    uplink = Uplink(lambda: [target], gateway=server.server_address, pool=4)
    uplink.start_thread()
    stop = threading.Event()

    def churn():
        while not stop.is_set():
            gc.collect()
            time.sleep(0.01)

    try:
        assert _wait(lambda: relay.relay.idle.qsize() == 4)
        threading.Thread(target=churn, daemon=True).start()
        with ThreadPoolExecutor(10) as pool:
            replies = list(pool.map(lambda i: _http_get(relay.agent_port, f"/{i}"), range(30)))
        assert all(r.endswith("x" * 20000) for r in replies)
    finally:
        stop.set()
        uplink.stop()
        server.shutdown()
