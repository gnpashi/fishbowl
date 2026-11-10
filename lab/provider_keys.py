"""Provider API keys set from the UI, and what the gateway learns about each provider.

Keys normally come from the VM's .env (the gateway's environment only). A key can also
be set through the Admin API: the admin service writes it to a file on the lab's data
disk that only the lab services can read (mode 600, owned by the lab user), and never
returns it, logs it or records it in an event; it keeps only a hint (the last 4
characters). The gateway reads the file on each call (a key set in the UI wins over
.env). Agents never see either: they have no access to the data disk.

The admin service has no way to reach a provider, by design. So the gateway checks the
keys and fetches balances (where the provider has a balance endpoint) and writes the
result here, for the admin service to read: a file-based handoff, no new network path.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

KEY_PATTERN = re.compile(r"^[\x21-\x7e]{8,300}$")  # printable ASCII, no spaces


def secrets_dir() -> Path:
    return Path(os.environ.get("FISHBOWL_SECRETS_DIR", "/data/secrets"))


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# --- keys (written by the admin service, read by the gateway) ---------------------


def set_key(provider: str, key: str) -> dict[str, Any]:
    if not KEY_PATTERN.match(key):
        raise ValueError("a key is 8-300 printable characters, without spaces")
    _write_private(secrets_dir() / f"{provider}.key", key.encode())
    info = {"hint": "…" + key[-4:], "set_at": int(time.time())}
    _write_private(secrets_dir() / f"{provider}.json", json.dumps(info).encode())
    return info


def remove_key(provider: str) -> bool:
    removed = False
    for suffix in (".key", ".json"):
        with contextlib.suppress(FileNotFoundError):
            (secrets_dir() / f"{provider}{suffix}").unlink()
            removed = True
    return removed


def key_info(provider: str) -> dict[str, Any] | None:
    """The hint and time of a key set in the UI (never the key itself)."""
    try:
        return json.loads((secrets_dir() / f"{provider}.json").read_text())
    except (OSError, ValueError):
        return None


def provider_key(provider: str, key_env: str) -> str:
    """The key the gateway uses: one set in the UI, else the environment's."""
    try:
        key = (secrets_dir() / f"{provider}.key").read_text().strip()
        if key:
            return key
    except OSError:
        pass
    return os.environ.get(key_env, "") if key_env else ""


# --- provider status (written by the gateway, read by the admin service) -----------


def request_check(provider: str) -> float:
    """Ask the gateway to check a provider now (it polls for these requests)."""
    at = time.time()
    _write_private(secrets_dir() / f"check-{provider}", str(at).encode())
    return at


def pending_checks() -> list[str]:
    try:
        return sorted(p.name[len("check-") :] for p in secrets_dir().glob("check-*"))
    except OSError:
        return []


def clear_check(provider: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        (secrets_dir() / f"check-{provider}").unlink()


def write_status(provider: str, status: dict[str, Any]) -> None:
    _write_private(secrets_dir() / f"status-{provider}.json", json.dumps(status).encode())


def read_status(provider: str) -> dict[str, Any] | None:
    try:
        return json.loads((secrets_dir() / f"status-{provider}.json").read_text())
    except (OSError, ValueError):
        return None


MAX_HISTORY = 5000


def append_balance(provider: str, record: dict[str, Any]) -> None:
    """One balance reading, kept so the admin can compare the provider's spending with
    what the lab recorded over the same span. Old readings beyond MAX_HISTORY drop off."""
    path = secrets_dir() / f"balance-{provider}.jsonl"
    lines = path.read_text().splitlines() if path.exists() else []
    lines.append(json.dumps(record))
    _write_private(path, ("\n".join(lines[-MAX_HISTORY:]) + "\n").encode())


def balance_history(provider: str) -> list[dict[str, Any]]:
    try:
        lines = (secrets_dir() / f"balance-{provider}.jsonl").read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return out


# --- model catalogs (fetched by the gateway, read by the admin service) ---------------


def request_catalog(provider: str) -> float:
    at = time.time()
    _write_private(secrets_dir() / f"catalog-request-{provider}", str(at).encode())
    return at


def pending_catalogs() -> list[str]:
    try:
        return sorted(
            p.name[len("catalog-request-") :] for p in secrets_dir().glob("catalog-request-*")
        )
    except OSError:
        return []


def clear_catalog_request(provider: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        (secrets_dir() / f"catalog-request-{provider}").unlink()


def write_catalog(provider: str, catalog: dict[str, Any]) -> None:
    _write_private(secrets_dir() / f"catalog-{provider}.json", json.dumps(catalog).encode())


def read_catalog(provider: str) -> dict[str, Any] | None:
    try:
        return json.loads((secrets_dir() / f"catalog-{provider}.json").read_text())
    except (OSError, ValueError):
        return None
