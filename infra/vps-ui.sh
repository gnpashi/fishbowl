#!/usr/bin/env bash
# Makes the lab UI reachable from your own devices (computer, phone) over Tailscale, on a
# VPS set up with vps-setup.sh. Run as root on the VPS, after `tailscale up` and the first
# deploy:
#
#   sudo ./infra/vps-ui.sh           # set up (again), HTTPS
#   sudo ./infra/vps-ui.sh --http    # the same over plain HTTP (no certificate needed)
#   sudo ./infra/vps-ui.sh --remove  # undo
#   (--user NAME if the lab does not run as the account `fishbowl`)
#
# --http is for a tailnet without HTTPS certificates: traffic between your devices is
# still encrypted by Tailscale (WireGuard); only the browser shows "not secure".
#
# What it does: the lab's .env gets the VPS's Tailscale name in FISHBOWL_ALLOWED_HOSTS
# (the admin service accepts requests under that name; it restarts), and
# `tailscale serve` publishes the Admin API (127.0.0.1:8000, never reachable from
# outside) to your tailnet only: devices signed in to your Tailscale account.
# Never use `tailscale funnel` for this: it would put the Admin API, which can start
# paid runs, on the internet.
set -euo pipefail

MODE=https
REMOVE=0
SERVICE_USER=fishbowl
while [[ $# -gt 0 ]]; do
    case "$1" in
        --http) MODE=http ;;
        --remove) REMOVE=1 ;;
        --user) SERVICE_USER="${2:?--user needs a name}"; shift ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

[[ $EUID -eq 0 ]] || { echo "Run as root (sudo ./infra/vps-ui.sh)." >&2; exit 1; }
command -v tailscale >/dev/null || { echo "tailscale is not installed: rerun vps-setup.sh --with-tailscale, then 'tailscale up'." >&2; exit 1; }

if ((REMOVE)); then
    tailscale serve --https=443 off || true
    tailscale serve --http=80 off || true
    echo "Removed: the UI is no longer served over Tailscale (FISHBOWL_ALLOWED_HOSTS in the .env is left as is)."
    exit 0
fi

status="$(tailscale status --json)" || { echo "tailscale is not running or not signed in: run 'tailscale up'." >&2; exit 1; }
dns_name="$(printf '%s' "$status" | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
[[ -n "$dns_name" ]] || { echo "Tailscale has no DNS name for this machine: enable MagicDNS in the Tailscale admin console." >&2; exit 1; }
echo "Tailscale name: $dns_name"

home="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
lab="$home/fishbowl"
[[ -d "$lab" ]] || { echo "$lab does not exist: deploy first (./infra/deploy-vps.sh $SERVICE_USER@this-machine)." >&2; exit 1; }

echo "Allowing $dns_name in the admin service..."
(
    umask 077
    touch "$lab/.env"
    { grep -v '^FISHBOWL_ALLOWED_HOSTS=' "$lab/.env" || true; echo "FISHBOWL_ALLOWED_HOSTS=127.0.0.1,localhost,$dns_name"; } > "$lab/.env.new"
    mv "$lab/.env.new" "$lab/.env"
)
chown "$SERVICE_USER": "$lab/.env"
sudo -u "$SERVICE_USER" bash -c "cd '$lab' && docker compose up -d admin"

for _ in $(seq 1 30); do
    curl -fsS -o /dev/null http://127.0.0.1:8000/health && break
    sleep 2
done
curl -fsS -o /dev/null http://127.0.0.1:8000/health || { echo "The Admin API is not answering on 127.0.0.1:8000 (docker compose logs admin)." >&2; exit 1; }

if [[ "$MODE" == http ]]; then
    tailscale serve --https=443 off >/dev/null 2>&1 || true
    tailscale serve --bg --http=80 http://127.0.0.1:8000
    url="http://$dns_name/ui/"
else
    tailscale serve --http=80 off >/dev/null 2>&1 || true
    tailscale serve --bg --https=443 http://127.0.0.1:8000
    url="https://$dns_name/ui/"
    echo "If the browser reports no certificate: enable HTTPS certificates in the Tailscale admin console (DNS), or rerun with --http."
fi
echo
echo "The lab is at $url (devices signed in to your Tailscale account only)."
