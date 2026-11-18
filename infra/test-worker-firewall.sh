#!/usr/bin/env bash
# Functional test of a cloud worker's firewall (the rules in infra/worker-init.sh), using
# network namespaces: nothing here touches this machine's real network. Simulates the
# worker, two containers on one Docker bridge, the internet with the cloud metadata
# address, the control server and a stranger; loads the real rules and checks what is
# blocked and what is reachable. Used by CI; safe to run on a dev box.
#
# Needs root, iproute2, nftables and netcat-openbsd.
# Usage: sudo infra/test-worker-firewall.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDS=()
RULES="$(mktemp)"
CONTROL=198.51.100.7
STRANGER=198.51.100.9
# The rules exactly as the worker writes them, with its interface and the control address.
sed -n '/^cat > \/etc\/fishbowl\/worker.nft <<EOF$/,/^EOF$/p' "$HERE/worker-init.sh" | sed '1d;$d' \
    | sed -e "s/\$WAN_IF/wan0/g" -e "s/\$CONTROL_IP/$CONTROL/g" > "$RULES"
grep -q 'table inet fishbowl_worker' "$RULES" || { echo "could not extract the rules" >&2; exit 2; }

NS=(host up ctr ctr2)
cleanup() {
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
    for ns in "${NS[@]}"; do ip netns del "fbw-$ns" 2>/dev/null || true; done
    rm -f "$RULES"
}
trap cleanup EXIT
for ns in "${NS[@]}"; do
    if ip netns list | grep -q "^fbw-$ns\b"; then
        echo "fbw-$ns already exists: ip netns del fbw-$ns" >&2
        trap - EXIT
        exit 2
    fi
    ip netns add "fbw-$ns"
    ip -n "fbw-$ns" link set lo up
done
HOST=(ip netns exec fbw-host)
UP=(ip netns exec fbw-up)
CTR=(ip netns exec fbw-ctr)
CTR2=(ip netns exec fbw-ctr2)

# The worker's public interface, to the internet (and the control server, and a stranger).
ip link add wan0 type veth peer name up0
ip link set wan0 netns fbw-host
ip link set up0 netns fbw-up
ip -n fbw-host addr add 198.51.100.2/24 dev wan0
ip -n fbw-host link set wan0 up
ip -n fbw-up addr add 198.51.100.1/24 dev up0
ip -n fbw-up addr add "$CONTROL/24" dev up0
ip -n fbw-up addr add "$STRANGER/24" dev up0
ip -n fbw-up link set up0 up
for addr in 203.0.113.9 169.254.169.254 10.7.7.7; do ip -n fbw-up addr add "$addr/32" dev lo; done
ip -n fbw-up route add 10.99.0.0/24 via 198.51.100.2
ip -n fbw-host route add default via 198.51.100.1

# A Docker bridge on the worker with two containers on it.
ip -n fbw-host link add br-fbtest type bridge
ip -n fbw-host addr add 10.99.0.1/24 dev br-fbtest
ip -n fbw-host link set br-fbtest up
for pair in "ctr c0 10.99.0.2" "ctr2 c1 10.99.0.3"; do
    read -r ns ifname addr <<< "$pair"
    ip link add "v$ifname" type veth peer name "$ifname"
    ip link set "v$ifname" netns fbw-host
    ip link set "$ifname" netns "fbw-$ns"
    ip -n fbw-host link set "v$ifname" master br-fbtest up
    ip -n "fbw-$ns" addr add "$addr/24" dev "$ifname"
    ip -n "fbw-$ns" link set "$ifname" up
    ip -n "fbw-$ns" route add default via 10.99.0.1
done
"${HOST[@]}" sysctl -qw net.ipv4.ip_forward=1
# Docker turns this on: bridged traffic then passes the forward hook too.
bridged_nf=0
if modprobe br_netfilter 2>/dev/null || [[ -d /proc/sys/net/bridge ]]; then
    "${HOST[@]}" sysctl -qw net.bridge.bridge-nf-call-iptables=1 2>/dev/null && bridged_nf=1
fi

listen() {  # ns port
    ip netns exec "$1" sh -c "while true; do echo hi | nc -l -p $2 -q1; done" >/dev/null 2>&1 &
    PIDS+=("$!")
}
failures=0
check() {  # expected(open|blocked) description command...
    local expected="$1" desc="$2" result
    shift 2
    if "$@" >/dev/null 2>&1; then result=open; else result=blocked; fi
    if [[ "$result" == "$expected" ]]; then
        printf 'ok    %-58s %s\n' "$desc" "$result"
    else
        printf 'FAIL  %-58s %s (expected %s)\n' "$desc" "$result" "$expected"
        failures=$((failures + 1))
    fi
}

listen fbw-up 80        # the internet, the metadata address, a private address
listen fbw-host 2376    # the worker's Docker API
listen fbw-host 22      # (SSH is disabled on a worker; if anything listened, it stays shut)
listen fbw-ctr 7443     # the relay's uplink port (published by Docker in reality)
listen fbw-ctr 8080     # the relay's agent port
listen fbw-ctr2 9000    # another container on the same bridge
sleep 1

echo "== Baseline (no rules): everything open"
check open "container -> internet tcp/80 (baseline)"       "${CTR[@]}" nc -z -w2 203.0.113.9 80
check open "stranger -> worker tcp/2376 (baseline)"        "${UP[@]}" nc -z -w2 -s "$STRANGER" 198.51.100.2 2376

echo "== With the worker's rules"
"${HOST[@]}" nft -f "$RULES"
"${HOST[@]}" nft -f "$RULES"   # reload is idempotent
check open    "control -> worker tcp/2376 (Docker API)"     "${UP[@]}" nc -z -w2 -s "$CONTROL" 198.51.100.2 2376
check blocked "stranger -> worker tcp/2376"                 "${UP[@]}" nc -z -w2 -s "$STRANGER" 198.51.100.2 2376
check blocked "control -> worker tcp/22"                    "${UP[@]}" nc -z -w2 -s "$CONTROL" 198.51.100.2 22
check open    "control -> relay tcp/7443 (uplink)"          "${UP[@]}" nc -z -w2 -s "$CONTROL" 10.99.0.2 7443
check blocked "stranger -> relay tcp/7443"                  "${UP[@]}" nc -z -w2 -s "$STRANGER" 10.99.0.2 7443
check blocked "control -> relay tcp/8080 (agents only)"     "${UP[@]}" nc -z -w2 -s "$CONTROL" 10.99.0.2 8080
check blocked "container -> internet tcp/80"                "${CTR[@]}" nc -z -w2 203.0.113.9 80
check blocked "container -> cloud metadata tcp/80"          "${CTR[@]}" nc -z -w2 169.254.169.254 80
check blocked "container -> private 10.x tcp/80"            "${CTR[@]}" nc -z -w2 10.7.7.7 80
check blocked "container -> control server tcp/80"          "${CTR[@]}" nc -z -w2 "$CONTROL" 80
check blocked "container -> worker tcp/2376"                "${CTR[@]}" nc -z -w2 10.99.0.1 2376
check blocked "container -> worker public tcp/2376"         "${CTR[@]}" nc -z -w2 198.51.100.2 2376
if ((bridged_nf)); then
    check open "container -> container, same bridge (agent -> relay)" "${CTR2[@]}" nc -z -w2 10.99.0.2 8080
else
    echo "skip  container -> container, same bridge: no br_netfilter here"
fi
check open    "worker -> internet tcp/80 (image pulls)"     "${HOST[@]}" nc -z -w2 203.0.113.9 80

echo
if [[ $failures -eq 0 ]]; then
    echo "Worker firewall test passed."
else
    echo "$failures check(s) failed."
    exit 1
fi
