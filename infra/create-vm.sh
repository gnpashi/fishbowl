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

for cmd in virsh virt-install qemu-img curl sha256sum openssl cloud-localds; do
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
# Always (re)define the network: the VM does not exist at this point, so nothing
# uses it, and this keeps an older definition from lingering.
if virsh net-info "$NET_NAME" >/dev/null 2>&1; then
    echo "==> Replacing existing libvirt network $NET_NAME"
    virsh net-destroy "$NET_NAME" >/dev/null 2>&1 || true
    virsh net-undefine "$NET_NAME"
fi
read -r -a dns_servers <<< "$VM_DNS"
dns_csv="$(IFS=,; echo "${dns_servers[*]}")"
echo "==> Defining libvirt network $NET_NAME ($NET_GATEWAY/$NET_PREFIX, NAT, DHCP: $VM_MAC -> $VM_IP)"
net_xml="$(mktemp)"
# DHCP hands out exactly one address, reserved for the VM's MAC. libvirt's DNS
# server is disabled (the firewall blocks it anyway); DHCP advertises public
# resolvers instead.
cat > "$net_xml" <<NET
<network xmlns:dnsmasq='http://libvirt.org/schemas/network/dnsmasq/1.0'>
  <name>$NET_NAME</name>
  <forward mode='nat'/>
  <bridge name='$NET_BRIDGE' stp='on' delay='0'/>
  <dns enable='no'/>
  <ip address='$NET_GATEWAY' prefix='$NET_PREFIX'>
    <dhcp>
      <range start='$VM_IP' end='$VM_IP'/>
      <host mac='$VM_MAC' name='$VM_NAME' ip='$VM_IP'/>
    </dhcp>
  </ip>
  <dnsmasq:options>
    <dnsmasq:option value='dhcp-option=option:dns-server,$dns_csv'/>
  </dnsmasq:options>
</network>
NET
virsh net-define "$net_xml"
rm -f "$net_xml"
virsh net-autostart "$NET_NAME"
virsh net-start "$NET_NAME"

# --- Disk -------------------------------------------------------------------
disk="$IMAGE_DIR/$VM_NAME.qcow2"
echo "==> Creating ${VM_DISK_GB}G disk $disk"
qemu-img convert -O qcow2 "$IMAGE_FILE" "$disk"
qemu-img resize "$disk" "${VM_DISK_GB}G"

docker_disk="$IMAGE_DIR/$VM_NAME-docker.qcow2"
echo "==> Creating ${VM_DOCKER_DISK_GB}G Docker data disk $docker_disk"
qemu-img create -q -f qcow2 "$docker_disk" "${VM_DOCKER_DISK_GB}G"

# --- cloud-init seed --------------------------------------------------------
# The seed is attached as a read-only virtio disk, not a CD-ROM: the Ubuntu minimal
# image does not see a SATA CD-ROM, so cloud-init would never find its config.
# With three disks the system disk is marked as the boot disk (boot.order=1);
# otherwise the firmware may try the empty Docker disk first and never boot.
# Console password: lets you log in on `virsh console` if SSH ever fails.
# SSH itself accepts keys only. Stored for root on the host only.
password_file=/root/fishbowl-vm-console-password
console_password="$(openssl rand -base64 15 | tr -d '/+=' | cut -c1-16)"
install -m 0600 /dev/null "$password_file"
printf '%s\n' "$console_password" > "$password_file"
password_hash="$(openssl passwd -6 "$console_password")"

seed_dir="$IMAGE_DIR/$VM_NAME-seed"
rm -rf "$seed_dir"
install -d -m 0700 "$seed_dir"
"$HERE/make-seed.sh" "$seed_dir" "$SSH_PUBKEY" "$password_hash"
seed_iso="$IMAGE_DIR/$VM_NAME-seed.iso"
mv "$seed_dir/seed.iso" "$seed_iso"
chmod 0644 "$seed_iso"

# --- VM ---------------------------------------------------------------------
echo "==> Creating VM $VM_NAME ($VM_VCPUS vCPU, ${VM_MEMORY_MB}MB RAM)"
virt-install \
    --name "$VM_NAME" \
    --memory "$VM_MEMORY_MB" \
    --vcpus "$VM_VCPUS" \
    --cpu host-passthrough \
    --osinfo detect=on,require=off \
    --disk "path=$disk,format=qcow2,bus=virtio,boot.order=1" \
    --disk "path=$seed_iso,device=disk,bus=virtio,format=raw,readonly=on" \
    --disk "path=$docker_disk,format=qcow2,bus=virtio,serial=fishbowl-docker" \
    --network "network=$NET_NAME,model=virtio,mac=$VM_MAC" \
    --import \
    --graphics none \
    --noautoconsole
virsh autostart "$VM_NAME"

cat <<DONE

VM created. It boots, then cloud-init installs Docker (a few minutes).
  1. Wait until it answers:  ping -c1 $VM_IP
  2. Connect:                ssh $VM_USER@$VM_IP
  3. In the VM:              cloud-init status --wait
  4. Check isolation:        see infra/README.md (verify-isolation.sh)

If SSH fails: sudo virsh console $VM_NAME
  user: $VM_USER   password: sudo cat $password_file   (exit with Ctrl+])
DONE
