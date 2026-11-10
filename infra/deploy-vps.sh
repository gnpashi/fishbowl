#!/usr/bin/env bash
# Deploys the current commit to a VPS set up with vps-setup.sh (run on your computer or
# the home server, from the repo, after `git pull`):
#   1. copies the git-tracked files at HEAD to ~/fishbowl on the VPS (never .git, never
#      .env or other local files; the VPS's .env stays),
#   2. creates .env with DOCKER_GID if it has none, rebuilds and restarts the lab
#      services and the agent image,
#   3. runs the sandbox escape check (it must end with all checks passing).
# Restarting the admin service ends any active run (by design: no agent is left running
# unsupervised), so deploy when nothing important is running.
#
# Usage: ./infra/deploy-vps.sh [user@]host [--skip-escape-check]
#   (user defaults to what ssh would use: pass fishbowl@host, the account vps-setup.sh made)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${1:-}"
[[ -n "$TARGET" && "$TARGET" != --* ]] || { echo "Usage: $0 [user@]host [--skip-escape-check]" >&2; exit 2; }
check="docker compose exec -T admin python -m lab.tools.escape_check"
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

# shellcheck disable=SC2029  # $check is meant to expand here, on this machine
ssh -o BatchMode=yes "$TARGET" "cd ~/fishbowl \
    && umask 077 && touch .env \
    && { grep -q '^DOCKER_GID=' .env || echo \"DOCKER_GID=\$(getent group docker | cut -d: -f3)\" >> .env; } \
    && docker compose up -d --build \
    && docker build -q -t fishbowl-agent:dev agent/ && $check"
echo "Deployed $commit to $TARGET."
echo "First time on this VPS: run 'sudo ./infra/vps-check.sh' there (as root, from ~$(printf '%s' "${TARGET%%@*}")/fishbowl) to prove the firewall on real traffic."
