"""The admin service's client of the fleet service (lab/fleet/app.py).

Same method names as `Fleet`, so the manager can be given either: this client in the
stack, a `Fleet` object directly in tests.
"""

import base64
from typing import Any

import httpx

from lab.fleet.service import FleetBusy, FleetError


class FleetClient:
    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
        self.http = httpx.Client(base_url=base_url, timeout=60, transport=transport)

    def _call(self, method: str, path: str, **kw) -> Any:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise FleetError(
                f"the fleet service is not reachable ({type(exc).__name__})", 503
            ) from exc
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = {"detail": r.text}
            detail = body.get("detail")
            message = detail if isinstance(detail, str) else str(detail)
            raise (FleetBusy if body.get("busy") else FleetError)(message, r.status_code)
        return r.json()

    def status(self):
        return self._call("GET", "/status")

    def set_token(self, token: str):
        return self._call("PUT", "/token", json={"token": token})

    def remove_token(self):
        return self._call("DELETE", "/token")["removed"]

    def limits(self):
        return self._call("GET", "/limits")

    def set_limits(self, changes: dict[str, Any]):
        return self._call("PUT", "/limits", json=changes)

    def sizes(self):
        return self._call("GET", "/sizes")

    def list_workers(self):
        return self._call("GET", "/workers")

    def request(self, *, run_id: str, experiment_id: str, size=None, hours=None):
        return self._call(
            "POST",
            "/workers",
            json={"run_id": run_id, "experiment_id": experiment_id, "size": size, "hours": hours},
        )

    def get(self, worker_id: str):
        return self._call("GET", f"/workers/{worker_id}")

    def relay_files(self, worker_id: str) -> dict[str, bytes]:
        data = self._call("GET", f"/workers/{worker_id}/relay-files")
        return {k: base64.b64decode(v) for k, v in data.items()}

    def mark_ready(self, worker_id: str, checks=None):
        return self._call("POST", f"/workers/{worker_id}/ready", json={"checks": checks})

    def mark_failed(self, worker_id: str, detail: str):
        return self._call("POST", f"/workers/{worker_id}/failed", json={"detail": detail})

    def release(self, worker_id: str):
        return self._call("POST", f"/workers/{worker_id}/release")

    def delete(self, worker_id: str, reason: str = "operator"):
        return self._call("DELETE", f"/workers/{worker_id}")
