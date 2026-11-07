#!/usr/bin/env bash
# Run INSIDE the lab VM. Checks that the host firewall isolates the VM.
# Every "must fail" check passes only if the connection attempt fails.
#
# Usage: ./verify-isolation.sh <home-router-ip> <server-lan-ip>
#   e.g. ./verify-isolation.sh 192.168.1.1 192.168.1.20
set -uo pipefail

if [[ $# -ne 2 ]]; then
    echo "Usage: $0 <home-router-ip> <server-lan-ip>" >&2
    exit 2
fi
ROUTER_IP="$1"
SERVER_LAN_IP="$2"
VM_GATEWAY="$(ip route show default | awk '{print $3; exit}')"

failures=0

tcp_open() {  # host port -> 0 if a TCP connection succeeds within 3s
    timeout 3 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null
}

must_fail() {  # description, command...
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then
        echo "FAIL  $desc  (reachable, should be blocked)"
        failures=$((failures + 1))
    else
        echo "ok    $desc  (blocked)"
    fi
}

must_pass() {
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then
        echo "ok    $desc  (reachable)"
    else
        echo "FAIL  $desc  (blocked, should be reachable)"
        failures=$((failures + 1))
    fi
}

echo "Home router: $ROUTER_IP   Server LAN IP: $SERVER_LAN_IP   VM gateway: $VM_GATEWAY"
echo

must_fail "ping home router"             ping -c1 -W2 "$ROUTER_IP"
must_fail "HTTP to home router"          tcp_open "$ROUTER_IP" 80
must_fail "DNS to home router"           tcp_open "$ROUTER_IP" 53
must_fail "ping server LAN IP"           ping -c1 -W2 "$SERVER_LAN_IP"
must_fail "SSH to server LAN IP"         tcp_open "$SERVER_LAN_IP" 22
must_fail "ping host via VM gateway"     ping -c1 -W2 "$VM_GATEWAY"
must_fail "SSH to host via VM gateway"   tcp_open "$VM_GATEWAY" 22
must_fail "DNS on host via VM gateway"   tcp_open "$VM_GATEWAY" 53
must_fail "IPv6 to the internet"         curl -6 -sS -m5 -o /dev/null https://api.deepseek.com

must_pass "DNS lookup (public resolver)" getent hosts api.deepseek.com
must_pass "HTTPS to api.deepseek.com"    curl -4 -sS -m10 -o /dev/null https://api.deepseek.com

echo
if [[ $failures -eq 0 ]]; then
    echo "All isolation checks passed."
else
    echo "$failures check(s) failed. Do not run agents until this is fixed."
    exit 1
fi
