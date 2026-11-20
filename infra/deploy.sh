#!/usr/bin/env bash
# Deploys the current commit to the lab VM in one go (run on the server, as your normal
# user, after `git pull`):
#   1. copies the repo into the VM (sync-to-vm.sh),
#   2. rebuilds and restarts the lab services and the agent image,
#   3. runs the sandbox escape check (it must end with all checks passing).
# Restarting the admin service ends any active run (by design: no agent is left running
# unsupervised), so deploy when nothing important is running.
#
# Usage: ./infra/deploy.sh [--skip-escape-check]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

"$HERE/sync-to-vm.sh"

check="docker compose exec -T admin python -m lab.tools.escape_check"
if [[ "${1:-}" == "--skip-escape-check" ]]; then
    check="true"
fi
# Build the lab image once, then start the services: they share it, and `compose up
# --build` would build it three times in parallel and collide ("already exists").
# shellcheck disable=SC2029  # $check is meant to expand here, on the server
ssh "$VM_USER@$VM_IP" "cd ~/fishbowl && docker build -q -t fishbowl-lab:dev . && docker compose up -d \
    && docker build -q -t fishbowl-agent:dev agent/ && $check"
echo "Deployed $(cd "$HERE/.." && git rev-parse --short HEAD) to the lab VM."
