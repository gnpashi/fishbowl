#!/usr/bin/env bash
# Functional test of host-nftables.conf using network namespaces (no VM needed).
# Simulates the lab VM, the home LAN and the internet, loads the real rules, and
# checks what is blocked and what is reachable. Used by CI; safe to run on a dev box.
#
# Needs root, iproute2, nftables, ping and netcat-openbsd.
# Usage: sudo infra/test-firewall.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RULES="$HERE/host-nftables.conf"
PIDS=()

cleanup() {
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
    nft delete table inet fishbowl 2>/dev/null || true
    for ns in vm lan inet; do ip netns del "fbt-$ns" 2>/dev/null || true; done
    for link in fbbr0 fbt-lanh fbt-neth; do ip link del "$link" 2>/dev/null || true; done
}
trap cleanup EXIT

if ip link show fbbr0 >/dev/null 2>&1; then
    echo "fbbr0 already exists (real lab network?). Run this on a machine without the lab VM." >&2
    trap - EXIT
    exit 2
fi

link_ns() {  # host-if host-addr ns ns-if ns-addr
    ip netns add "$3"
    ip link add "$1" type veth peer name "$4"
    ip link set "$4" netns "$3"
    ip addr add "$2/24" dev "$1"
    ip link set "$1" up
    ip -n "$3" addr add "$5/24" dev "$4"
    ip -n "$3" link set "$4" up
    ip -n "$3" link set lo up
    ip -n "$3" route add default via "$2"
}

link_ns fbbr0    172.30.77.1  fbt-vm   vm0   172.30.77.10   # lab VM
link_ns fbt-lanh 192.168.50.2 fbt-lan  lan0  192.168.50.1   # home router; host LAN IP .2
link_ns fbt-neth 203.0.113.2  fbt-inet inet0 203.0.113.1    # "internet"
sysctl -qw net.ipv4.ip_forward=1
# Let forwarding through like libvirt's NAT network does (Docker may set FORWARD to DROP).
if command -v iptables >/dev/null; then
    for i in fbbr0 fbt-lanh fbt-neth; do
        iptables -I FORWARD -i "$i" -j ACCEPT
        iptables -I FORWARD -o "$i" -j ACCEPT
    done
fi

listen() {  # [ns] port
    if [[ $# -eq 2 ]]; then
        ip netns exec "$1" sh -c "while true; do echo hi | nc -l -p $2 -q1; done" >/dev/null 2>&1 &
    else
        sh -c "while true; do echo hi | nc -l -p $1 -q1; done" >/dev/null 2>&1 &
    fi
    PIDS+=("$!")
}

udp_reaches_host() {  # port [source-port] -> 0 if a UDP datagram from the VM reaches the host
    local port="$1" sport="${2:-}" got
    got="$(mktemp)"
    timeout 3 nc -u -l -p "$port" > "$got" 2>/dev/null &
    local listener=$!
    sleep 0.3
    if [[ -n "$sport" ]]; then
        echo ping | ip netns exec fbt-vm nc -u -w1 -p "$sport" 172.30.77.1 "$port" || true
    else
        echo ping | ip netns exec fbt-vm nc -u -w1 172.30.77.1 "$port" || true
    fi
    wait "$listener" 2>/dev/null || true
    [[ -s "$got" ]]
    local result=$?
    rm -f "$got"
    return $result
}

# Any UDP port other than DHCP must be blocked towards the host. Use a port nothing on
# the test machine listens on: on CI runners systemd-resolved already holds port 53, so
# a probe listener there cannot bind and the check would "pass" for the wrong reason
# (the baseline control catches that).
UDP_PROBE_PORT=15353

failures=0
check() {  # expected(open|blocked) description command...
    local expected="$1" desc="$2" result
    shift 2
    if "$@" >/dev/null 2>&1; then result=open; else result=blocked; fi
    if [[ "$result" == "$expected" ]]; then
        printf 'ok    %-40s %s\n' "$desc" "$result"
    else
        printf 'FAIL  %-40s %s (expected %s)\n' "$desc" "$result" "$expected"
        failures=$((failures + 1))
    fi
}

VM=(ip netns exec fbt-vm)
LAN=(ip netns exec fbt-lan)

echo "== Baseline (no Fishbowl rules): everything should be open"
check open "vm -> home router (baseline)" "${VM[@]}" ping -c1 -W1 192.168.50.1
check open "vm -> host (baseline)"        "${VM[@]}" ping -c1 -W1 172.30.77.1
check open "vm -> host udp/$UDP_PROBE_PORT (baseline)" udp_reaches_host "$UDP_PROBE_PORT"

echo "== With host-nftables.conf"
nft -f "$RULES"
nft -f "$RULES"   # reload must be idempotent
listen fbt-inet 443
listen fbt-lan 80
listen 2222
listen fbt-vm 22
sleep 1

check blocked "vm -> home router ping"      "${VM[@]}" ping -c1 -W1 192.168.50.1
check blocked "vm -> home router tcp/80"    "${VM[@]}" nc -z -w2 192.168.50.1 80
check blocked "vm -> host LAN IP ping"      "${VM[@]}" ping -c1 -W1 192.168.50.2
check blocked "vm -> host LAN IP tcp/2222"  "${VM[@]}" nc -z -w2 192.168.50.2 2222
check blocked "vm -> host bridge IP ping"   "${VM[@]}" ping -c1 -W1 172.30.77.1
check blocked "vm -> host bridge tcp/2222"  "${VM[@]}" nc -z -w2 172.30.77.1 2222
check blocked "home LAN -> vm tcp/22"       "${LAN[@]}" nc -z -w2 172.30.77.10 22
check open    "vm -> host DHCP udp/67"      udp_reaches_host 67 68
check blocked "vm -> host udp/$UDP_PROBE_PORT (non-DHCP)" udp_reaches_host "$UDP_PROBE_PORT"
check open    "vm -> internet tcp/443"      "${VM[@]}" nc -z -w2 203.0.113.1 443
check open    "host -> vm tcp/22 (SSH)"     nc -z -w2 172.30.77.10 22
check open    "host -> vm ping"             ping -c1 -W1 172.30.77.10

echo
if [[ $failures -eq 0 ]]; then
    echo "Firewall test passed."
else
    echo "$failures firewall check(s) failed."
    exit 1
fi
