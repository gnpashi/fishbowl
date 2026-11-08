#!/usr/bin/env bash
# One-time setup of the home server (Ubuntu Server 24.04 or newer) for the Fishbowl lab VM.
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

available() {  # package -> 0 if apt can install it (a real package, not only virtual)
    apt-cache show "$1" >/dev/null 2>&1
}

unit_exists() {  # unit name -> 0 if systemd knows it
    [[ -n "$(systemctl list-unit-files --no-legend "$1" 2>/dev/null)" ]]
}

echo "==> Installing packages"
apt-get update
# qemu-system-x86 is the real package; qemu-kvm is only a virtual name on newer releases.
packages=(qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients virtinst
    cloud-image-utils nftables curl openssl)
zram_tool=""
if available zram-tools; then
    packages+=(zram-tools); zram_tool=zram-tools
elif available systemd-zram-generator; then
    packages+=(systemd-zram-generator); zram_tool=systemd-zram-generator
fi
available cpu-checker && packages+=(cpu-checker)
DEBIAN_FRONTEND=noninteractive apt-get install -y "${packages[@]}"

echo "==> Checking KVM"
if command -v kvm-ok >/dev/null; then
    kvm-ok
elif [[ -c /dev/kvm ]]; then
    echo "/dev/kvm exists: KVM acceleration can be used"
else
    echo "/dev/kvm is missing: enable VT-x in the BIOS and check that the kvm_intel module loads." >&2
    exit 1
fi

if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]]; then
    echo "==> Adding $SUDO_USER to the libvirt and kvm groups"
    usermod -aG libvirt,kvm "$SUDO_USER"
fi

echo "==> Configuring zram swap (zstd, 50% of RAM)"
case "$zram_tool" in
    zram-tools)
        cat > /etc/default/zramswap <<'ZRAM'
ALGO=zstd
PERCENT=50
PRIORITY=100
ZRAM
        systemctl restart zramswap
        ;;
    systemd-zram-generator)
        cat > /etc/systemd/zram-generator.conf <<'ZRAM'
[zram0]
zram-size = ram / 2
compression-algorithm = zstd
swap-priority = 100
ZRAM
        systemctl daemon-reload
        systemctl restart systemd-zram-setup@zram0.service
        ;;
    *)
        echo "WARNING: no zram package available; skipping zram. The lab still works, with less headroom."
        ;;
esac

echo "==> Installing the Fishbowl host firewall"
install -d -m 0755 /etc/fishbowl
install -m 0644 "$HERE/host-nftables.conf" /etc/fishbowl/host-nftables.conf
install -m 0644 "$HERE/fishbowl-firewall.service" /etc/systemd/system/fishbowl-firewall.service
systemctl daemon-reload
systemctl reenable fishbowl-firewall.service
systemctl restart fishbowl-firewall.service

# Restart whichever libvirt daemons this release uses, so they now start after the firewall.
restarted=()
for svc in libvirtd virtqemud virtnetworkd; do
    unit_exists "$svc.service" || continue
    if systemctl is-enabled --quiet "$svc.service" 2>/dev/null \
        || systemctl is-active --quiet "$svc.service" 2>/dev/null \
        || systemctl is-enabled --quiet "$svc.socket" 2>/dev/null; then
        systemctl restart "$svc.service"
        restarted+=("$svc")
    fi
done
if [[ ${#restarted[@]} -eq 0 ]]; then
    echo "Could not find a libvirt daemon (libvirtd / virtqemud). Is libvirt installed?" >&2
    exit 1
fi
echo "==> libvirt daemons restarted after the firewall: ${restarted[*]}"

echo "==> Firewall rules now loaded:"
nft list table inet fishbowl

cat <<DONE

Host setup done.
- Log out and back in so the libvirt group membership applies.
- Next: sudo ./create-vm.sh
DONE
