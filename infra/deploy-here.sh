#!/usr/bin/env bash
# Deploys this clone's current commit to the lab on this same machine: what deploy-vps.sh
# does from another computer, for a server that has the repository itself. Run as root,
# on the server, from a git clone (after control-setup.sh or vps-setup.sh):
#
#   git pull && sudo ./infra/deploy-here.sh [--user NAME] [--skip-checks]
#
#   1. copies the git-tracked files at HEAD to ~NAME/fishbowl (never .git, never .env:
#      the lab's .env stays as it is);
#   2. as that account: adds DOCKER_GID to .env if missing, rebuilds and restarts the
#      lab's containers and the agent image (only the lab's: compose touches nothing else);
#   3. runs the checks: the control-server checks where no agents run here
#      (FISHBOWL_LOCAL_AGENTS=0), the sandbox escape check otherwise.
# Restarting the admin service ends any active run (no agent is left unsupervised), so
# deploy when nothing important is running.
set -euo pipefail

SERVICE_USER=fishbowl
CHECKS=1
while [[ $# -gt 0 ]]; do
    case "$1" in
        --user) SERVICE_USER="${2:?--user needs a name}"; shift ;;
        --skip-checks) CHECKS=0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
[[ $EUID -eq 0 ]] || { echo "Run as root: sudo ./infra/deploy-here.sh" >&2; exit 1; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/.."
home="$(getent passwd "$SERVICE_USER" | cut -d: -f6)" \
    || { echo "No account $SERVICE_USER: run infra/control-setup.sh (or vps-setup.sh) first." >&2; exit 1; }
git_here=(git -c "safe.directory=$PWD")
commit="$("${git_here[@]}" rev-parse --short HEAD)"
if [[ -n "$("${git_here[@]}" status --porcelain --untracked-files=no)" ]]; then
    echo "Note: uncommitted changes in this clone are NOT deployed (deploying commit $commit)."
fi

lab="$home/fishbowl"
install -d -m 755 -o "$SERVICE_USER" -g "$SERVICE_USER" "$lab"
"${git_here[@]}" archive --format=tar HEAD | sudo -u "$SERVICE_USER" tar -x -C "$lab"
echo "$commit" | sudo -u "$SERVICE_USER" tee "$lab/DEPLOYED_COMMIT" >/dev/null
echo "Copied commit $commit to $lab"

sudo -u "$SERVICE_USER" CHECKS="$CHECKS" bash -s "$lab" <<'EOF'
set -euo pipefail
cd "$1"
umask 077
touch .env
grep -q '^DOCKER_GID=' .env || echo "DOCKER_GID=$(getent group docker | cut -d: -f3)" >> .env
if ! grep -q '^FISHBOWL_GATEWAY_THREADS=' .env; then
    awk '/^MemTotal:/ {mb = int($2 / 1024)} END {
        if (mb >= 10000) print "FISHBOWL_ADMIN_MEM=768m\nFISHBOWL_GATEWAY_MEM=768m\nFISHBOWL_GATEWAY_THREADS=250";
        else if (mb >= 5000) print "FISHBOWL_ADMIN_MEM=384m\nFISHBOWL_GATEWAY_MEM=512m\nFISHBOWL_GATEWAY_THREADS=150" }' \
        /proc/meminfo >> .env
fi
# admin, gateway and fleet all declare `build: .` with the same image, so `compose up
# --build` builds it three times in parallel and two builds collide ("image ... already
# exists"). Build it once (the layer cache makes this quick when nothing changed), then
# start the services: compose recreates those whose image changed.
docker build -q -t fishbowl-lab:dev .
docker compose up -d
docker build -q -t fishbowl-agent:dev agent/
if [[ "$CHECKS" == 1 ]]; then
    port="$(grep -E '^FISHBOWL_ADMIN_PORT=' .env | cut -d= -f2)"
    for _ in $(seq 1 30); do curl -fsS -o /dev/null "http://127.0.0.1:${port:-8000}/health" && break; sleep 2; done
    if grep -q '^FISHBOWL_LOCAL_AGENTS=0' .env; then
        docker compose exec -T admin python -m lab.tools.control_check
    else
        docker compose exec -T admin python -m lab.tools.escape_check
    fi
fi
EOF
echo "Deployed $commit."
