#!/usr/bin/env bash
# Makes the lab UI reachable from your own devices (computer, phone) over Tailscale,
# without an SSH tunnel from each one. Run on the server, from the repo:
#
#   sudo ./infra/ui-remote.sh          # set up (again), HTTPS
#   sudo ./infra/ui-remote.sh --http   # the same over plain HTTP (no certificate needed)
#   sudo ./infra/ui-remote.sh --remove # undo
#
# --http is for a tailnet without HTTPS certificates: traffic between your devices is
# still encrypted by Tailscale (WireGuard); only the browser shows "not secure".
#
# What it does:
#  1. A systemd service on the server keeps an SSH tunnel from 127.0.0.1:$UI_LOCAL_PORT
#     to the Admin API on the VM's loopback (the VM still exposes nothing new).
#  2. `tailscale serve` publishes that port over HTTPS to your tailnet only: devices
#     signed in to your Tailscale account. Never use `tailscale funnel` for this; it
#     would put the Admin API (which can start paid runs) on the internet.
#  3. The VM's .env gets the server's Tailscale name in FISHBOWL_ALLOWED_HOSTS, so the
#     admin service accepts requests under that name, and the admin service restarts.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

UNIT=fishbowl-ui-tunnel.service
UNIT_FILE="/etc/systemd/system/$UNIT"
PORT="${UI_LOCAL_PORT:-8100}"

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo (it installs a systemd service and configures tailscale serve)." >&2
    exit 1
fi
RUN_AS="${SUDO_USER:-}"
if [[ -z "$RUN_AS" || "$RUN_AS" == root ]]; then
    echo "Run with sudo from your normal user: the tunnel uses that user's SSH key to the VM." >&2
    exit 1
fi

# sudo's PATH (secure_path) often lacks where tailscale lives (e.g. /snap/bin).
TAILSCALE="$(command -v tailscale || true)"
for candidate in /usr/bin/tailscale /usr/local/bin/tailscale /snap/bin/tailscale; do
    [[ -n "$TAILSCALE" ]] && break
    [[ -x "$candidate" ]] && TAILSCALE="$candidate"
done
if [[ -z "$TAILSCALE" ]]; then
    TAILSCALE="$(sudo -u "$RUN_AS" bash -lc 'command -v tailscale' || true)"
fi

# A tailscaled started with its own --socket (e.g. a per-user install) is not at the
# default path: read the socket from the running daemon's command line.
SOCKET=""
for pid in $(pgrep -x tailscaled || true); do
    args=()
    mapfile -d '' -t args < "/proc/$pid/cmdline" || true
    for i in "${!args[@]}"; do
        case "${args[$i]}" in
            --socket=*|-socket=*) SOCKET="${args[$i]#*=}" ;;
            --socket|-socket) SOCKET="${args[$((i + 1))]:-}" ;;
        esac
    done
done
ts() {
    if [[ -n "$SOCKET" ]]; then "$TAILSCALE" --socket="$SOCKET" "$@"; else "$TAILSCALE" "$@"; fi
}

if [[ "${1:-}" == "--remove" ]]; then
    [[ -n "$TAILSCALE" ]] && { ts serve --https=443 off || true; ts serve --http=80 off || true; }
    systemctl disable --now "$UNIT" 2>/dev/null || true
    rm -f "$UNIT_FILE"
    systemctl daemon-reload
    echo "Removed: the UI is no longer served over Tailscale (FISHBOWL_ALLOWED_HOSTS in the VM's .env is left as is)."
    exit 0
fi

[[ -n "$TAILSCALE" ]] || { echo "tailscale not found (looked in PATH, /usr/bin, /usr/local/bin, /snap/bin)." >&2; exit 1; }
echo "Using $TAILSCALE${SOCKET:+ (socket $SOCKET)}"
if ! STATUS="$(ts status --json 2>&1)"; then
    echo "Cannot talk to tailscaled: $STATUS" >&2
    echo "Find its socket with: ps -o args= -C tailscaled   (look for --socket)" >&2
    exit 1
fi
DNS_NAME="$(printf '%s' "$STATUS" | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
if [[ -z "$DNS_NAME" ]]; then
    echo "Tailscale has no DNS name for this server: enable MagicDNS in the Tailscale admin console." >&2
    exit 1
fi
echo "Tailscale name: $DNS_NAME"

# 1. The tunnel to the VM.
echo "Checking SSH from $RUN_AS to $VM_USER@$VM_IP..."
sudo -u "$RUN_AS" ssh -o BatchMode=yes -o ConnectTimeout=10 "$VM_USER@$VM_IP" true
cat > "$UNIT_FILE" <<UNIT
[Unit]
Description=Fishbowl: the lab VM's Admin API on 127.0.0.1:$PORT of this server
After=network-online.target libvirtd.service
Wants=network-online.target

[Service]
User=$RUN_AS
ExecStart=/usr/bin/ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -L 127.0.0.1:$PORT:127.0.0.1:8000 $VM_USER@$VM_IP
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null
systemctl restart "$UNIT"

# 2. The VM accepts the Tailscale name, then restarts the admin service.
echo "Allowing $DNS_NAME in the VM's admin service..."
# shellcheck disable=SC2029  # $DNS_NAME is meant to expand here, on the server
sudo -u "$RUN_AS" ssh -o BatchMode=yes "$VM_USER@$VM_IP" \
    "cd ~/fishbowl && umask 077 && touch .env && { grep -v '^FISHBOWL_ALLOWED_HOSTS=' .env || true; echo 'FISHBOWL_ALLOWED_HOSTS=127.0.0.1,localhost,$DNS_NAME'; } > .env.new && mv .env.new .env && docker compose up -d admin"

for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health"; then break; fi
    sleep 2
done
curl -fsS -o /dev/null "http://127.0.0.1:$PORT/health" || {
    echo "The Admin API is not answering on 127.0.0.1:$PORT. See: journalctl -u $UNIT" >&2
    exit 1
}

# 3. Published to the tailnet only.
if [[ "${1:-}" == "--http" ]]; then
    ts serve --https=443 off >/dev/null 2>&1 || true
    ts serve --bg --http=80 "http://127.0.0.1:$PORT"
    URL="http://$DNS_NAME/ui/"
else
    ts serve --http=80 off >/dev/null 2>&1 || true
    ts serve --bg --https=443 "http://127.0.0.1:$PORT"
    URL="https://$DNS_NAME/ui/"
    echo "Getting the HTTPS certificate (the first time can take a minute)..."
    if ! cert_error="$(ts cert --cert-file - --key-file - "$DNS_NAME" 2>&1 >/dev/null)"; then
        echo "No HTTPS certificate: $cert_error" >&2
        if [[ "$cert_error" == *TailscaleVarRoot* ]]; then
            echo "tailscaled has nowhere to keep certificates: it was started without" >&2
            echo "--statedir (e.g. a per-user install with --state=FILE). Restart it with" >&2
            echo "--statedir=<its state directory>, or use: sudo $0 --http" >&2
        else
            echo "Enable HTTPS in the Tailscale admin console (DNS -> HTTPS Certificates)" >&2
            echo "and run this again, or use: sudo $0 --http" >&2
        fi
        exit 1
    fi
fi
echo
echo "The UI is up for your Tailscale devices: $URL"
echo "On a phone: install the Tailscale app and sign in to the same account."
