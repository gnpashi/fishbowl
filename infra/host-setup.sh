#!/usr/bin/env bash
# One-time setup of the home server (Ubuntu Server) for the Fishbowl lab VM.
# Installs KVM/libvirt and zram, and installs the host firewall that isolates the VM.
#
# Usage: sudo ./host-setup.sh
# Safe to re-run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

if ! grep -q '^ID=ubuntu' /etc/os-release; then
    echo "This script expects Ubuntu Server." >&2
    exit 1
fi

echo "==> Installing packages"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
    qemu-kvm libvirt-daemon-system libvirt-clients virtinst qemu-utils \
    cpu-checker nftables zram-tools curl

echo "==> Checking KVM"
kvm-ok

if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]]; then
    echo "==> Adding $SUDO_USER to the libvirt and kvm groups"
    usermod -aG libvirt,kvm "$SUDO_USER"
fi

echo "==> Configuring zram swap (zstd, 50% of RAM)"
cat > /etc/default/zramswap <<'ZRAM'
ALGO=zstd
PERCENT=50
PRIORITY=100
ZRAM
systemctl restart zramswap

echo "==> Installing the Fishbowl host firewall"
install -d -m 0755 /etc/fishbowl
install -m 0644 "$HERE/host-nftables.conf" /etc/fishbowl/host-nftables.conf
install -m 0644 "$HERE/fishbowl-firewall.service" /etc/systemd/system/fishbowl-firewall.service
systemctl daemon-reload
systemctl enable fishbowl-firewall.service
systemctl restart fishbowl-firewall.service
# libvirtd must come up after the firewall; restart it so the dependency applies now.
systemctl restart libvirtd.service

echo "==> Firewall rules now loaded:"
nft list table inet fishbowl

cat <<DONE

Host setup done.
- Log out and back in so the libvirt group membership applies.
- Next: sudo ./create-vm.sh
DONE
