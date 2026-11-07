#!/usr/bin/env bash
# Creates the Fishbowl lab VM (Ubuntu 24.04 minimal, Docker installed by cloud-init)
# on an isolated libvirt NAT network. Run host-setup.sh first.
#
# Usage: sudo ./create-vm.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

for cmd in virsh virt-install qemu-img curl sha256sum; do
    command -v "$cmd" >/dev/null || { echo "Missing $cmd. Run host-setup.sh first." >&2; exit 1; }
done

if ! systemctl is-active --quiet fishbowl-firewall.service; then
    echo "The Fishbowl firewall is not active. Run host-setup.sh first." >&2
    exit 1
fi

if virsh dominfo "$VM_NAME" >/dev/null 2>&1; then
    echo "VM $VM_NAME already exists. Use destroy-vm.sh to remove it first." >&2
    exit 1
fi

# --- SSH key ---------------------------------------------------------------
if [[ -z "$SSH_PUBKEY" ]]; then
    user_home="$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)"
    for candidate in "$user_home/.ssh/id_ed25519.pub" "$user_home/.ssh/id_rsa.pub"; do
        if [[ -f "$candidate" ]]; then SSH_PUBKEY="$candidate"; break; fi
    done
fi
if [[ -z "$SSH_PUBKEY" || ! -f "$SSH_PUBKEY" ]]; then
    echo "No SSH public key found. Create one with: ssh-keygen -t ed25519" >&2
    echo "or set SSH_PUBKEY in config.env." >&2
    exit 1
fi
pubkey="$(cat "$SSH_PUBKEY")"
echo "==> Using SSH key $SSH_PUBKEY"

# --- Base image (verified) --------------------------------------------------
install -d -m 0711 "$IMAGE_DIR"
cd "$IMAGE_DIR"
echo "==> Downloading Ubuntu cloud image checksums"
curl -fsSL -o SHA256SUMS "$IMAGE_BASE_URL/SHA256SUMS"
if [[ ! -f "$IMAGE_FILE" ]] || ! grep " \*\?$IMAGE_FILE\$" SHA256SUMS | sha256sum -c --status; then
    echo "==> Downloading $IMAGE_FILE"
    curl -fL -o "$IMAGE_FILE" "$IMAGE_BASE_URL/$IMAGE_FILE"
fi
echo "==> Verifying image checksum"
grep " \*\?$IMAGE_FILE\$" SHA256SUMS | sha256sum -c -

# --- Network ----------------------------------------------------------------
if ! virsh net-info "$NET_NAME" >/dev/null 2>&1; then
    echo "==> Defining libvirt network $NET_NAME ($NET_GATEWAY/$NET_PREFIX, NAT, no DHCP)"
    net_xml="$(mktemp)"
    cat > "$net_xml" <<NET
<network>
  <name>$NET_NAME</name>
  <forward mode='nat'/>
  <bridge name='$NET_BRIDGE' stp='on' delay='0'/>
  <ip address='$NET_GATEWAY' prefix='$NET_PREFIX'/>
</network>
NET
    virsh net-define "$net_xml"
    rm -f "$net_xml"
    virsh net-autostart "$NET_NAME"
fi
virsh net-info "$NET_NAME" | grep -q 'Active:.*yes' || virsh net-start "$NET_NAME"

# --- Disk -------------------------------------------------------------------
disk="$IMAGE_DIR/$VM_NAME.qcow2"
echo "==> Creating ${VM_DISK_GB}G disk $disk"
qemu-img convert -O qcow2 "$IMAGE_FILE" "$disk"
qemu-img resize "$disk" "${VM_DISK_GB}G"

# --- cloud-init -------------------------------------------------------------
ci_dir="$(mktemp -d)"
trap 'rm -rf "$ci_dir"' EXIT

read -r -a dns_servers <<< "$VM_DNS"
dns_list="$(printf '%s, ' "${dns_servers[@]}")"
dns_list="${dns_list%, }"

cat > "$ci_dir/user-data" <<USERDATA
#cloud-config
hostname: $VM_NAME
users:
  - name: $VM_USER
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: true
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
swap:
  filename: /swap.img
  size: 2G
  maxsize: 2G
runcmd:
  - [usermod, -aG, docker, $VM_USER]
  - [systemctl, enable, --now, docker]
final_message: "Fishbowl lab VM ready after \$UPTIME seconds"
USERDATA

cat > "$ci_dir/network-config" <<NETCFG
version: 2
ethernets:
  primary:
    match:
      name: "en*"
    addresses: [$VM_IP/$NET_PREFIX]
    routes:
      - to: default
        via: $NET_GATEWAY
    nameservers:
      addresses: [$dns_list]
NETCFG

# --- VM ---------------------------------------------------------------------
echo "==> Creating VM $VM_NAME ($VM_VCPUS vCPU, ${VM_MEMORY_MB}MB RAM)"
virt-install \
    --name "$VM_NAME" \
    --memory "$VM_MEMORY_MB" \
    --vcpus "$VM_VCPUS" \
    --cpu host-passthrough \
    --osinfo detect=on,require=off \
    --disk "path=$disk,format=qcow2,bus=virtio" \
    --network "network=$NET_NAME,model=virtio" \
    --cloud-init "user-data=$ci_dir/user-data,network-config=$ci_dir/network-config" \
    --import \
    --graphics none \
    --noautoconsole
virsh autostart "$VM_NAME"

cat <<DONE

VM created. cloud-init needs a few minutes to install Docker.
  1. Wait, then connect:   ssh $VM_USER@$VM_IP
  2. In the VM:            cloud-init status --wait
  3. Check isolation:      see infra/README.md (verify-isolation.sh)
DONE
