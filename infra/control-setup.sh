#!/usr/bin/env bash
# Sets up a control server (PLAN.md, stage 11) on a VPS that already runs other things.
# The lab's UI, data and keys live here; every agent runs on a cloud worker that the lab
# creates for its run and deletes afterwards. Run as root, on the VPS:
#
#   sudo ./infra/control-setup.sh --dry-run    # show what it would do, change nothing
#   sudo ./infra/control-setup.sh              # set up (again: it is idempotent)
#
# Options:
#   --admin-port N        the Admin API's port on 127.0.0.1 (default: 8100; 8000 is often taken)
#   --user NAME           the account that runs the lab (default: fishbowl)
#   --max-workers N       ceilings, the highest values the UI may set (defaults: 2,
#   --max-price-hourly X    $0.50/h for one worker, 12 h, $5 per experiment, $30 a month)
#   --max-hours N
#   --max-usd-per-experiment X
#   --max-usd-per-month X
#   --control-ip ADDR     this machine's public IPv4 (default: found from its routes)
#
# What it changes, and what it does not:
#   - creates the account that runs the lab (in the docker group, to run compose);
#   - writes the lab's .env: the port, FISHBOWL_LOCAL_AGENTS=0, the public address
#     workers accept connections from, the ceilings, and COMPOSE_FILE with the control
#     overlay (docker-compose.control.yml: the admin gets a read-only Docker proxy, never
#     the socket);
#   - nothing else. Docker's data, /etc/docker/daemon.json, the firewall and the running
#     containers stay exactly as they are. No port is opened: the Admin API is on
#     127.0.0.1 only (published to your tailnet with vps-ui.sh), and the control server
#     only connects out (to the cloud provider's API and to its workers).
set -euo pipefail

DRY=0
ADMIN_PORT=8100
SERVICE_USER=fishbowl
CONTROL_IP=""
MAX_WORKERS=2
MAX_PRICE=0.5
MAX_HOURS=12
MAX_EXP=5
MAX_MONTH=30

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'; }
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --admin-port) ADMIN_PORT="${2:?}"; shift ;;
        --user) SERVICE_USER="${2:?}"; shift ;;
        --control-ip) CONTROL_IP="${2:?}"; shift ;;
        --max-workers) MAX_WORKERS="${2:?}"; shift ;;
        --max-price-hourly) MAX_PRICE="${2:?}"; shift ;;
        --max-hours) MAX_HOURS="${2:?}"; shift ;;
        --max-usd-per-experiment) MAX_EXP="${2:?}"; shift ;;
        --max-usd-per-month) MAX_MONTH="${2:?}"; shift ;;
        -h | --help) usage; exit 0 ;;
        *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
run() { if ((DRY)); then printf '+ %s\n' "$*"; else "$@"; fi; }
((DRY)) || [[ $EUID -eq 0 ]] || die "run as root (sudo), or with --dry-run to only look."

if ! [[ "$ADMIN_PORT" =~ ^[0-9]+$ ]] || ((ADMIN_PORT < 1024 || ADMIN_PORT > 65535)); then
    die "--admin-port: 1024-65535"
fi
for v in "$MAX_WORKERS" "$MAX_PRICE" "$MAX_HOURS" "$MAX_EXP" "$MAX_MONTH"; do
    [[ "$v" =~ ^[0-9]+(\.[0-9]+)?$ ]] || die "ceilings are numbers, not '$v'"
done

# --- the machine ---------------------------------------------------------------------
say "Checking the machine"
. /etc/os-release
[[ "${ID:-}" == ubuntu ]] || echo "WARNING: tested on Ubuntu 24.04; this is ${PRETTY_NAME:-unknown}" >&2
if ! command -v docker >/dev/null; then
    say "Docker is not installed: installing Ubuntu's docker.io and docker-compose-v2"
    run apt-get update -q
    run apt-get install -y -q docker.io docker-compose-v2
elif ! docker compose version >/dev/null 2>&1; then
    die "Docker is here but 'docker compose' (v2) is not: install the compose plugin for your Docker."
fi
compose_version="$(docker compose version --short 2>/dev/null || echo 0)"
if ! python3 -c 'import sys; v = [int(x) for x in sys.argv[1].lstrip("v").split(".")[:2]]; sys.exit(v < [2, 24])' "$compose_version"; then
    die "Docker Compose 2.24 or newer is needed (for the control overlay's !override); this is $compose_version."
fi
if ss -ltnH "( sport = :$ADMIN_PORT )" 2>/dev/null | grep -q .; then
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx fishbowl-admin; then
        die "port $ADMIN_PORT is in use by something else: choose another with --admin-port."
    fi
fi
say "Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '?'), $(docker ps -q 2>/dev/null | wc -l) container(s) running: left as they are"

if [[ -z "$CONTROL_IP" ]]; then
    CONTROL_IP="$(ip -o -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')"
fi
python3 - "$CONTROL_IP" <<'PY' || die "the control address '$CONTROL_IP' is not a public IPv4: pass --control-ip"
import ipaddress, sys
ip = ipaddress.IPv4Address(sys.argv[1])
sys.exit(0 if ip.is_global else 1)
PY
say "Public address (workers accept connections from it only): $CONTROL_IP"

# --- the account -------------------------------------------------------------------------
if id "$SERVICE_USER" >/dev/null 2>&1; then
    say "Account $SERVICE_USER exists"
else
    say "Creating the account $SERVICE_USER"
    run useradd --create-home --shell /bin/bash "$SERVICE_USER"
fi
run usermod -aG docker "$SERVICE_USER"
home="$(getent passwd "$SERVICE_USER" | cut -d: -f6 || echo "/home/$SERVICE_USER")"
keys_from="/root/.ssh/authorized_keys"
if [[ -n "${SUDO_USER:-}" && -f "$(getent passwd "$SUDO_USER" | cut -d: -f6)/.ssh/authorized_keys" ]]; then
    keys_from="$(getent passwd "$SUDO_USER" | cut -d: -f6)/.ssh/authorized_keys"
fi
if [[ -f "$keys_from" && ! -f "$home/.ssh/authorized_keys" ]]; then
    say "Copying $keys_from to $SERVICE_USER (to deploy as that account)"
    run install -d -m 700 -o "$SERVICE_USER" -g "$SERVICE_USER" "$home/.ssh"
    run install -m 600 -o "$SERVICE_USER" -g "$SERVICE_USER" "$keys_from" "$home/.ssh/authorized_keys"
fi

# --- the lab's .env ----------------------------------------------------------------------
lab="$home/fishbowl"
say "Writing $lab/.env (other lines in it are kept)"
gid="$(getent group docker | cut -d: -f3)"
settings=(
    "COMPOSE_FILE=docker-compose.yml:docker-compose.control.yml"
    "DOCKER_GID=$gid"
    "FISHBOWL_ADMIN_PORT=$ADMIN_PORT"
    "FISHBOWL_LOCAL_AGENTS=0"
    "FISHBOWL_CONTROL_IP=$CONTROL_IP"
    "FISHBOWL_FLEET_MAX_WORKERS=$MAX_WORKERS"
    "FISHBOWL_FLEET_MAX_PRICE_HOURLY=$MAX_PRICE"
    "FISHBOWL_FLEET_MAX_HOURS=$MAX_HOURS"
    "FISHBOWL_FLEET_MAX_USD_PER_EXPERIMENT=$MAX_EXP"
    "FISHBOWL_FLEET_MAX_USD_PER_MONTH=$MAX_MONTH"
)
if ((DRY)); then
    printf '+ in %s/.env:\n' "$lab"
    printf '    %s\n' "${settings[@]}"
else
    install -d -m 755 -o "$SERVICE_USER" -g "$SERVICE_USER" "$lab"
    touch "$lab/.env"
    tmp="$(mktemp)"
    names="$(printf '%s\n' "${settings[@]}" | cut -d= -f1 | paste -sd'|')"
    grep -Ev "^($names)=" "$lab/.env" > "$tmp" || true
    printf '%s\n' "${settings[@]}" >> "$tmp"
    install -m 600 -o "$SERVICE_USER" -g "$SERVICE_USER" "$tmp" "$lab/.env"
    rm -f "$tmp"
fi

((DRY)) && { say "Dry run: nothing was changed."; exit 0; }
cat <<EOF

Done. Nothing else on this machine was changed. Next:
  1. Deploy, from a clone of the repository on this machine:
       sudo ./infra/deploy-here.sh
     (or from another computer that has it: ./infra/deploy-vps.sh $SERVICE_USER@<this machine>)
     It builds and starts the lab and runs the control-server checks.
  2. On this machine, publish the UI to your tailnet (not the internet), on its own port
     so an existing 'tailscale serve' setup is kept:
       sudo $lab/infra/vps-ui.sh --admin-port $ADMIN_PORT --https-port 8443
  3. In the UI: Settings -> Workers: paste a DigitalOcean token (scoped to droplets,
     firewalls and tags), check the limits; Settings -> model keys as before.
EOF
