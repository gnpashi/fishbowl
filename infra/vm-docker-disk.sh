#!/usr/bin/env bash
# Runs INSIDE the lab VM, as root. Makes per-container disk caps enforceable:
#   1. Docker's data directory on the dedicated XFS disk, mounted with project quotas;
#   2. Docker's classic overlay2 storage driver. Docker 29's default (the containerd
#      snapshotter) accepts --storage-opt size=... but silently ignores it.
# The runner refuses to start agents unless both hold (fail closed), and the escape
# check proves the cap by writing past it.
#
# Used by cloud-init on a new VM, and by add-docker-disk.sh on an existing one.
# Idempotent. WARNING: the first run discards Docker's existing data (images,
# containers, volumes); rebuild with `docker compose up -d --build`.
set -euo pipefail

DEV=/dev/disk/by-id/virtio-fishbowl-docker
MNT=/var/lib/docker
LABEL=fbdocker
DAEMON_JSON=/etc/docker/daemon.json
changed=0

# --- 1. XFS disk with project quotas -----------------------------------------
if findmnt -n -o FSTYPE,OPTIONS "$MNT" 2>/dev/null | grep -q '^xfs .*prjquota'; then
    echo "==> $MNT is already on XFS with project quotas"
else
    for _ in $(seq 1 30); do [[ -b "$DEV" ]] && break; sleep 1; done
    if [[ ! -b "$DEV" ]]; then
        echo "Missing $DEV: the Docker data disk is not attached to this VM." >&2
        exit 1
    fi
    if ! command -v mkfs.xfs >/dev/null; then
        # VMs created before xfsprogs was in cloud-init's package list lack it.
        echo "==> Installing xfsprogs"
        DEBIAN_FRONTEND=noninteractive apt-get install -y -q xfsprogs
    fi
    if ! blkid -o value -s TYPE "$DEV" 2>/dev/null | grep -qx xfs; then
        echo "==> Formatting $DEV as XFS"
        mkfs.xfs -f -L "$LABEL" "$DEV"
    fi
    echo "==> Moving Docker's data to $DEV"
    systemctl stop docker.socket docker.service 2>/dev/null || true
    rm -rf "$MNT"
    mkdir -p "$MNT"
    grep -q "LABEL=$LABEL" /etc/fstab || \
        echo "LABEL=$LABEL $MNT xfs defaults,pquota 0 2" >> /etc/fstab
    mount "$MNT"
    changed=1
fi

# --- 2. overlay2 storage driver ------------------------------------------------
mkdir -p "$(dirname "$DAEMON_JSON")"
if python3 - "$DAEMON_JSON" <<'PY'
import json, os, sys
path = sys.argv[1]
config = json.load(open(path)) if os.path.exists(path) and os.path.getsize(path) else {}
wanted = dict(config)
wanted["storage-driver"] = "overlay2"
wanted.setdefault("features", {})["containerd-snapshotter"] = False
if wanted == config:
    sys.exit(1)  # nothing to change
json.dump(wanted, open(path, "w"), indent=2)
PY
then
    echo "==> Set Docker's storage driver to overlay2 in $DAEMON_JSON"
    changed=1
fi

if [[ $changed -eq 1 ]]; then
    systemctl stop docker.socket docker.service 2>/dev/null || true
    systemctl start docker
fi

# --- verify ------------------------------------------------------------------
driver="$(docker info --format '{{.Driver}}')"
backing="$(docker info --format '{{range .DriverStatus}}{{if eq (index . 0) "Backing Filesystem"}}{{index . 1}}{{end}}{{end}}')"
if [[ "$driver" != "overlay2" || "$backing" != "xfs" ]]; then
    echo "Docker is using '$driver' on '$backing'; expected overlay2 on xfs." >&2
    exit 1
fi
echo "==> Done: Docker uses overlay2 on XFS with project quotas"
