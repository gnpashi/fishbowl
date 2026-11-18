#!/bin/bash
# Bootstraps a Fishbowl cloud worker (PLAN.md, stage 11). The fleet service fills in the
# @PLACEHOLDERS@ and gives this to the provider as the machine's user data: it runs once,
# as root, at first boot, on a fresh Ubuntu 24.04. Never run it on any other machine.
#
# What it does, in this order:
#   1. a deadline: the machine powers itself off after @MAX_MINUTES@ minutes whatever
#      happens (it stops the agents; the lab also deletes the machine, which ends billing);
#   2. no SSH: nobody logs in to a worker; the lab talks to its Docker API only;
#   3. the firewall, before anything listens: inbound only the Docker API (2376) and the
#      relay's uplink port (7443), only from the control server (@CONTROL_IP@); nothing
#      running in a container may open a connection out of the machine or to the machine;
#   4. Docker on an XFS file with project quotas (per-agent disk caps) and a pool of
#      small networks (one per agent), its API on TCP with TLS: only a client holding the
#      control server's certificate (signed by this worker's own CA) is accepted;
#   5. removes the copies of this script (it holds the worker's TLS key).
set -euo pipefail
exec >> /var/log/fishbowl-worker-init.log 2>&1
echo "fishbowl worker init: $(date -u +%FT%TZ)"

CONTROL_IP="@CONTROL_IP@"
MAX_MINUTES="@MAX_MINUTES@"

# --- 1. the deadline --------------------------------------------------------------------
shutdown -P "+$MAX_MINUTES" "fishbowl: this worker's lifetime is over" || true

# --- 2. no SSH ---------------------------------------------------------------------------
systemctl disable --now ssh.socket ssh.service 2>/dev/null || true

# --- 3. the firewall -----------------------------------------------------------------------
WAN_IF="$(ip -o route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')"
install -d -m 700 /etc/fishbowl
cat > /etc/fishbowl/worker.nft <<EOF
table inet fishbowl_worker
delete table inet fishbowl_worker
table inet fishbowl_worker {
    chain input {
        type filter hook input priority filter - 10; policy accept;
        iifname "lo" accept
        ct state established,related accept
        ct state invalid drop
        iifname "br-*" counter drop
        iifname "docker0" counter drop
        meta l4proto { icmp, ipv6-icmp } accept
        iifname "$WAN_IF" ip saddr $CONTROL_IP tcp dport 2376 accept
        udp sport 67 udp dport 68 accept
        counter drop
    }
    chain forward {
        type filter hook forward priority filter - 10; policy accept;
        ct state established,related accept
        # The relay's uplink port, published by Docker: only from the control server.
        iifname "$WAN_IF" oifname "br-*" ip saddr $CONTROL_IP tcp dport 7443 accept
        iifname "$WAN_IF" counter drop
        # Containers: no IPv6, and no new connection out of their bridges (not to the
        # internet, the provider's private network or its metadata address).
        iifname { "br-*", "docker0" } meta nfproto ipv6 counter drop
        iifname { "br-*", "docker0" } oifname != "br-*" counter drop
    }
}
EOF
nft -f /etc/fishbowl/worker.nft
cat > /etc/systemd/system/fishbowl-worker-firewall.service <<'EOF'
[Unit]
Description=Fishbowl worker firewall
Before=network-pre.target docker.service
Wants=network-pre.target
[Service]
Type=oneshot
ExecStart=/usr/sbin/nft -f /etc/fishbowl/worker.nft
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
EOF
systemctl enable fishbowl-worker-firewall.service

# --- 4. Docker ---------------------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io xfsprogs nftables
systemctl stop docker.socket docker.service || true

free_gb=$(df -BG --output=avail /var/lib | tail -1 | tr -dc '0-9')
disk_gb=$((free_gb * 80 / 100))
install -d -m 700 /var/lib/fishbowl
fallocate -l "${disk_gb}G" /var/lib/fishbowl/docker.img
mkfs.xfs -q -f -L fbdocker /var/lib/fishbowl/docker.img
rm -rf /var/lib/docker && install -d -m 710 /var/lib/docker
echo "/var/lib/fishbowl/docker.img /var/lib/docker xfs loop,defaults,pquota,nofail 0 0" >> /etc/fstab
mount /var/lib/docker

install -d -m 700 /etc/docker/fishbowl
echo "@CA_PEM_B64@" | base64 -d > /etc/docker/fishbowl/ca.pem
echo "@CERT_PEM_B64@" | base64 -d > /etc/docker/fishbowl/server-cert.pem
echo "@KEY_PEM_B64@" | base64 -d > /etc/docker/fishbowl/server-key.pem
chmod 600 /etc/docker/fishbowl/*
cat > /etc/docker/daemon.json <<'EOF'
{
  "storage-driver": "overlay2",
  "features": {"containerd-snapshotter": false},
  "default-address-pools": [{"base": "10.96.0.0/12", "size": 28}],
  "hosts": ["unix:///var/run/docker.sock", "tcp://0.0.0.0:2376"],
  "tls": true,
  "tlsverify": true,
  "tlscacert": "/etc/docker/fishbowl/ca.pem",
  "tlscert": "/etc/docker/fishbowl/server-cert.pem",
  "tlskey": "/etc/docker/fishbowl/server-key.pem",
  "log-driver": "json-file",
  "log-opts": {"max-size": "10m", "max-file": "1"}
}
EOF
# The packaged unit passes -H fd://, which conflicts with "hosts" in daemon.json.
install -d /etc/systemd/system/docker.service.d
printf '[Service]\nExecStart=\nExecStart=/usr/bin/dockerd --containerd=/run/containerd/containerd.sock\n' \
    > /etc/systemd/system/docker.service.d/fishbowl.conf
systemctl daemon-reload
systemctl enable --now docker
nft -f /etc/fishbowl/worker.nft   # again, after Docker added its own rules (ours stay first)

docker info --format '{{.Driver}} {{range .DriverStatus}}{{if eq (index . 0) "Backing Filesystem"}}{{index . 1}}{{end}}{{end}}'

# --- 5. no copies of the key in this script --------------------------------------------------
rm -f /var/lib/cloud/instance/user-data.txt* /var/lib/cloud/instance/scripts/* 2>/dev/null || true
find /var/lib/cloud/instances -name 'user-data.txt*' -delete 2>/dev/null || true
echo "fishbowl worker ready: $(date -u +%FT%TZ)"
