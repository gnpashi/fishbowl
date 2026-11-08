#!/usr/bin/env bash
# Builds the cloud-init seed (NoCloud) for the Fishbowl lab VM: user-data,
# meta-data, network-config and a seed.iso that the VM reads on first boot.
# Called by create-vm.sh; can also be run on its own to inspect the files.
#
# Usage: make-seed.sh <out-dir> <ssh-public-key-file> <console-password-hash>
#   console-password-hash: a crypt(3) hash, e.g. from `openssl passwd -6`.
#   The password works only on the VM's serial console (virsh console),
#   never over SSH.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 <out-dir> <ssh-public-key-file> <console-password-hash>" >&2
    exit 2
fi
out="$1"
pubkey="$(cat "$2")"
password_hash="$3"

command -v cloud-localds >/dev/null || {
    echo "Missing cloud-localds (package cloud-image-utils). Run host-setup.sh." >&2
    exit 1
}

mkdir -p "$out"
read -r -a dns_servers <<< "$VM_DNS"
dns_list="$(printf '%s, ' "${dns_servers[@]}")"
dns_list="${dns_list%, }"
# vm-docker-disk.sh, indented for the YAML block below.
docker_disk_script="$(sed 's/^/      /' "$HERE/vm-docker-disk.sh")"

cat > "$out/meta-data" <<METADATA
instance-id: $VM_NAME-$(date +%Y%m%d%H%M%S)
local-hostname: $VM_NAME
METADATA

cat > "$out/user-data" <<USERDATA
#cloud-config
hostname: $VM_NAME
fqdn: $VM_NAME
users:
  - name: $VM_USER
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: false
    hashed_passwd: '$password_hash'
    ssh_authorized_keys:
      - $pubkey
ssh_pwauth: false
disable_root: true
package_update: true
package_upgrade: true
packages:
  - docker.io
  - docker-compose-v2
  - git
  - curl
  - ca-certificates
  - iputils-ping
  - xfsprogs
write_files:
  - path: /usr/local/sbin/fishbowl-docker-disk
    permissions: "0755"
    content: |
$docker_disk_script
swap:
  filename: /swap.img
  size: 2G
  maxsize: 2G
runcmd:
  - [usermod, -aG, docker, $VM_USER]
  - [systemctl, enable, --now, docker]
  - [/usr/local/sbin/fishbowl-docker-disk]
final_message: "Fishbowl lab VM ready after \$UPTIME seconds"
USERDATA

# DHCP from libvirt (the network reserves VM_IP for VM_MAC), with our own DNS
# servers instead of whatever DHCP offers. The image falls back to DHCP even if
# this file is ignored, so the VM stays reachable either way.
cat > "$out/network-config" <<NETCFG
version: 2
ethernets:
  primary:
    match:
      macaddress: "$VM_MAC"
    dhcp4: true
    dhcp4-overrides:
      use-dns: false
    dhcp6: false
    accept-ra: false
    nameservers:
      addresses: [$dns_list]
NETCFG

cloud-localds --network-config="$out/network-config" "$out/seed.iso" \
    "$out/user-data" "$out/meta-data"
echo "Seed written to $out/seed.iso"
