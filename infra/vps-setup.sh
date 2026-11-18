#!/usr/bin/env bash
# Sets up a fresh VPS to run the lab directly, with no VM (run as root, on the VPS).
# For a dedicated machine only: nothing else of yours should live on it. The home setup
# (host-setup.sh, create-vm.sh) puts the lab in a VM so that an escape from a container
# cannot reach the home network; a VPS has no home network, so Docker runs on the
# machine itself and the VPS is what you would lose.
#
#   sudo ./infra/vps-setup.sh                  # set up (again: it is idempotent)
#   sudo ./infra/vps-setup.sh --dry-run        # show what it would do, change nothing
#
# Options:
#   --docker-disk-gb N   size of the Docker disk (default: 60% of the free space, at most 400)
#   --swap-gb N          add a swap file of N GB (default: none)
#   --pool-base CIDR     address range for Docker's networks (default: a free /12 in 10.x)
#   --user NAME          the account that runs the lab (default: fishbowl)
#   --with-tailscale     install Tailscale with its official script (then: tailscale up)
#   --allow-tcp PORTS    keep these TCP ports open inbound, e.g. 80,443 (services of the
#                        VPS's own; without it the firewall closes everything but SSH)
#   --allow-udp PORTS    the same for UDP ports
#   --skip-firewall      do not install the firewall (not recommended)
#   --skip-network-test  do not create 120 test networks to prove the address pool
#   --yes                do not ask (also for the firewall's confirmation: see below)
#
# What it does:
#   1. checks the machine (a real VM, not a container; XFS and loop devices available);
#   2. installs Docker and the tools, and creates the account that runs the lab;
#   3. puts Docker's data on an XFS file system with project quotas (a file mounted as a
#      loop device: a VPS has one disk), with the overlay2 driver: per-agent disk caps;
#   4. gives Docker a large pool of small networks (every agent has a network of its
#      own; the default pool runs out at about 30 agents);
#   5. installs the firewall (vps-nftables.conf): inbound only SSH and Tailscale;
#      containers cannot reach the provider's private network, the cloud metadata
#      address, the tailnet, or the VPS itself. It is applied with a safety net: unless
#      you confirm from a SECOND ssh session within 2 minutes, it is removed again;
#   6. proves the result: Docker's driver and file system, and 120 networks created.
#
# Docker's old data (if any, on the first run) is moved aside, not deleted.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DRY=0
YES=0
DOCKER_DISK_GB=""
SWAP_GB=0
POOL_BASE=""
SERVICE_USER=fishbowl
WITH_TAILSCALE=0
SKIP_FIREWALL=0
SKIP_NETWORK_TEST=0
ALLOW_TCP=""
ALLOW_UDP=""

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --yes) YES=1 ;;
        --docker-disk-gb) DOCKER_DISK_GB="${2:?--docker-disk-gb needs a number}"; shift ;;
        --swap-gb) SWAP_GB="${2:?--swap-gb needs a number}"; shift ;;
        --pool-base) POOL_BASE="${2:?--pool-base needs a CIDR}"; shift ;;
        --user) SERVICE_USER="${2:?--user needs a name}"; shift ;;
        --with-tailscale) WITH_TAILSCALE=1 ;;
        --allow-tcp) ALLOW_TCP="${2:?--allow-tcp needs ports, e.g. 80,443}"; shift ;;
        --allow-udp) ALLOW_UDP="${2:?--allow-udp needs ports}"; shift ;;
        --skip-firewall) SKIP_FIREWALL=1 ;;
        --skip-network-test) SKIP_NETWORK_TEST=1 ;;
        -h | --help) usage; exit 0 ;;
        *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

say() { printf '==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
# Run a command, or only show it with --dry-run.
run() { if ((DRY)); then printf '+ %s\n' "$*"; else "$@"; fi; }
# Write stdin to a file (mode $2), or only show it with --dry-run.
write_file() {
    local path="$1" mode="${2:-644}"
    if ((DRY)); then
        printf '+ write %s (mode %s):\n' "$path" "$mode"
        sed 's/^/    /'
    else
        install -d "$(dirname "$path")"
        cat > "$path.new"
        chmod "$mode" "$path.new"
        mv "$path.new" "$path"
    fi
}
confirm() { # question: always yes with --yes; no without a terminal
    ((YES)) && return 0
    local answer=""
    read -r -p "$1 [yes/NO] " answer || return 1
    [[ "$answer" == yes ]]
}

if ((!DRY)) && [[ $EUID -ne 0 ]]; then
    die "run as root (sudo ./infra/vps-setup.sh), or with --dry-run to only look."
fi

# --- 1. the machine -----------------------------------------------------------------
say "Checking the machine"
. /etc/os-release
if [[ "${ID:-}" != ubuntu || "${VERSION_ID:-}" != 24.04 ]]; then
    warn "tested on Ubuntu 24.04 (the VM image uses it); this is ${PRETTY_NAME:-unknown}. Continuing only if Docker and Compose install from its own packages."
fi
virt="$(systemd-detect-virt 2>/dev/null || true)"
case "$virt" in
    lxc | openvz | docker | podman | systemd-nspawn | wsl | proot)
        message="this is a container ($virt), not a virtual machine: Docker cannot give agents the isolation and the disk quotas the lab needs. Choose a KVM VPS."
        if ((DRY)); then warn "$message (a dry run goes on)"; else die "$message"; fi ;;
esac
mem_gb=$(awk '/^MemTotal:/ {printf "%d", $2 / 1048576 + 0.5}' /proc/meminfo)
cpus="$(nproc)"
say "Virtualization: ${virt:-unknown}; $cpus CPU(s), ${mem_gb} GB RAM"
if ((mem_gb < 3)); then
    warn "under 3 GB of RAM: only a few agents at once (each container can use up to 384 MB)."
elif ((mem_gb < 12)); then
    echo "    (guide, not measured: about 30 agents at once in 6 GB, 100 in 12 GB)"
fi
grep -qw xfs /proc/filesystems || { ((DRY)) || modprobe xfs 2>/dev/null || true; }
if ! grep -qw xfs /proc/filesystems && ((!DRY)); then
    die "the kernel has no XFS support: per-agent disk quotas need it."
fi

# --- 2. packages and the account ----------------------------------------------------
say "Installing Docker and tools"
export DEBIAN_FRONTEND=noninteractive
run apt-get update -q
if ((!DRY)) && ! apt-cache policy docker-compose-v2 | grep -q 'Candidate: [0-9]'; then
    die "docker-compose-v2 is not available from this system's packages: use Ubuntu 24.04."
fi
run apt-get install -y -q ca-certificates curl git nftables xfsprogs iproute2 python3 docker.io docker-compose-v2

if id "$SERVICE_USER" >/dev/null 2>&1; then
    say "Account $SERVICE_USER exists"
else
    say "Creating the account $SERVICE_USER (it runs the lab)"
    run useradd --create-home --shell /bin/bash "$SERVICE_USER"
fi
run usermod -aG docker "$SERVICE_USER"
home="$(getent passwd "$SERVICE_USER" | cut -d: -f6 || true)"
home="${home:-/home/$SERVICE_USER}"
if [[ -f /root/.ssh/authorized_keys && ! -f "$home/.ssh/authorized_keys" ]]; then
    say "Copying root's SSH keys to $SERVICE_USER (to deploy as that account)"
    run install -d -m 700 -o "$SERVICE_USER" -g "$SERVICE_USER" "$home/.ssh"
    run install -m 600 -o "$SERVICE_USER" -g "$SERVICE_USER" /root/.ssh/authorized_keys "$home/.ssh/authorized_keys"
fi

# --- 3. Docker's data on XFS with project quotas -------------------------------------
MNT=/var/lib/docker
IMG=/var/lib/fishbowl/docker.img
if findmnt -n -o FSTYPE,OPTIONS "$MNT" 2>/dev/null | grep -Eq '^xfs .*(prjquota|pquota)'; then
    say "$MNT is already on XFS with project quotas"
else
    if [[ -z "$DOCKER_DISK_GB" ]]; then
        free_gb=$(df -BG --output=avail /var/lib | tail -1 | tr -dc '0-9')
        DOCKER_DISK_GB=$((free_gb * 60 / 100))
        ((DOCKER_DISK_GB > 400)) && DOCKER_DISK_GB=400
    fi
    ((DOCKER_DISK_GB >= 20)) || die "a Docker disk of ${DOCKER_DISK_GB} GB is too small: free more space or pass --docker-disk-gb."
    if ((!DRY)); then
        modprobe loop 2>/dev/null || true
        losetup -f >/dev/null 2>&1 || die "no loop devices on this machine: the Docker disk (an XFS file) needs one."
    fi
    say "Creating the Docker disk: ${DOCKER_DISK_GB} GB, XFS with project quotas, at $IMG"
    run install -d -m 700 "$(dirname "$IMG")"
    if [[ ! -e "$IMG" ]]; then
        run fallocate -l "${DOCKER_DISK_GB}G" "$IMG"
        run mkfs.xfs -q -f -L fbdocker "$IMG"
    fi
    run systemctl stop docker.socket docker.service
    if [[ -d "$MNT" ]] && [[ -n "$(ls -A "$MNT" 2>/dev/null)" ]]; then
        aside="$MNT.before-fishbowl-$(date +%Y%m%d%H%M%S)"
        say "Moving Docker's existing data to $aside (delete it when you do not need it)"
        run mv "$MNT" "$aside"
    fi
    run install -d -m 710 "$MNT"
    grep -qs "^$IMG " /etc/fstab || echo "$IMG $MNT xfs loop,defaults,pquota,nofail 0 0" | run tee -a /etc/fstab >/dev/null
    run mount "$MNT"
    if ((!DRY)) && ! findmnt -n -o FSTYPE,OPTIONS "$MNT" | grep -Eq '^xfs .*(prjquota|pquota)'; then
        die "$MNT is mounted, but not as XFS with project quotas: see 'findmnt $MNT' and 'dmesg | tail'."
    fi
fi

# --- 4. Docker: overlay2 and a big pool of small networks -----------------------------
say "Configuring Docker (overlay2, networks for 100+ agents)"
DAEMON_JSON="${FISHBOWL_DAEMON_JSON:-/etc/docker/daemon.json}"  # (the override is for tests)
daemon_new="$(python3 - "$DAEMON_JSON" "$POOL_BASE" <<'PY'
import ipaddress, json, os, subprocess, sys

path, wanted_base = sys.argv[1], sys.argv[2]
config = json.load(open(path)) if os.path.exists(path) and os.path.getsize(path) else {}
new = dict(config)
new["storage-driver"] = "overlay2"
new.setdefault("features", {})["containerd-snapshotter"] = False
if "default-address-pools" not in new:
    used = []
    for args in (["ip", "-j", "route"], ["ip", "-j", "addr"]):
        try:
            for item in json.loads(subprocess.run(args, capture_output=True, text=True).stdout):
                if "dst" in item and item["dst"] != "default":
                    used.append(ipaddress.ip_network(item["dst"], strict=False))
                for a in item.get("addr_info", []):
                    if a.get("family") == "inet":
                        used.append(ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False))
        except (ValueError, KeyError, OSError):
            pass
    candidates = [wanted_base] if wanted_base else ["10.96.0.0/12", "10.208.0.0/12", "172.24.0.0/13"]
    for base in candidates:
        net = ipaddress.ip_network(base)
        if not any(net.overlaps(u) for u in used):
            new["default-address-pools"] = [{"base": base, "size": 28}]
            break
    else:
        print("NO-FREE-POOL", file=sys.stderr)
        sys.exit(3)
json.dump(new, sys.stdout, indent=2)
PY
)" || die "no free address range for Docker's networks: pass --pool-base with one that is unused."
if [[ "$(printf '%s' "$daemon_new" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), sort_keys=True))')" != \
      "$([[ -s "$DAEMON_JSON" ]] && python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1])), sort_keys=True))' "$DAEMON_JSON" || echo '{}')" ]]; then
    printf '%s\n' "$daemon_new" | write_file "$DAEMON_JSON" 644
    docker_changed=1
else
    say "$DAEMON_JSON already as wanted"
    docker_changed=0
fi

# --- optional: swap -----------------------------------------------------------------
if ((SWAP_GB > 0)) && ! swapon --show=NAME --noheadings | grep -q '^/var/lib/fishbowl/swapfile'; then
    say "Adding a ${SWAP_GB} GB swap file"
    run fallocate -l "${SWAP_GB}G" /var/lib/fishbowl/swapfile
    run chmod 600 /var/lib/fishbowl/swapfile
    run mkswap -q /var/lib/fishbowl/swapfile
    run swapon /var/lib/fishbowl/swapfile
    grep -qs '^/var/lib/fishbowl/swapfile ' /etc/fstab || echo '/var/lib/fishbowl/swapfile none swap sw 0 0' | run tee -a /etc/fstab >/dev/null
fi

# --- optional: Tailscale --------------------------------------------------------------
if ((WITH_TAILSCALE)) && ! command -v tailscale >/dev/null; then
    say "Installing Tailscale (its official install script)"
    if ((DRY)); then echo "+ curl -fsSL https://tailscale.com/install.sh | sh"; else curl -fsSL https://tailscale.com/install.sh | sh; fi
fi

# --- 5. the firewall ------------------------------------------------------------------
if ((SKIP_FIREWALL)); then
    warn "no firewall installed: containers could reach the provider's private network and the metadata service."
else
    wan_if="$(ip -o route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}' || true)"
    if [[ -z "$wan_if" ]]; then
        ((DRY)) || die "cannot tell which network interface faces the internet (ip route get 1.1.1.1)."
        warn "no route to the internet here; a dry run goes on with eth0"
        wan_if=eth0
    fi
    ssh_port="$( (sshd -T 2>/dev/null || true) | awk '/^port / {print $2; exit}' || true)"
    ssh_port="${ssh_port:-22}"
    extra="# (none)"
    for spec in "tcp:$ALLOW_TCP" "udp:$ALLOW_UDP"; do
        proto="${spec%%:*}" ports="${spec#*:}"
        [[ -z "$ports" ]] && continue
        [[ "$ports" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]] || die "--allow-$proto: ports like 80,443 or 8000-8010, not '$ports'."
        if [[ "$extra" == "# (none)" ]]; then extra=""; else extra+="; "; fi
        extra+="$proto dport { ${ports//,/, } } accept"
    done
    say "Firewall: internet interface $wan_if, SSH port $ssh_port, also open: ${extra}"
    if ((DRY)); then
        echo "+ sed -e s/@WAN_IF@/$wan_if/ -e s/@SSH_PORT@/$ssh_port/ -e 's/@EXTRA_INPUT@/$extra/' $HERE/vps-nftables.conf > /etc/fishbowl/vps-nftables.conf"
        echo "+ nft -c -f /etc/fishbowl/vps-nftables.conf"
        echo "+ install $HERE/fishbowl-vps-firewall.service /etc/systemd/system/"
        echo "+ nft -f /etc/fishbowl/vps-nftables.conf, then systemd-run --on-active=120 nft delete table inet fishbowl_vps (the safety net)"
        echo "+ ask for confirmation from a second ssh session; then systemctl enable --now fishbowl-vps-firewall"
    else
        install -d -m 755 /etc/fishbowl
        sed -e "s/@WAN_IF@/$wan_if/" -e "s/@SSH_PORT@/$ssh_port/" -e "s/@EXTRA_INPUT@/$extra/" \
            "$HERE/vps-nftables.conf" > /etc/fishbowl/vps-nftables.conf
        nft -c -f /etc/fishbowl/vps-nftables.conf
        install -m 644 "$HERE/fishbowl-vps-firewall.service" /etc/systemd/system/fishbowl-vps-firewall.service
        systemctl daemon-reload
        systemctl stop fishbowl-fw-revert.timer 2>/dev/null || true
        nft -f /etc/fishbowl/vps-nftables.conf
        systemd-run --quiet --unit=fishbowl-fw-revert --on-active=120 --collect \
            /usr/sbin/nft delete table inet fishbowl_vps
        echo
        echo "The firewall is ON, and will be removed again in 2 minutes unless you confirm."
        echo "Open a SECOND ssh session to this machine now. If it connects, answer yes here."
        if confirm "Did the second ssh session connect?"; then
            systemctl stop fishbowl-fw-revert.timer
            systemctl enable --now fishbowl-vps-firewall.service
            say "Firewall confirmed and enabled at boot"
        else
            warn "not confirmed: the firewall is removed in 2 minutes (or now: systemctl stop fishbowl-fw-revert.timer keeps it until reboot). Run this script again when ready."
            exit 1
        fi
    fi
fi

# --- 6. Docker up, and the proof ---------------------------------------------------------
say "Starting Docker"
if ((docker_changed)); then run systemctl stop docker.socket docker.service; fi
run systemctl enable --now docker
((DRY)) && { say "Dry run: nothing was changed."; exit 0; }

driver="$(docker info --format '{{.Driver}}')"
backing="$(docker info --format '{{range .DriverStatus}}{{if eq (index . 0) "Backing Filesystem"}}{{index . 1}}{{end}}{{end}}')"
if [[ "$driver" != overlay2 || "$backing" != xfs ]]; then
    die "Docker is using '$driver' on '$backing'; expected overlay2 on xfs."
fi
say "Docker uses overlay2 on XFS with project quotas"

if ((SKIP_NETWORK_TEST)); then
    warn "skipped the address-pool test"
else
    say "Creating 120 test networks (the default pool stops at about 30)"
    made=0
    for i in $(seq 1 120); do
        if docker network create --driver bridge --internal \
            --opt com.docker.network.bridge.inhibit_ipv4=true "fbpool-test-$i" >/dev/null 2>&1; then
            made=$((made + 1))
        fi
    done
    docker network ls --format '{{.Name}}' | grep '^fbpool-test-' | xargs -r docker network rm >/dev/null
    ((made == 120)) || die "only $made of 120 test networks could be created: check default-address-pools in $DAEMON_JSON."
    say "120 networks created and removed: the address pool is large enough"
fi

cat <<EOF

Done. Next:
  1. From your computer or the home server (the repo checked out there):
       ./infra/deploy-vps.sh $SERVICE_USER@<this machine's address>
  2. To open the UI from your own devices over Tailscale (if not installed:
     rerun with --with-tailscale):
       tailscale up            # once, follow the link
       sudo ./infra/vps-ui.sh  # from the repo copy on this machine (after the first deploy)
  3. Set the model keys in the UI (Settings). Never expose port 8000 to the internet.
EOF
