# Fishbowl — Agent Lab

Platform for controlled experiments with AI agents. Spec: `SPEC.md`. Build plan: `PLAN.md`.

**Language:** everything in the repo is in English — code, comments, docs, commit messages, script output. Chat with the user may be in Hebrew. When giving the user commands to run: commands that run in the same place one after another go in one code block, chained with `&&` where possible, so the block can be copied and run as is; use separate blocks for different places (server / VM / own computer) or for steps whose output the user should check first, and say where each block runs. Follow the stages in PLAN.md in order; do not start a stage before the previous stage's DoD passes.

## Non-negotiable principles
1. All enforcement (budget, network, permissions, resources) lives outside the agent. Never rely on an agent to comply.
2. Every action is recorded as an event in the append-only `events` table. No UPDATE or DELETE on events.
3. No provider API keys, `docker.sock` or host paths inside an agent container.
4. Every UI capability is a call to the Admin API; the UI has no private backend paths.
5. The Admin API and the Agent Gateway are separate services. Agents can reach the gateway only, never the Admin API.

## Layout
- `lab/admin/` — Admin API (FastAPI, bound to 127.0.0.1 of the lab VM) and `manager.py` (experiment manager: specs, experiments, runs, lifecycle; all state changes under one lock), `compare.py` (which conditions differ between runs/experiments), `summary.py` (a run's summary from its events), `world.py` (an experiment's world: brief, shared spaces and budgets, message budget, scheduled world events), `metrics.py` (run metrics and comparison), `design.py` (an experiment as a YAML design: export, check, create), `deletions` table (runs and experiments deleted from the UI are hidden, never erased: events are append-only; only ended runs can be deleted), `lab/eval/harness.py` (runs an agent's code in a worker process for the hidden tests: the tests only get plain data back, the test files are deleted and the harness is non-dumpable in the evaluator), `analysis.py` (the analysis agent: a run of its own after the studied run ended, given a copy of its export under /workspace/run; writes report.md; the lab checks its [event N] citations; the analysis run's own page shows report.md rendered as Markdown, live while the agent writes it (`GET /api/runs/{id}/report`), and its export holds report.md; every exported run holds task.md: what each agent was told and how success is judged, which the analysis agent is told to read first), `providers_api.py` (keys set from the UI, status, balance, provider catalogs, models added from a catalog into `/data/models.json`, merged into providers.yaml by `load_providers`; the gateway reloads them when the file changes)
- `lab/gateway/` — Agent Gateway (FastAPI; the agents' only reachable endpoint)
- `lab/store/` — the only access layer to SQLite: `connect()`, `migrate()`, `append_event()`, `read_events()`. Schema changes go in a new `lab/store/migrations/NNNN_*.sql`; never edit an applied migration.
- `lab/gateway/` details: `config.py` (providers.yaml), `pricing.py` (nano-dollar costs, reservation bound), `providers.py` (upstream calls; `mock` provider for tests), `messages.py` (agent-to-agent messages; membership and DM policy from the run snapshot), `sampling.py` (seed/temperature set by the lab from the run snapshot; agent-sent sampling dropped), `files.py` (shared file spaces: membership, versions, events). Off-peak prices apply only to calls wholly outside the provider's `peak_hours_utc`; reservations are always at peak. `llm.request` events log only new messages per call; rebuild full conversations with `lab/store/conversation.py`. Budget ledger in `lab/store/budget.py`.
- `lab/ui/web/` — the web UI at `/ui`: Preact + htm (vendored in `vendor/`, no build step, no CDN), hash routes, one component per page in `views/`; it only calls the Admin API (`lib/api.js`: a shared GET cache, polling paused in hidden tabs; lists use the compact `GET /api/runs?view=list`). Agent-written text is untrusted: only ever as text (Preact escapes it; never `dangerouslySetInnerHTML`, Markdown is built as elements by `components/markdown.js`); the CSP forbids inline scripts and styles. Mutating API calls need the `X-Fishbowl-Request: 1` header.
- `designs/` — example experiment designs (YAML), offered in New run.
- `lab/provider_keys.py` — provider keys set from the UI (data disk, mode 600; never returned, logged or in events) and the gateway's status/balance files; `lab/gateway/monitor.py` checks keys and reads balances (the admin cannot reach providers).
- `eval_suites/` — evaluation suites (task + hidden tests); lab side only, never in an agent image. `lab/eval/suites.py` loads them. A suite given as `intro` + `facts` can be split between agents (`evaluation.split`).
- `lab/runner/` — `evaluator.py` (hidden tests in a no-network container after a run), `docker_runner.py` (agent containers: per-agent internal network with `inhibit_ipv4`, uid 1000, no caps, memory/CPU/pids/disk caps) and `escape.py` (sandbox escape checks)
- `agent/` — the minimal agent (`fishbowl_agent.py`, standard library only) and its image. Nothing visible inside the container may name the lab or say "experiment" (image paths, `AGENT_*` variables, the agent's source): an escape check enforces it. Thinking mode on; keep `reasoning_content` in history (DeepSeek returns 400 without it when tools are used).
- `lab/tools/` — operator tools run inside containers (`smoke_llm.py`, `escape_check.py`, `run_agent.py`, `manager_check.py`, `new_run.py`, `v3_experiment.py`, `scale_test.py`: N busy mock agents, what they cost the machine)
- `providers.yaml` — providers, models, prices. API keys only via `.env` → gateway env, never in files committed or baked into images.
- `infra/` — host and VM setup scripts; run by the user on the home server, never by the lab. `vps-setup.sh` is the alternative for a dedicated VPS with no VM (Docker directly: XFS quota disk, address pool for 100+ agent networks, `vps-nftables.conf` firewall tested by `test-vps-firewall.sh`)
- `tests/unit`, `tests/integration` (gateway + agent over HTTP, no Docker), `tests/escape` (sandbox escape tests, need Docker) and `tests/ui` (Chromium via Node Playwright; skipped without it)

## Commands
- `uv sync` — install
- `uv run pytest` — tests
- `uv run ruff check . && uv run ruff format --check .` — lint
- `docker compose up -d --build` — run the stack (inside the lab VM)

## Rules for changes
- Work on `main` (the user's decision, Nov 8, 2026). Check CI after every push.
- Any change to the runner, gateway, networks or `infra/` → run `uv run pytest tests/escape` here, and `python -m lab.tools.escape_check` in the VM (the disk-quota check only runs there).
- Hardware is small (lab VM: 3 vCPU, 2.5GB RAM). No Postgres, Redis or other heavy services.
