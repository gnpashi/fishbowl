"""Helpers shared by the operator tools that call the Admin API."""

import time

import httpx


def wait_for_api(base_url: str = "http://127.0.0.1:8000", timeout: float = 60) -> None:
    """Wait until the Admin API answers /health (it may have just been restarted)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(f"{base_url}/health", timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"The Admin API at {base_url} did not come up within {timeout:.0f}s.")
        time.sleep(1)
