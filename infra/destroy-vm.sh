#!/usr/bin/env bash
# Removes the Fishbowl lab VM and its disk. The libvirt network and the host
# firewall stay in place. Everything inside the VM (including the lab DB) is lost.
#
# Usage: sudo ./destroy-vm.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

read -r -p "Delete VM $VM_NAME and its disk? Type the VM name to confirm: " answer
if [[ "$answer" != "$VM_NAME" ]]; then
    echo "Cancelled."
    exit 1
fi

virsh destroy "$VM_NAME" 2>/dev/null || true
virsh undefine "$VM_NAME" --remove-all-storage
echo "VM $VM_NAME removed."
