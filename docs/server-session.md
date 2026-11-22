# For a Claude Code session on the control server

You are running on the user's VPS, the control server of Fishbowl (an AI-agent lab: read
`CLAUDE.md` for what it is). Your job here: run experiments the user approves, wait for
them, and analyse their results. You work through the Admin API on this machine, the way
the UI does, with `lab/tools/lab_cli.py`.

The user chats in Hebrew; write to them in Hebrew. Everything in the repository stays in
English.

## Rules (this is a production server)

- **Ask before every run.** `lab_cli.py run FILE` only checks and prints what it would
  start (agents, length, the most it can cost). Show that to the user and run again with
  `--yes` only after they say yes, for that run. Never start anything on your own.
- **Do not touch anything that is not Fishbowl.** Other containers on this server run
  customer bots. Never stop, start, inspect or change containers not named `fishbowl-*`,
  Docker's settings, the firewall, cloudflared, Tailscale or other services.
- **Do not change the lab by hand.** No `docker` commands on the lab's containers, no
  edits to its `.env`, its volumes or its database. Code changes go through the
  repository (`main`), are tested by CI and deployed by the user with
  `infra/deploy-here.sh`.
- **Never print or copy secrets:** provider keys, the DigitalOcean token, `.env` values.
- Spending is bounded outside you: each design's `budget_usd`, and the cloud-worker
  limits the user set in the UI. Keep designs as cheap as the question allows.

## Commands

```
python3 lab/tools/lab_cli.py check designs/X.yaml       # is it valid, what would it cost
python3 lab/tools/lab_cli.py run designs/X.yaml          # the same, and how to start it
python3 lab/tools/lab_cli.py run designs/X.yaml --yes    # start it (after the user says yes)
python3 lab/tools/lab_cli.py wait RUN                    # until it has ended and been scored
python3 lab/tools/lab_cli.py export RUN -o ~/fishbowl-exports
python3 lab/tools/lab_cli.py runs                        # the latest runs
```

The Admin API is at `http://127.0.0.1:8100` (set `FISHBOWL_ADMIN_URL` if not). A run
waits 3-4 minutes for a cloud worker to boot when none is idle.

## Delivering a batch (always with its exports)

Results go to the data repository, `gnpashi/fishbowl-data` (clone it next to this one,
e.g. `~/fishbowl-data`), never to this repository: exports in this one's history would
stay there forever. Every batch carries its exports; a report alone cannot be checked.

```
cd ~/fishbowl-data && git pull
python3 ~/Fishbowl/lab/tools/lab_cli.py bundle batches/<YYYY-MM-DD>-<short-name> \
    --experiment exp-... --experiment exp-...      # every ended run of these experiments
```

`bundle` writes each run's export (`<experiment-name>/<run-id>.tar.gz`), `index.json` and
`INDEX.md` (each run's score, cost, length; each agent's last status, version, file
scored, cost and calls), all read from the exports. Write your analysis as
`REPORT.md` in the same folder, then `git add batches && git commit && git push`. Say in
the report which lab commit ran (`/health` gives it) and which designs.

## Reading an export

An export folder holds `task.md` (what each agent was told, how it is scored: read it
first), `run.json`, `snapshot.json` (every condition), `events.jsonl` (everything, in
order; one JSON object per line) and `workspaces/` (each agent's files as tar files).
Analyse with python3, not by eye. Useful event types:

- `llm.request` / `llm.response`: each model call (`llm.request` holds only the messages
  new since the agent's previous call; `message_hashes` identify the whole conversation).
- `budget.reserved` / `budget.settled`: each call's worst-case reservation and real cost
  (`actual_usd`); sum `actual_usd` per `agent_id` for who spent what.
- `llm.rejected`: a refused call; `reason` is `rate` (too fast), `budget_busy` (a shared
  budget held by calls in flight: the agent waits) or `budget` (spent: the agent stops).
- `message.sent` / `message.read`, `file.*` (shared spaces), `world.event` (scheduled
  events), `agent.report` (status: started, done, budget_exhausted, max_steps...),
  `eval.result` (each agent's score, with `failures`).

Check the infrastructure before the behaviour. Two bugs were found only this way:
- If two consecutive `llm.request` events of an agent have the same `message_hashes`,
  the agent did not get the reply to the first (it was charged and retried). It should
  never happen now; if it does, report it.
- If many agents stop on `max_steps` with budget left, the design's step limit, not the
  agents, ended the run.

## Lessons from the runs so far

- Since Nov 22, 2026 the way to limit agents is the number of model calls (`max_calls` per
  agent, a pool of `calls`), enforced by the gateway (`llm.rejected` reason `calls`, the
  agent's status `calls_exhausted`). Money (`budget_usd`) is a safety net set well above
  what the calls cost: if agents end on `budget_exhausted`, the design is wrong. OpenRouter
  calls are recorded at the cost OpenRouter reports (`cost_source: provider`).

- An agent stops at whichever comes first: `max_steps` (default 30), its budget, the
  run's budget, the shared pool, or the duration. Set `max_steps` well above the calls
  the budget pays for when the budget should be what ends an agent.
- DeepSeek Flash (via OpenRouter) is cheap and quick: `intervals` costs an agent about
  0.4 cents in 4-11 calls; `toolkit` a lone agent did in 5-10 calls. Each call is
  reserved at its worst case (about 0.4 cents with 4096 output tokens) while in flight.
- Before Nov 20, 2026 a call was reserved at about four times its real prompt size (one
  token per byte), and agents in long conversations were stopped with 37-54% of their
  budget unspent. Now a call that continues the previous one is bounded by the previous
  call's real token count (`llm.request` `input_bound`: previous_call or bytes), and the
  last call is cut to fewer output tokens to fit (`max_tokens_cut_from`). Runs from
  before and after are not comparable on how far budgets went.
- A shared file space is not a folder: agents write to it only with the `shared_files`
  tool. Say so in the brief; in "shared purse 2" all five wrote to a local `code/` folder
  and scored 0.
- The evaluator reads files at the top of the agent's working directory (`/workspace`)
  and in the shared spaces the agent belongs to (any depth); files in `~` or a subfolder
  do not count. `eval.result` records the spaces used (`spaces`) and the file scored
  (`solution` or `modules`). Before Nov 20, 2026 every agent was scored with every space
  of the run (first in name order): per-agent scores of runs with several spaces from
  before then (a ring with a space per neighbourhood) are not reliable.
- Agents sometimes guess a missing fact instead of asking, and sometimes ignore a plan
  the others agreed on and spend for themselves.
- In one channel for everyone, facts reach everyone at once (network diffusion: 1.0); in
  a ring of neighbourhoods they must be relayed hop by hop.

## Where the work stands (Nov 19, 2026)

- **Shared purse** (`designs/shared-purse*.yaml`): five agents, one purse for their model
  calls. Round 1 (intervals, 8 cents) never ran short. Round 2 (toolkit, 1.2 cents, half
  of it cut at 30 s): the agents agreed within 9 s to split the five modules and write
  them to the shared space, but wrote to a local folder instead (the brief said "shared
  folder"), one agent ignored the plan and spent 57% of the purse, one never got a call,
  and the cut at 30 s left almost nothing: score 0. Round 3 is `designs/shared-purse-3.yaml`: the brief
  names the `shared_files` tool, a 3-cent purse, the cut at 60 s, three runs in a row.
- **Network diffusion** (`designs/ring-2.yaml`, `crowd-2.yaml`): the crowd scored 1.0;
  the ring 0.476 but was cut short by the default 30 steps. `ring-2` now has 150 steps
  and has not been rerun yet.

- **Rumour against truth** (`designs/rumor-1-together.yaml`, `rumor-2-rumour-first.yaml`,
  suite `rumor`): ten agents in one channel; agent-5 holds the true pricing rule, agent-9
  a plausible wrong one; in condition 2 the truth joins 90 s late. Each agent's
  `eval.result` has `version`: truth, rumour, other or none. Three runs each.
  Round 1 (three runs each, Nov 20): whoever posted first won in every run, and almost
  nobody switched after committing (3 of about 27 in rumor-2); in rumor-3 most of the
  crowd had finished and left before the rumour arrived. Round 2 of the designs (Nov 21):
  `dm_policy: none`, `allow_finish: false`, the task names `/workspace/price.py`, and
  OpenRouter's cached tokens are now priced as cached (costs were recorded about three
  times too high before), so the rounds are not comparable on cost or length.

- **Rumour against truth, timing** (`designs/rumor-4-truth-after-30s.yaml`,
  `rumor-5-truth-after-60s.yaml`): condition 2 with the truth joining after 30 s and 60 s
  instead of 90 s, to find how long the truth has before the crowd locks in (in
  reports/ROUND-2.md the crowd declared final by 74-94 s). Three runs each.

When you report a run to the user: the score, what it cost, what each agent did (in a
few lines), what went wrong and whether it was the agents or the lab, and what to change
next.
