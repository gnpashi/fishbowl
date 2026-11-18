"""The worker's first-boot script (infra/worker-init.sh) with its values filled in."""

import base64
import ipaddress
import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[2] / "infra" / "worker-init.sh"


def render(*, control_ip: str, max_minutes: int, worker_files: dict[str, bytes]) -> str:
    ipaddress.IPv4Address(control_ip)  # raises on anything else: it goes into firewall rules
    if not 10 <= int(max_minutes) <= 7 * 24 * 60:
        raise ValueError("a worker lives between 10 minutes and 7 days")
    b64 = {k: base64.b64encode(v).decode() for k, v in worker_files.items()}
    text = TEMPLATE.read_text()
    for key, value in {
        "@CONTROL_IP@": control_ip,
        "@MAX_MINUTES@": str(int(max_minutes)),
        "@CA_PEM_B64@": b64["ca.pem"],
        "@CERT_PEM_B64@": b64["server-cert.pem"],
        "@KEY_PEM_B64@": b64["server-key.pem"],
    }.items():
        text = text.replace(key, value)
    leftover = set(re.findall(r"@[A-Z_]+@", text)) - {"@PLACEHOLDERS@"}  # (in a comment)
    if leftover:
        raise ValueError(f"unfilled placeholders: {sorted(leftover)}")
    return text
