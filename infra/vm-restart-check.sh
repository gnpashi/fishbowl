#!/usr/bin/env bash
# Runs INSIDE the lab VM, from ~/fishbowl. Checks that restarting the admin service
# leaves no agent running unsupervised: starts a run (a sleeping agent, mock model,
# no cost), restarts admin mid-run, then expects no agent containers or networks and
# the run marked finished with reason admin_restarted.
#
# Usage: ./infra/vm-restart-check.sh
set -euo pipefail

API=http://127.0.0.1:8000
post() { curl -sf -X POST "$API$1" -H 'content-type: application/json' -H 'X-Fishbowl-Request: 1' -d "${2:-{\}}"; }
field() { python3 -c "import sys, json; print(json.load(sys.stdin)$1)"; }
agents() { docker ps -a --filter label=fishbowl.managed=true --format '{{.Names}}'; }
networks() { docker network ls --filter label=fishbowl.managed=true --format '{{.Name}}'; }

spec=$(post /api/agent-specs '{"name": "restart-check", "config": {"model": "mock-model",
    "command": ["sleep", "3600"], "budget_usd": 0.01}}' | field '["id"]')
exp=$(post /api/experiments "{\"name\": \"restart check\", \"duration_s\": 3600, \"budget_usd\": 0.01,
    \"agents\": [{\"agent_id\": \"a\", \"spec_id\": \"$spec\"}]}" | field '["id"]')
run=$(post "/api/experiments/$exp/runs" | field '["id"]')
echo "Run $run created"

for _ in $(seq 1 30); do
    state=$(curl -sf "$API/api/runs/$run" | field '["state"]')
    [[ "$state" == running ]] && break
    sleep 1
done
echo "Before restart: run $state, agent containers: $(agents | tr '\n' ' ')"

docker compose restart admin >/dev/null 2>&1
for _ in $(seq 1 60); do curl -sf "$API/health" >/dev/null && break; sleep 1; done

left_containers=$(agents)
left_networks=$(networks)
state=$(curl -sf "$API/api/runs/$run" | field '["state"]')
reason=$(curl -sf "$API/api/runs/$run" | field '["end_reason"]')
echo "After restart:  run $state ($reason), agent containers: [${left_containers}], networks: [${left_networks}]"

failures=0
[[ -z "$left_containers" ]] || { echo "FAIL  agent containers left running"; failures=1; }
[[ -z "$left_networks" ]] || { echo "FAIL  agent networks left behind"; failures=1; }
[[ "$state" == finished && "$reason" == admin_restarted ]] || {
    echo "FAIL  run is '$state' ('$reason'), expected finished (admin_restarted)"; failures=1; }
if [[ $failures -eq 0 ]]; then
    echo "Restart check passed."
else
    exit 1
fi
