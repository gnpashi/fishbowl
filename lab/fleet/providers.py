"""Cloud providers that create and delete workers. DigitalOcean first; a fake for tests.

Everything the lab creates at a provider carries the tag `fishbowl-worker`, so the reaper
can find what it made even if its own records were lost.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

TAG = "fishbowl-worker"
FIREWALL_NAME = "fishbowl-workers"
IMAGE = "ubuntu-24-04-x64"


class ProviderError(Exception):
    pass


@dataclass
class Machine:
    provider_id: str
    name: str
    status: str  # new | active | off | archive (DigitalOcean's words)
    address: str | None
    created_at: float | None = None


@dataclass
class Size:
    slug: str
    vcpus: int
    memory_mb: int
    disk_gb: int
    price_hourly: float
    regions: list[str]
    available: bool = True


class Provider(Protocol):
    name: str

    def create(self, *, name: str, size: str, region: str, user_data: str) -> Machine: ...
    def get(self, provider_id: str) -> Machine | None: ...
    def delete(self, provider_id: str) -> None: ...
    def list_tagged(self) -> list[Machine]: ...
    def sizes(self) -> list[Size]: ...
    def ensure_firewall(self, control_ip: str, ports: list[int]) -> None: ...


class DigitalOcean:
    """The DigitalOcean API (v2), with a token scoped to droplets, firewalls and tags."""

    name = "digitalocean"

    def __init__(self, token: str, base_url: str = "https://api.digitalocean.com/v2",
                 transport: httpx.BaseTransport | None = None) -> None:  # fmt: skip
        self.http = httpx.Client(
            base_url=base_url, timeout=30, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )  # fmt: skip

    def _call(self, method: str, path: str, **kw) -> dict[str, Any]:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ProviderError(f"DigitalOcean: {type(exc).__name__}") from exc
        if r.status_code == 404 and method in ("GET", "DELETE"):
            return {"_status": 404}
        if r.status_code >= 400:
            try:
                message = r.json().get("message", r.text)
            except ValueError:
                message = r.text
            raise ProviderError(f"DigitalOcean {r.status_code}: {message[:300]}")
        return r.json() if r.content else {}

    @staticmethod
    def _machine(d: dict[str, Any]) -> Machine:
        address = next((n["ip_address"] for n in d.get("networks", {}).get("v4", [])
                        if n.get("type") == "public"), None)  # fmt: skip
        return Machine(str(d["id"]), d["name"], d["status"], address)

    def create(self, *, name: str, size: str, region: str, user_data: str) -> Machine:
        body = {"name": name, "region": region, "size": size, "image": IMAGE,
                "user_data": user_data, "tags": [TAG], "ipv6": False, "monitoring": False,
                "backups": False}  # fmt: skip
        return self._machine(self._call("POST", "/droplets", json=body)["droplet"])

    def get(self, provider_id: str) -> Machine | None:
        data = self._call("GET", f"/droplets/{provider_id}")
        return None if data.get("_status") == 404 else self._machine(data["droplet"])

    def delete(self, provider_id: str) -> None:
        self._call("DELETE", f"/droplets/{provider_id}")

    def list_tagged(self) -> list[Machine]:
        out, page = [], 1
        while True:
            data = self._call("GET", "/droplets", params={"tag_name": TAG, "per_page": 200,
                                                          "page": page})  # fmt: skip
            out += [self._machine(d) for d in data.get("droplets", [])]
            if not data.get("links", {}).get("pages", {}).get("next"):
                return out
            page += 1

    def sizes(self) -> list[Size]:
        data = self._call("GET", "/sizes", params={"per_page": 200})
        return [Size(s["slug"], s["vcpus"], s["memory"], s["disk"], float(s["price_hourly"]),
                     s.get("regions", []), s.get("available", True))
                for s in data.get("sizes", [])]  # fmt: skip

    def ensure_firewall(self, control_ip: str, ports: list[int]) -> None:
        """One cloud firewall for every tagged worker: inbound only the given ports, only
        from the control server. (The worker's own nftables say the same: two layers.)"""
        body = {
            "name": FIREWALL_NAME,
            "inbound_rules": [{"protocol": "tcp", "ports": str(p),
                               "sources": {"addresses": [f"{control_ip}/32"]}} for p in ports],
            "outbound_rules": [
                {"protocol": proto, "ports": "all" if proto != "icmp" else None,
                 "destinations": {"addresses": ["0.0.0.0/0", "::/0"]}}
                for proto in ("tcp", "udp", "icmp")
            ],
            "tags": [TAG],
        }  # fmt: skip
        for rule in body["outbound_rules"]:
            if rule["ports"] is None:
                del rule["ports"]
        # A firewall can only name a tag that exists, and the tag is otherwise first made
        # with the first worker: make it now (DigitalOcean refused the firewall before).
        self.ensure_tag()
        existing = [f for f in self._call("GET", "/firewalls", params={"per_page": 200})
                    .get("firewalls", []) if f["name"] == FIREWALL_NAME]  # fmt: skip
        if existing:
            self._call("PUT", f"/firewalls/{existing[0]['id']}", json=body)
        else:
            self._call("POST", "/firewalls", json=body)

    def ensure_tag(self) -> None:
        try:
            self._call("POST", "/tags", json={"name": TAG})
        except ProviderError as exc:
            if "exist" not in str(exc).lower():  # already there: fine
                raise

    def check_token(self) -> dict[str, Any]:
        account = self._call("GET", "/account")["account"]
        return {"droplet_limit": account.get("droplet_limit"), "status": account.get("status")}


@dataclass
class FakeProvider:
    """Machines in memory: `boot_after` polls to become active with an address."""

    name: str = "fake"
    boot_after: int = 1
    machines: dict[str, dict[str, Any]] = field(default_factory=dict)
    firewall: dict[str, Any] | None = None
    created: list[dict[str, Any]] = field(default_factory=list)
    _ids: Any = field(default_factory=lambda: itertools.count(1000))
    fail_create: bool = False

    def create(self, *, name, size, region, user_data):
        if self.fail_create:
            raise ProviderError("fake: no capacity")
        pid = str(next(self._ids))
        self.machines[pid] = {"name": name, "polls": 0, "status": "new", "address": None,
                              "size": size, "region": region, "created": time.time()}  # fmt: skip
        self.created.append({"name": name, "size": size, "region": region, "user_data": user_data})
        return Machine(pid, name, "new", None)

    def get(self, provider_id):
        m = self.machines.get(provider_id)
        if m is None:
            return None
        m["polls"] += 1
        if m["polls"] >= self.boot_after and m["status"] == "new":
            m["status"], m["address"] = "active", f"203.0.113.{int(provider_id) % 250}"
        return Machine(provider_id, m["name"], m["status"], m["address"])

    def delete(self, provider_id):
        self.machines.pop(provider_id, None)

    def list_tagged(self):
        return [
            Machine(pid, m["name"], m["status"], m["address"]) for pid, m in self.machines.items()
        ]

    def sizes(self):
        return [
            Size("s-2vcpu-4gb", 2, 4096, 80, 0.03571, ["fra1", "ams3"]),
            Size("s-8vcpu-16gb", 8, 16384, 320, 0.14286, ["fra1", "ams3"]),
            Size("m-4vcpu-32gb", 4, 32768, 100, 0.25, ["fra1"]),
        ]

    def ensure_firewall(self, control_ip, ports):
        self.firewall = {"control_ip": control_ip, "ports": ports}

    def check_token(self):
        return {"droplet_limit": 10, "status": "active"}
