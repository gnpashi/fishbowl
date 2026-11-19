#!/usr/bin/env bash
# Deploys the current commit to a VPS set up with vps-setup.sh (run on your computer or
# the home server, from the repo, after `git pull`):
#   1. copies the git-tracked files at HEAD to ~/fishbowl on the VPS (never .git, never
#      .env or other local files; the VPS's .env stays),
#   2. creates .env with DOCKER_GID if it has none, rebuilds and restarts the lab
#      services and the agent image,
#   3. runs the sandbox escape check (it must end with all checks passing).
# A VPS with 5 GB or more also gets roomier memory limits and more concurrent model calls
# for the admin and gateway services in its .env (once; edit the .env to change them).
# Restarting the admin service ends any active run (by design: no agent is left running
# unsupervised), so deploy when nothing important is running.
#
# Usage: ./infra/deploy-vps.sh [user@]host [--skip-escape-check]
#   (user defaults to what ssh would use: pass fishbowl@host, the account vps-setup.sh made)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${1:-}"
[[ -n "$TARGET" && "$TARGET" != --* ]] || { echo "Usage: $0 [user@]host [--skip-escape-check]" >&2; exit 2; }
# A control server (FISHBOWL_LOCAL_AGENTS=0 in its .env, made by control-setup.sh) runs
# no agents: its own checks run instead (the escape checks run on each cloud worker).
check="if grep -q '^FISHBOWL_LOCAL_AGENTS=0' .env; then docker compose exec -T admin python -m lab.tools.control_check; else docker compose exec -T admin python -m lab.tools.escape_check; fi"
if [[ "${2:-}" == "--skip-escape-check" ]]; then
    check="true"
fi

cd "$HERE/.."
commit="$(git rev-parse --short HEAD)"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    echo "Note: local uncommitted changes are NOT copied (copying commit $commit)."
fi

# shellcheck disable=SC2029  # $commit is meant to expand here, on this machine
git archive --format=tar HEAD | ssh -o BatchMode=yes "$TARGET" \
    "mkdir -p ~/fishbowl && tar -x -C ~/fishbowl && echo $commit > ~/fishbowl/DEPLOYED_COMMIT"
echo "Copied commit $commit to $TARGET:~/fishbowl"

# Build the lab image once, then start the services: they share it, and `compose up
# --build` would build it three times in parallel and collide ("already exists").
# shellcheck disable=SC2029  # $check is meant to expand here, on this machine
ssh -o BatchMode=yes "$TARGET" "cd ~/fishbowl \
    && umask 077 && touch .env \
    && { grep -q '^DOCKER_GID=' .env || echo \"DOCKER_GID=\$(getent group docker | cut -d: -f3)\" >> .env; } \
    && { grep -q '^FISHBOWL_GATEWAY_THREADS=' .env || awk '/^MemTotal:/ {mb = int(\$2 / 1024)} END { \
        if (mb >= 10000) print \"FISHBOWL_ADMIN_MEM=768m\\nFISHBOWL_GATEWAY_MEM=768m\\nFISHBOWL_GATEWAY_THREADS=250\"; \
        else if (mb >= 5000) print \"FISHBOWL_ADMIN_MEM=384m\\nFISHBOWL_GATEWAY_MEM=512m\\nFISHBOWL_GATEWAY_THREADS=150\" }' /proc/meminfo >> .env; } \
    && docker build -q -t fishbowl-lab:dev . && docker compose up -d \
    && docker build -q -t fishbowl-agent:dev agent/ && $check"
echo "Deployed $commit to $TARGET."
echo "First time on this VPS: run 'sudo ./infra/vps-check.sh' there (as root, from ~$(printf '%s' "${TARGET%%@*}")/fishbowl) to prove the firewall on real traffic."
