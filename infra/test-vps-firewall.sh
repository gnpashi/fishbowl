#!/usr/bin/env bash
# Functional test of vps-nftables.conf using network namespaces (no VPS needed).
# Simulates the VPS (a namespace of its own: nothing here touches this machine's real
# network), a container on a Docker bridge, the provider's network (private addresses and
# the cloud metadata address), the public internet and the tailnet; loads the real rules
# and checks what is blocked and what is reachable. Used by CI; safe to run on a dev box.
#
# Needs root, iproute2, nftables, ping and netcat-openbsd.
# Usage: sudo infra/test-vps-firewall.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIDS=()
RULES="$(mktemp)"
# As vps-setup.sh --allow-tcp 443 --allow-udp 51820 writes it (a service of the VPS's own).
sed -e 's/@WAN_IF@/wan0/' -e 's/@SSH_PORT@/22/' -e 's/@EXTRA_INPUT@/tcp dport { 443 } accept; udp dport { 51820 } accept/' \
    "$HERE/vps-nftables.conf" > "$RULES"

cleanup() {
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
    for ns in host up ctr ts; do ip netns del "fbv-$ns" 2>/dev/null || true; done
    rm -f "$RULES"
}
trap cleanup EXIT

for ns in host up ctr ts; do
    if ip netns list | grep -q "^fbv-$ns\b"; then
        echo "fbv-$ns already exists (an earlier run that did not clean up?): ip netns del fbv-$ns" >&2
        trap - EXIT
        exit 2
    fi
    ip netns add "fbv-$ns"
    ip -n "fbv-$ns" link set lo up
done

HOST=(ip netns exec fbv-host)
CTR=(ip netns exec fbv-ctr)
UP=(ip netns exec fbv-up)
TS=(ip netns exec fbv-ts)

join() {  # host-if host-addr/len other-ns other-if other-addr/len: a veth between the VPS and a namespace
    ip link add "$1" type veth peer name "$4"
    ip link set "$1" netns fbv-host
    ip link set "$4" netns "$3"
    ip -n fbv-host addr add "$2" dev "$1"
    ip -n fbv-host link set "$1" up
    ip -n "$3" addr add "$5" dev "$4"
    ip -n "$3" link set "$4" up
}

join wan0      198.51.100.2/24 fbv-up  up0 198.51.100.1/24   # the provider's network + internet
join br-fbtest 10.99.0.1/24    fbv-ctr c0  10.99.0.2/24      # a container on a Docker bridge
join tailscale0 100.100.100.1/32 fbv-ts ts0 100.100.100.100/32   # the tailnet

ip -n fbv-host route add 100.100.100.100/32 dev tailscale0
ip -n fbv-ts route add 100.100.100.1/32 dev ts0
ip -n fbv-ts route add 10.99.0.0/24 via 100.100.100.1
# One address per thing the containers must (not) reach, all answering on the "provider" side.
for addr in 203.0.113.9 10.7.7.7 169.254.169.254 192.168.77.7; do
    ip -n fbv-up addr add "$addr/32" dev lo
done
ip -n fbv-up route add 10.99.0.0/24 via 198.51.100.2
ip -n fbv-ctr route add default via 10.99.0.1
ip -n fbv-host route add default via 198.51.100.1
"${HOST[@]}" sysctl -qw net.ipv4.ip_forward=1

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
        printf 'ok    %-46s %s\n' "$desc" "$result"
    else
        printf 'FAIL  %-46s %s (expected %s)\n' "$desc" "$result" "$expected"
        failures=$((failures + 1))
    fi
}

listen fbv-up 80      # on every address of the provider side
listen fbv-ts 80
listen fbv-host 22    # SSH on the VPS
listen fbv-host 8000  # the Admin API on the VPS
listen fbv-host 443   # a service of the VPS's own, allowed with --allow-tcp
sleep 1

echo "== Baseline (no Fishbowl rules): everything should be open"
check open "container -> internet tcp/80 (baseline)"        "${CTR[@]}" nc -z -w2 203.0.113.9 80
check open "container -> private 10.x tcp/80 (baseline)"    "${CTR[@]}" nc -z -w2 10.7.7.7 80
check open "container -> metadata tcp/80 (baseline)"        "${CTR[@]}" nc -z -w2 169.254.169.254 80
check open "container -> tailnet tcp/80 (baseline)"         "${CTR[@]}" nc -z -w2 100.100.100.100 80
check open "container -> VPS tcp/8000 (baseline)"           "${CTR[@]}" nc -z -w2 10.99.0.1 8000
check open "outside -> VPS tcp/8000 (baseline)"             "${UP[@]}" nc -z -w2 198.51.100.2 8000

echo "== With vps-nftables.conf"
"${HOST[@]}" nft -f "$RULES"
"${HOST[@]}" nft -f "$RULES"   # reload must be idempotent
check open    "container -> internet tcp/80"               "${CTR[@]}" nc -z -w2 203.0.113.9 80
check blocked "container -> private 10.x tcp/80"           "${CTR[@]}" nc -z -w2 10.7.7.7 80
check blocked "container -> private 192.168.x tcp/80"      "${CTR[@]}" nc -z -w2 192.168.77.7 80
check blocked "container -> cloud metadata tcp/80"         "${CTR[@]}" nc -z -w2 169.254.169.254 80
check blocked "container -> tailnet tcp/80"                "${CTR[@]}" nc -z -w2 100.100.100.100 80
check blocked "container -> VPS tcp/8000 (Admin API)"      "${CTR[@]}" nc -z -w2 10.99.0.1 8000
check blocked "container -> VPS tcp/22"                    "${CTR[@]}" nc -z -w2 10.99.0.1 22
check open    "outside -> VPS tcp/22 (SSH)"                "${UP[@]}" nc -z -w2 198.51.100.2 22
check blocked "outside -> VPS tcp/8000 (Admin API)"        "${UP[@]}" nc -z -w2 198.51.100.2 8000
check open    "outside -> VPS tcp/443 (--allow-tcp)"       "${UP[@]}" nc -z -w2 198.51.100.2 443
check blocked "container -> VPS tcp/443 (allowed outside)" "${CTR[@]}" nc -z -w2 10.99.0.1 443
check open    "outside -> VPS ping"                        "${UP[@]}" ping -c1 -W1 198.51.100.2
check open    "VPS -> internet tcp/80"                     "${HOST[@]}" nc -z -w2 203.0.113.9 80
check open    "VPS -> own loopback tcp/8000"               "${HOST[@]}" nc -z -w2 127.0.0.1 8000
check open    "tailnet -> VPS tcp/8000 (tailscale serve)"  "${TS[@]}" nc -z -w2 100.100.100.1 8000

echo
if [[ $failures -eq 0 ]]; then
    echo "VPS firewall test passed."
else
    echo "$failures VPS firewall check(s) failed."
    exit 1
fi
