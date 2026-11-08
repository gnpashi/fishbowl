# Fishbowl — Agent Lab

Platform for controlled experiments with AI agents. Spec: `SPEC.md`. Build plan: `PLAN.md`.

**Language:** everything in the repo is in English — code, comments, docs, commit messages, script output. Chat with the user may be in Hebrew. Follow the stages in PLAN.md in order; do not start a stage before the previous stage's DoD passes.

## Non-negotiable principles
1. All enforcement (budget, network, permissions, resources) lives outside the agent. Never rely on an agent to comply.
2. Every action is recorded as an event in the append-only `events` table. No UPDATE or DELETE on events.
3. No provider API keys, `docker.sock` or host paths inside an agent container.
4. Every UI capability is a call to the Admin API; the UI has no private backend paths.
5. The Admin API and the Agent Gateway are separate services. Agents can reach the gateway only, never the Admin API.

## Layout
- `lab/admin/` — Admin API (FastAPI, bound to 127.0.0.1 of the lab VM)
- `lab/gateway/` — Agent Gateway (FastAPI; the agents' only reachable endpoint)
- `lab/store/` — the only access layer to SQLite: `connect()`, `migrate()`, `append_event()`, `read_events()`. Schema changes go in a new `lab/store/migrations/NNNN_*.sql`; never edit an applied migration.
- `lab/gateway/` details: `config.py` (providers.yaml), `pricing.py` (nano-dollar costs, reservation bound), `providers.py` (upstream calls; `mock` provider for tests). Budget ledger in `lab/store/budget.py`.
- `lab/tools/` — operator tools run inside containers (e.g. `smoke_llm.py`)
- `providers.yaml` — providers, models, prices. API keys only via `.env` → gateway env, never in files committed or baked into images.
- `infra/` — host and VM setup scripts; run by the user on the home server, never by the lab
- `tests/unit`, later `tests/integration` (Docker) and `tests/escape` (sandbox escape tests)

## Commands
- `uv sync` — install
- `uv run pytest` — tests
- `uv run ruff check . && uv run ruff format --check .` — lint
- `docker compose up -d --build` — run the stack (inside the lab VM)

## Rules for changes
- Any change to the runner, gateway, networks or `infra/` → run `pytest -m escape` (from stage 3 on).
- Hardware is small (lab VM: 3 vCPU, 2.5GB RAM). No Postgres, Redis or other heavy services.
