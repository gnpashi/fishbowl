#!/usr/bin/env bash
# Adds the Docker data disk (XFS with project quotas) to an EXISTING lab VM, then
# sets it up inside the VM. New VMs from create-vm.sh already have it.
#
# Usage: sudo ./add-docker-disk.sh
# Inside the VM this discards Docker's current data (images, containers, the lab
# DB volume). Rebuild afterwards with ./deploy.sh; .env stays.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

# Boot from the system disk explicitly. Without this, adding a disk can change which
# disk the firmware tries first, and the VM would not boot after its next restart.
system_disk="$IMAGE_DIR/$VM_NAME.qcow2"
system_target="$(virsh domblklist "$VM_NAME" | awk -v d="$system_disk" '$2 == d {print $1}')"
if [[ -z "$system_target" ]]; then
    echo "Cannot find the system disk $system_disk in $VM_NAME." >&2
    exit 1
fi
if ! virsh dumpxml --inactive "$VM_NAME" | grep -q "<boot order=.1./>"; then
    echo "==> Marking $system_target ($system_disk) as the boot disk"
    new_xml="$(mktemp)"
    virsh dumpxml --inactive "$VM_NAME" | python3 "$HERE/set-boot-disk.py" "$system_disk" > "$new_xml"
    virsh define "$new_xml"
    rm -f "$new_xml"
fi

disk="$IMAGE_DIR/$VM_NAME-docker.qcow2"
if virsh domblklist "$VM_NAME" --details | grep -q -- "$disk"; then
    echo "==> Docker disk already attached: $disk"
else
    if [[ ! -f "$disk" ]]; then
        echo "==> Creating ${VM_DOCKER_DISK_GB}G Docker disk $disk"
        qemu-img create -q -f qcow2 "$disk" "${VM_DOCKER_DISK_GB}G"
    fi
    echo "==> Attaching it to $VM_NAME"
    virsh attach-disk "$VM_NAME" "$disk" vdz --driver qemu --subdriver qcow2 \
        --targetbus virtio --serial fishbowl-docker --persistent --live
fi

user="${SUDO_USER:-root}"
echo "==> Setting it up inside the VM (as $user -> $VM_USER@$VM_IP)"
sudo -u "$user" scp -q "$HERE/vm-docker-disk.sh" "$VM_USER@$VM_IP:/tmp/vm-docker-disk.sh"
sudo -u "$user" ssh "$VM_USER@$VM_IP" "sudo bash /tmp/vm-docker-disk.sh"

cat <<DONE

Done. Inside the VM, rebuild the lab: cd ~/fishbowl && docker build -q -t fishbowl-lab:dev . && docker compose up -d
DONE
