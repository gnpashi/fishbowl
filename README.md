# Fishbowl — Agent Lab

A lab for controlled experiments with AI agents: create agents, split them into communication groups, run them in isolated environments, and observe what they do.

- **Spec:** [`SPEC.md`](SPEC.md)
- **Build plan:** [`PLAN.md`](PLAN.md)
- **Server and VM setup:** [`infra/README.md`](infra/README.md)
- **Survey of existing tools:** [`docs/existing-tools.md`](docs/existing-tools.md)

**Status:** Stages 0–6 done: VM infrastructure, append-only event store, model gateway with budget enforcement (verified against DeepSeek), a sandboxed agent runner that passes the escape checks on the lab VM, a minimal agent (thinking on) that completes its first task through the gateway, an experiment manager (runs, queue, pause/stop/kill, time and budget limits) behind the Admin API, and a web UI to watch runs live and control them. Do not run agent code until the stage 3 escape tests pass.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Running (inside the lab VM)

```bash
# admin, gateway and fleet share one image: build it once (`compose up --build` would
# build it three times in parallel, and the builds collide), then start the services.
docker build -q -t fishbowl-lab:dev . && docker compose up -d
curl http://127.0.0.1:8000/health
```

The Admin API is reachable only on the VM's `127.0.0.1`. From your own computer: `ssh -J <user>@<server> -L 8000:127.0.0.1:8000 lab@172.30.77.10`, then open http://localhost:8000/health.
