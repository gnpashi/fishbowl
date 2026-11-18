"""The DigitalOcean client against a stand-in of its API (httpx.MockTransport) that keeps
the rules that bit us: a firewall may only name a tag that exists."""

import json

import httpx
import pytest

from lab.fleet.providers import FIREWALL_NAME, TAG, DigitalOcean, ProviderError


class FakeDO:
    def __init__(self):
        self.tags, self.firewalls, self.droplets, self.calls = set(), {}, {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path.removeprefix("/v2"), request.method
        body = json.loads(request.content) if request.content else {}
        self.calls.append((method, path))
        assert request.headers["Authorization"] == "Bearer tok"
        if (method, path) == ("POST", "/tags"):
            if body["name"] in self.tags:
                return httpx.Response(
                    422, json={"id": "unprocessable_entity", "message": "tag already exists"}
                )
            self.tags.add(body["name"])
            return httpx.Response(201, json={"tag": {"name": body["name"]}})
        if (method, path) == ("GET", "/firewalls"):
            return httpx.Response(200, json={"firewalls": list(self.firewalls.values())})
        if method in ("POST", "PUT") and path.startswith("/firewalls"):
            missing = [t for t in body.get("tags", []) if t not in self.tags]
            if missing:
                return httpx.Response(422, json={"id": "unprocessable_entity",
                                                 "message": f"tag {missing[0]} does not exist"})  # fmt: skip
            fid = path.split("/")[-1] if method == "PUT" else f"fw-{len(self.firewalls) + 1}"
            self.firewalls[fid] = {"id": fid, **body}
            return httpx.Response(
                200 if method == "PUT" else 202, json={"firewall": self.firewalls[fid]}
            )
        if (method, path) == ("POST", "/droplets"):
            did = 100 + len(self.droplets)
            self.tags.update(body["tags"])
            self.droplets[did] = {"id": did, "name": body["name"], "status": "new", "networks": {"v4": []},
                                  "tags": body["tags"], "body": body}  # fmt: skip
            return httpx.Response(202, json={"droplet": self.droplets[did]})
        if method == "GET" and path.startswith("/droplets/"):
            d = self.droplets.get(int(path.split("/")[-1]))
            if d is None:
                return httpx.Response(404, json={"id": "not_found", "message": "not found"})
            d["status"] = "active"
            d["networks"] = {"v4": [{"ip_address": "10.110.0.5", "type": "private"},
                                    {"ip_address": "203.0.113.50", "type": "public"}]}  # fmt: skip
            return httpx.Response(200, json={"droplet": d})
        if method == "DELETE" and path.startswith("/droplets/"):
            self.droplets.pop(int(path.split("/")[-1]), None)
            return httpx.Response(204)
        if (method, path) == ("GET", "/droplets"):
            assert request.url.params["tag_name"] == TAG
            return httpx.Response(200, json={"droplets": list(self.droplets.values()), "links": {}})
        if (method, path) == ("GET", "/sizes"):
            return httpx.Response(200, json={"sizes": [{"slug": "s-4vcpu-8gb", "vcpus": 4, "memory": 8192,
                                  "disk": 160, "price_hourly": 0.07143, "regions": ["fra1"], "available": True}]})  # fmt: skip
        return httpx.Response(500, json={"message": f"unexpected {method} {path}"})


@pytest.fixture
def do():
    api = FakeDO()
    return DigitalOcean("tok", transport=httpx.MockTransport(api)), api


def test_the_first_firewall_works_on_a_new_account(do):
    client, api = do
    client.ensure_firewall("198.51.100.7", [2376, 7443])
    fw = next(iter(api.firewalls.values()))
    assert fw["name"] == FIREWALL_NAME and fw["tags"] == [TAG]
    assert [r["ports"] for r in fw["inbound_rules"]] == ["2376", "7443"]
    assert all(r["sources"]["addresses"] == ["198.51.100.7/32"] for r in fw["inbound_rules"])
    client.ensure_firewall("198.51.100.8", [2376, 7443])  # again: updated, not duplicated
    assert len(api.firewalls) == 1
    assert next(iter(api.firewalls.values()))["inbound_rules"][0]["sources"]["addresses"] == [
        "198.51.100.8/32"
    ]


def test_a_droplet_is_created_tagged_and_found_and_deleted(do):
    client, _ = do
    m = client.create(name="wkr-1", size="s-4vcpu-8gb", region="fra1", user_data="#!/bin/bash")
    assert m.status == "new" and m.address is None
    m = client.get(m.provider_id)
    assert m.status == "active" and m.address == "203.0.113.50"  # the public one, not the private
    assert [x.name for x in client.list_tagged()] == ["wkr-1"]
    client.delete(m.provider_id)
    assert client.get(m.provider_id) is None
    assert client.sizes()[0].price_hourly == 0.07143


def test_errors_carry_the_providers_message(do):
    client, api = do
    api.tags.add("x")
    with pytest.raises(ProviderError, match="unexpected"):
        client._call("GET", "/nothing-here")
