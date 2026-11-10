#!/usr/bin/env bash
# Proves on the real VPS that the firewall (vps-nftables.conf) catches what containers
# send, with Docker's own rules in place (the test in CI has none). Run as root, on the VPS,
# after the first deploy:   sudo ./infra/vps-check.sh
#
# A container on an ordinary Docker bridge:
#   - reaches the public internet (the control: the gateway needs it);
#   - tries a private address, the cloud metadata address and a 192.168 address: the
#     firewall's drop counters must count the attempts (a timeout alone proves nothing:
#     nothing may be listening there anyway).
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run as root (it reads the firewall's counters)." >&2; exit 1; }
nft list table inet fishbowl_vps >/dev/null 2>&1 || {
    echo "The firewall table inet fishbowl_vps is not loaded: run vps-setup.sh first." >&2
    exit 1
}

image=fishbowl-agent:dev
docker image inspect "$image" >/dev/null 2>&1 || image=python:3.12-slim
net="fbcheck-$$"
docker network create "$net" >/dev/null
trap 'docker network rm "$net" >/dev/null 2>&1 || true' EXIT

drops() {  # packets counted by the forward chain's drop rules for private destinations
    nft list chain inet fishbowl_vps forward | awk '/ip daddr/ && /counter packets/ {
        for (i = 1; i <= NF; i++) if ($i == "packets") sum += $(i + 1) } END { print sum + 0 }'
}

connect() {  # host port -> 0 if a TCP connection opens from a container
    docker run --rm --network "$net" "$image" python3 -c '
import socket, sys
s = socket.socket()
s.settimeout(4)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    sys.exit(1)
' "$1" "$2" >/dev/null 2>&1
}

failures=0
ok() { printf 'ok    %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }

if connect 1.1.1.1 443; then ok "container -> internet tcp/443 (the control)"; else fail "container -> internet tcp/443: the gateway could not reach a provider either"; fi
for target in 10.255.255.1:80 169.254.169.254:80 192.168.255.1:80; do
    before="$(drops)"
    if connect "${target%%:*}" "${target##*:}"; then fail "container -> $target connected"; fi
    after="$(drops)"
    if ((after > before)); then ok "container -> $target: dropped by the firewall (counter $before -> $after)"; else fail "container -> $target: not counted by the firewall (counter stayed $before)"; fi
done

echo
if ((failures == 0)); then
    echo "VPS firewall proven on real Docker traffic."
else
    echo "$failures check(s) failed."
    exit 1
fi
