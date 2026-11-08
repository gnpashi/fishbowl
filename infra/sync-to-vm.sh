#!/usr/bin/env bash
# Copies the repo into the lab VM (run on the server, as your normal user).
#
# Copies only the files tracked in git at HEAD (git archive): never .git, never .env
# or other local files. Files already in the VM are overwritten; the VM's .env stays.
# The copied commit is written to ~/fishbowl/DEPLOYED_COMMIT in the VM.
#
# Usage: ./infra/sync-to-vm.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=config.env
source "$HERE/config.env"

cd "$HERE/.."
commit="$(git rev-parse --short HEAD)"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    echo "Note: local uncommitted changes are NOT copied (copying commit $commit)."
fi

# shellcheck disable=SC2029  # $commit is meant to expand here, on the server
git archive --format=tar HEAD | ssh "$VM_USER@$VM_IP" \
    "mkdir -p ~/fishbowl && tar -x -C ~/fishbowl && echo $commit > ~/fishbowl/DEPLOYED_COMMIT"
echo "Copied commit $commit to $VM_USER@$VM_IP:~/fishbowl"
