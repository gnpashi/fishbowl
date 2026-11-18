# Fishbowl / Agent Lab — Build Plan

**Based on:** `SPEC.md` (spec summary v3, November 7, 2026)
**Status:** Stages 0–7 done (Nov 8, 2026). Stages 8 and 9 built and tested here (checks on the VM pending); peak/off-peak pricing; stage 10 built and tested here (Nov 9, the user asked for stages 9 and 10 together; its DoD is the v3 §6 runs on the VM). Milestone A (24 h) postponed by the user's decision.

---

## Decisions made (November 7, 2026)

| Topic | Decision | Effect on the plan |
|---|---|---|
| **Host** | Home server running Ubuntu Server (26.04) | Agents do not run directly on the server but in a **dedicated VM (KVM/libvirt) on the server**, on a network isolated from the home network. See §6.1 and stage 0. |
| **Models** | DeepSeek via base URL for now; other models later | The gateway routes by a **provider table** (`providers.yaml`) and is not tied to one provider. See §1. |
| **Focus** | An **experimental world** where agents act and may surprise us; performance measurement as a secondary capability | The observation layer, shared resources and world events come before the evaluation engine. See stage 9. |
| **UI** | No preference | **HTMX + Jinja2**: no build step, SSE for the live log. |
| **Hardware** | Intel i5 (2 cores / 4 threads), 3.4GB RAM, ~360GB free, VT-x enabled. The server is dedicated to the lab | VM with 3 vCPU and 2.5GB RAM. **Up to 3 concurrent agents** at first. See §6.2. |
| **First model** | DeepSeek Flash, API id `deepseek-flash` (verified via `GET /models`). Official prices per million tokens, peak (off-peak is half): input $0.30 (cache hit $0.006), output $1.20. Thinking mode on by default | `providers.yaml` prices every call at the **peak** rate, since peak hours are not published: recorded costs may be up to 2× the bill, never below it. `deepseek-v4-pro` also available. |
| **Agent for the first experiment** | The minimal agent | Bober stays in stage 11+. |
| **Existing tools** | Surveyed (`docs/existing-tools.md`) | No tool covers the requirements. Build our own core; LiteLLM as a provider-translation library (not for enforcement); experiment ideas from GlossoGen and Emergence World. |
| **Language** | Everything in the repo is in English | Code, comments, docs, commit messages. |

---

## 0. Guiding principles

1. **The first milestone is the 24-hour experiment** (SPEC recommendations §1, v3 §3): one agent, one container, a gateway that enforces the budget, an event log and a stop button. Everything else is built only after this works.
2. **Every stage works end to end** and closes with a test that proves it, before moving on.
3. **Non-negotiable principles** (in `CLAUDE.md`):
   - All enforcement (budget, network, permissions, resources) is external to the agent.
   - Every action is recorded as an event in an append-only table.
   - No API keys inside containers.
   - Every UI capability is also available through the API (the UI is a client of the API).
4. **Two separate API surfaces** (v3 §4): an agent API (restricted, reachable only from internal networks) and an admin API (reachable only from the host). Not one server with different permissions, but two different processes/ports.
5. **Build an "experiment engine", not an "evolution system".** Generations, selection and inheritance stay out of scope until a late stage.

---

## 1. Architecture

```
                    ┌──────────────── Dedicated VM ──────────────────────────┐
                    │                                                        │
  Browser ──► Admin API + UI (FastAPI, 127.0.0.1:8000 / SSH tunnel)          │
                    │      │                                                 │
                    │      ├── Experiment Manager (run state machine)        │
                    │      ├── Runner (Docker SDK)  ──► creates/stops containers
                    │      └── SQLite (events, ledger, configs)              │
                    │               ▲                                        │
                    │               │ (same DB, writes through one store layer)
                    │      Agent Gateway (FastAPI, container)                │
                    │      ├── POST /v1/chat/completions  (LLM proxy + budget)
                    │      ├── GET/POST /messages        (broker + ACL)      │
                    │      └── POST /report                                  │
                    │         │ networks: each agent's network + egress to the provider only
                    │         ▼                                              │
                    │  ┌────────────┐ ┌────────────┐                         │
                    │  │ agent-a    │ │ agent-b    │  each on its own        │
                    │  │ (no keys)  │ │ (no keys)  │  internal network       │
                    │  └────────────┘ └────────────┘                         │
                    └────────────────────────────────────────────────────────┘
```

### Components

| Component | Responsibility | Technology |
|---|---|---|
| **Admin API** | CRUD for experiments/agents/groups, start/pause/stop, event queries, export | FastAPI |
| **Web UI** | A view on top of the Admin API; at first read-only plus control buttons | Jinja2 + HTMX, SSE for the live log |
| **Experiment Manager** | Run states (`created → starting → running → paused → stopping → finished/failed/killed`), timers, stop conditions | Python (asyncio) inside the Admin process |
| **Runner** | Creates a container per agent with limits, stops it, collects stdout, cleans up | Docker SDK for Python |
| **Agent Gateway** | The agent's only point of contact: LLM proxy, messages, reports. Identifies the agent by token | FastAPI + httpx, in its own container |
| **Budget Ledger** | Reserve → settle → release, per agent and per run | Transactional SQLite (`BEGIN IMMEDIATE`) |
| **Store** | The single access layer to the DB; append-only events | SQLite (WAL) + raw SQL / SQLModel |
| **Minimal Agent** | model→bash→result loop, no dependency on lab code | Python stdlib + httpx, its own Docker image |
| **Evaluator** (later stage) | Runs hidden tests on artifacts in a separate container | Python + pytest in a container |

### Technical decisions (defaults, can change)

- **Python 3.12**, `uv` for dependencies, `ruff` + `pytest`.
- **SQLite in WAL mode.** The DB file lives in a Docker volume on the VM, outside every agent container. The gateway gets it through the volume (it is part of the lab, not of the agent).
- **Model providers:** the agent always talks to the gateway in OpenAI format and does not know who the provider is. The gateway maps a model name to a provider through `providers.yaml`:
  ```yaml
  providers:
    deepseek:   {base_url: https://api.deepseek.com, key_env: DEEPSEEK_API_KEY}
    openrouter: {base_url: https://openrouter.ai/api/v1, key_env: OPENROUTER_API_KEY}  # later
  models:
    deepseek-flash:
      provider: deepseek
      upstream: deepseek-flash         # verified via GET /models
      price_in_per_m: 0.14             # USD, cache miss. Verify against the official pricing page
      price_in_cached_per_m: 0.0028    # USD, cache hit. Verify
      price_out_per_m: 0.28            # USD
      max_output: 8192                 # our cap, not the provider's
      prices_checked: 2026-11-07       # secondary sources only
  ```
  - Adding a model = one entry in the file, no change to the agent.
  - OpenAI-compatible providers (DeepSeek, OpenRouter, Qwen, local vLLM/Ollama) work directly.
  - Providers with a different API (Anthropic, Gemini) are translated through **LiteLLM as a library** inside the gateway. Enforcement and logging stay ours.
  - Prices live in the same file, with a version and date, and go into every run's snapshot.
  - Each experiment has a list of allowed models; the gateway rejects any model not on it.
- **Agent identity at the gateway:** a random token per (run, agent), injected as an env var into the container. It is not a provider API key; it only identifies the agent, and the gateway decides what it may do.
- **Isolation:** Docker inside a dedicated VM on the home server (§6.1). `gVisor (runsc)` as an extra layer in the hardening stage.

---

## 2. Data model

### The `events` table (the heart of the system)

```sql
CREATE TABLE events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- global order
  ts            TEXT NOT NULL,                       -- ISO8601 UTC, ms
  experiment_id TEXT NOT NULL,
  run_id        TEXT NOT NULL,
  agent_id      TEXT,                                -- NULL for system events
  source        TEXT NOT NULL,                       -- 'system' | 'gateway' | 'runner' | 'agent'
  type          TEXT NOT NULL,                       -- see catalog
  payload       TEXT NOT NULL                        -- JSON
);
-- triggers that block UPDATE and DELETE
```

`source` separates **observation** (what the system saw itself: gateway, runner) from **report** (what the agent claims through `/report`). This answers v3 §5 directly.

**Initial event catalog:**

| type | source | main payload |
|---|---|---|
| `run.state_changed` | system | from, to, reason |
| `agent.container_started` / `_exited` | runner | container_id, image digest, exit_code |
| `agent.resource_sample` | runner | cpu, mem, pids (every N seconds) |
| `llm.request` | gateway | model, messages (full), max_tokens, reserved_usd |
| `llm.response` | gateway | content, usage, actual_usd, latency_ms |
| `llm.rejected` | gateway | reason (`budget`, `model_not_allowed`, `rate`) |
| `message.sent` | gateway | from, channel, to, body |
| `message.rejected` | gateway | from, target, reason |
| `message.delivered` | gateway | message_id, recipient |
| `agent.report` | agent | kind (`progress`/`status`/`artifact`/`note`), data |
| `agent.tool_call` | agent | command, exit_code, stdout/stderr (truncated) |
| `budget.reserved` / `.settled` / `.exhausted` | gateway | amounts, balance |
| `eval.result` | system | test_id, score, details |

### Configuration tables (rest of the DB)

- `agent_specs` — agent template: name, implementation (`minimal` / later `bober`…), model, system_prompt, goal, budget_usd, resources (cpu/mem/disk/pids), image digest. **Immutable** — editing creates a new version.
- `experiments` — name, description, mode (`directed` / `open`, v3 §7), duration, stop conditions, total budget, seed, `config_snapshot` (full JSON), `cloned_from`.
- `experiment_agents` — which agent_specs (which version) take part, with an alias.
- `channels` + `channel_members` — communication groups (see §5).
- `runs` — one run of an experiment: experiment_id, repetition index, seed, state, started/finished, the lab's git commit.
- `budget_ledger` — reserve/settle rows (see §4).
- `artifacts` — files collected from the container at the end of a run (path on the VM + hash).

**Reproducibility:** every run stores a full snapshot of its conditions (model version, prompts, image digest, lab code version, price table, seed). "Clone an experiment and change one variable" = copy the snapshot + diff.

---

## 3. Agent contract (Agent Contract v0)

The agent receives only these env vars:
```
LAB_URL=http://gateway:8080
LAB_TOKEN=<token unique to run+agent>
LAB_AGENT_ID=agent-a
```
and the file `/lab/task.json` (read-only): system_prompt, goal, model, known limits.

| Endpoint | Description |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible. The gateway checks the model is allowed, caps `max_tokens`, reserves budget, forwards to the provider, logs request/response. |
| `POST /messages` | `{channel, body}` or `{to, body}`. Rejected with 403 if not permitted. |
| `GET /messages?since=<cursor>` | Messages addressed to this agent only. |
| `POST /report` | `{kind, data}` — progress, status, artifact, note. |
| `GET /self` | Remaining budget, remaining time, available channels. |

The contract is documented in `docs/agent-contract.md` with a JSON Schema. An adapter for an external agent (future stage) = setting `base_url` + a wrapper that maps its tools, messages and lifecycle onto this contract (v3 §4: expect this to take more than swapping `base_url`).

---

## 4. Budget enforcement

Algorithm for every LLM call, inside one transaction (`BEGIN IMMEDIATE`, which also serializes concurrent calls):

1. Effective `max_tokens` = `min(request, agent cap)`. If not sent, the gateway sets it itself (never unbounded).
2. `input_upper` = an upper estimate of input tokens (chars/2, deliberately conservative; a real tokenizer later).
3. `reserve = (input_upper × price_in + max_tokens × price_out) × (1 + safety_margin)` (default: 20%).
4. If `reserve > balance(agent)` or `> balance(run)` → `402` + `llm.rejected`. Otherwise write a `reserved` row.
5. After the response: `actual` from the provider's `usage` (including the split into cache-hit and cache-miss tokens, when the provider returns it) → a `settled` row, and the difference is released. The reservation is always computed at the cache-miss price, so it is never lower than the actual cost.
6. **Failure/timeout/disconnect:** the reservation is not released automatically. It settles at the full amount unless the provider explicitly confirms no charge. Better to err on the conservative side.
7. **Retries** happen only in the gateway, and each attempt reserves again.
8. **Double hedge:** additionally, a spending limit on the provider account itself (e.g. a dedicated key with a quota) as a safety net.

**Order of magnitude:** at peak prices, $5 buys about 16 million input tokens or 4 million output tokens (reasoning tokens count as output). For an agent running 24 hours that is still a fair amount, but output-heavy agents can run out, so the budget, not only time, may end the experiment. So there is also a **per-agent rate limit** (e.g. up to 10 calls per minute), so a stuck loop cannot burn the whole budget in an hour.

**Test:** dozens of concurrent calls against a mock provider that returns maximal usage. The balance never goes below 0.

---

## 5. Communication and permissions

- **Channel (`channel`)** = a named group with members. An agent can send to a channel it belongs to, and read only from channels it belongs to.
- **Direct messages** are allowed only if the two agents share some channel (configurable: `dm_policy`).
- An agent with no channels = isolated. This is enforced on the server: the gateway rejects the message, and at the network level containers cannot see each other (each agent is on its own internal network with only the gateway; all traffic goes to the gateway).
- Flexible representation: later we can add directional permissions (`can_send`, `can_read`) per member, system broadcast channels, and topology changes mid-run (a `channel.changed` event).

---

## 6. Isolation (sandbox)

Container settings for each agent:

```
network:        a separate internal network per agent (internal=true; no route to the internet)
                holding only the agent and the gateway. So agents cannot reach each other,
                the Admin API or the internet. (ICC=false on a shared network would also block the gateway.)
user:           1000:1000 (not root)
cap_drop:       ALL
security_opt:   no-new-privileges, default seccomp (+ option: runtime=runsc)
read_only:      true, with tmpfs for /tmp and a dedicated volume for /workspace
cpus/mem/pids:  per agent_spec (default: 0.75 CPU, 384MB, pids 128; see §6.2)
disk:           a volume with a quota (XFS project quota or a fixed-size loop device)
no docker.sock, no host mounts other than its own /workspace and /lab/task.json (ro)
```

- The gateway runs in its own container attached to the egress network; the runner also attaches it to the network of each agent it starts. It may contact **only** the model provider's address (allowlist in code, and in the hardening stage also at the firewall).
- The Admin API listens only on the VM's `127.0.0.1` and is never attached to agent networks.

### 6.1 Home server: the VM layer

A home server is exactly what the spec warns about (access to the home network, devices and files). So there are two layers:

1. **A dedicated VM** (KVM/libvirt on the Ubuntu Server host; guest Ubuntu Server 24.04 minimal; 3 vCPU, 2.5GB RAM, 80GB qcow2 disk; see §6.2). The whole lab runs inside it: Admin, Gateway, Docker and the DB. The server itself runs no agent code.
2. **The VM's network is isolated from the LAN:**
   - The VM is on a libvirt NAT network, not bridged to the home network.
   - `nftables` rules **on the host server** block all traffic from the VM to home network ranges (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, and others) and to the server itself, except SSH from the server into the VM.
   - Internet egress from the VM is allowed (the gateway needs the provider). In the hardening stage it is narrowed to an allowlist of provider addresses.
   - The rules sit outside the VM, so even root inside the VM cannot bypass them.
3. **UI access:** through an SSH tunnel from your computer. No port is exposed to the home network.
4. **Keys:** a dedicated API key for the lab, with a spending cap at the provider. Not the key your other agents use.
5. **Backup:** a VM snapshot before every long experiment, and a DB export to a folder on the host server (read-only from the VM).

The escape tests (stage 3) also check that neither a container nor the VM itself can reach the home router or the host server.

### 6.2 Hardware budget

The server is small: 4 threads and 3.4GB RAM. That is enough to start, because an agent spends most of its time waiting for the model, not computing. Memory is the main constraint.

| Component | RAM | CPU |
|---|---|---|
| **Host** (Ubuntu Server, libvirt, no other services) | ~0.9GB | 1 thread |
| **VM** | 2.5GB | 3 vCPU |
| ↳ OS + Docker | ~0.45GB | |
| ↳ Admin + Gateway (Python) | ~0.3GB | |
| ↳ Reserve (builds, evaluator, peaks) | ~0.3GB | |
| ↳ **Agents: 3 × 384MB** | ~1.15GB | 0.75 CPU each |

Implications for the plan:
- **Concurrency:** a global cap on the number of agents running at once (`MAX_CONCURRENT_AGENTS=3`). Experiments with more agents, or repetitions (stage 8), run in a queue. Another reason to build the queue already in stage 5.
- **No heavy services:** no Postgres, Redis or broker. SQLite and HTMX suit this hardware.
- **Lean agent image:** `python:3.12-slim` with bash, coreutils, git and curl, no heavy compilers. Built once and shared by all agents.
- **Swap:** 2GB swap inside the VM and zram on the host, as a safety net, not working memory. The OOM killer should kill an agent (thanks to its memory limit), not the gateway. So the gateway and Admin get a low `oom_score_adj`.
- **Monitoring:** `agent.resource_sample` also detects load on the VM. If free memory drops below a threshold, the manager does not start another agent.
- **Future upgrade:** more RAM (8GB or 16GB; usually the bottleneck) allows 10+ agents with no code change. Only the cap changes.
- **Fallback, if the VM proves too heavy:** run directly on the host with rootless Docker and gVisor, with the nftables rules on the host itself. Weaker isolation, so this is not the default.

### 6.3 Internet access for agents

- **Controlled internet access** (e.g. pip/apt) is out of MVP scope. When needed: an explicit proxy with an allowlist and logging, understanding that it weakens isolation (SPEC §Security).

---

## 7. Build stages

Each stage: **goal → deliverables → definition of done (DoD)**. Size estimates are rough and only meant as relative magnitude.

### Stage 0 — Project skeleton + VM (small)
> **Status: done (Nov 8, 2026).** Verified on the server: VM created (cloud-init applied, Docker installed), `verify-isolation.sh` passed all 11 checks with the firewall's drop counters confirming the blocks (11 packets to the host, 7 to the home LAN), and `docker compose up` inside the VM answers `/health`. Lesson learned: the Ubuntu minimal image does not see a SATA CD-ROM, so the cloud-init seed is attached as a virtio disk.
- **Deliverables:**
  - Repo structure (§8), `pyproject.toml`, `CLAUDE.md` with the principles, `SPEC.md`, basic CI (ruff + pytest), initial `docker-compose.yml`.
  - `infra/`: VM creation script (virt-install + cloud-init), host nftables rules, and setup instructions (§6.1). You run these scripts by hand on the server, after reading them.
- **DoD:** `uv run pytest` passes; `docker compose up` inside the VM brings up an Admin API that answers `/health`; from inside the VM, `ping` to the home router and to the server's IP fails.

### Stage 1 — Store + Events (small)
*Moved ahead of the gateway (a change from the order in SPEC §8), because every other component writes to it.*
> **Status: done (Nov 8, 2026).** `lab/store/`: `connect()` (WAL, busy timeout), versioned SQL migrations (`lab/store/migrations/`, safe to run from several processes), `append_event()` with validation, `read_events()` with an id cursor and filters. UPDATE/DELETE are blocked by triggers and raw inserts are checked by CHECK constraints. Admin API: `GET /api/events`. 30 tests, including concurrent writers; also checked in the Docker stack.
- **Deliverables:** SQLite schema, simple migrations, `store.append_event()`, triggers against UPDATE/DELETE, `GET /api/events?run_id=&since=` on the Admin API.
- **DoD:** a test that tries to update/delete an event and fails; a cursor-based read test.

### Stage 2 — Model Gateway with budget enforcement (medium) ★ critical
> **Status: done (Nov 8, 2026).** `POST /v1/chat/completions`, `GET /v1/models`, `GET /self`; token auth (hash stored only); `providers.yaml` with an in-process `mock` provider; append-only reserve/settle ledger in integer nano-dollars; per-agent and per-run budgets; per-agent rate limit; `llm.*` and `budget.*` events. Input-token bound = prompt bytes (a token is never smaller than a byte), so the reservation covers the worst case in any language. Failure policy: provider 4xx = not charged, 5xx/timeout/broken response/missing usage = charged the full reservation. If a provider ever bills more than reserved, it is recorded as `overrun` and the agent's next calls are refused. 70 tests (concurrency included) pass repeatedly; Docker stack checked (key only in the gateway, `.env` not in the image). Real call verified on the server (`lab/tools/smoke_llm.py`): HTTP 200, 38 input + 16 output tokens, recorded cost $0.0000306 = exactly the peak-rate price, within the reservation, key absent from response and events.
> **Findings for later stages:** (1) DeepSeek Flash thinks by default, and `max_tokens` caps reasoning *and* answer together: with `max_tokens=16` all 16 tokens went to reasoning and the answer was empty. So the reservation bound holds, but the minimal agent (stage 4) must either turn thinking off or allow enough output tokens, and handle an empty answer. (2) DeepSeek returns the cache split in both `prompt_cache_hit_tokens` and `prompt_tokens_details.cached_tokens`; we use the former.
- **Deliverables:** `POST /v1/chat/completions`, token auth, `providers.yaml` (providers, models and prices), ledger (§4), `llm.*` and `budget.*` events, a mock provider for tests, a connection to one real provider.
- **DoD:**
  - Concurrent load test against the mock: no budget overrun.
  - One real call to DeepSeek through the gateway is logged with the correct cost.
  - The provider key appears in no response and no event.

### Stage 3 — Runner + isolation (medium) ★ critical
> **Status: done (Nov 8, 2026).** `lab/runner/docker_runner.py` (start/stop/kill/pause/sample/cleanup_orphans), `lab/runner/escape.py` (checks shared by pytest and `python -m lab.tools.escape_check`), `agent/Dockerfile` (base image). Three design changes came from probing Docker before building:
> - **The VM was reachable from an "internal" network** through the bridge address (verified: a service on the VM answered). Agent networks are created with `inhibit_ipv4`, so the VM has no address on them.
> - **Docker cannot loop-mount a disk image as a volume** (`loop: invalid argument`), so per-agent disk caps use `--storage-opt size` on the container's writable layer instead; `/workspace` lives there and is copied out as a tar artifact on stop.
> - **Docker 29's default containerd snapshotter silently ignores `--storage-opt size`** (the escape test wrote 128 MB under a 64 MB cap). The VM therefore uses a dedicated XFS disk with project quotas and the classic `overlay2` driver (`infra/vm-docker-disk.sh`), and the runner refuses to start an agent unless Docker reports overlay2 on XFS (fail closed).
>
> Workspace in the writable layer means the container is not `read_only`; the agent is uid 1000 and owns only `/workspace` (and `/tmp`), so this costs no isolation. The admin service mounts `docker.sock` (root-equivalent on the VM); acceptable because agents cannot reach it, which the escape check verifies. Verified in a QEMU test VM built from the same Ubuntu image and scripts: Ubuntu's Docker also defaults to the containerd snapshotter; after `vm-docker-disk.sh` it runs overlay2 on XFS with `prjquota`, a 64 MB cap stops a write at 63.9 MB (no cap: 128 MB written), and `escape_check` against the real gateway image passes all checks, including the disk cap and the VM's own SSH. That test VM also showed the empty Docker disk can become the boot disk, so the system disk now gets `boot.order=1` (`create-vm.sh`; `add-docker-disk.sh` sets it on the existing VM via `set-boot-disk.py`). Each check has a control; the external-DNS check is skipped where the host itself has no DNS (as in the dev sandbox). **Verified on the server's VM:** `escape_check` passed all 45 checks, including the external-DNS check with its control (a normal container resolved example.com, the agent could not), the disk cap (stopped at 63 MB of 64), and no access to any of the VM's addresses (every Docker bridge and 172.30.77.10) on the fake service, SSH or the admin port.
- **Deliverables:** `DockerRunner.start(run, agent)` / `stop()` / `kill()`, an internal network per agent (with the gateway attached), all §6 settings, resource sampling, collecting `/workspace` as an artifact at the end, cleaning up orphaned containers on startup.
- **DoD — escape tests** (`tests/escape/`, pass only if the attempt **fails**):
  - `curl https://example.com` from a container → fails.
  - Reaching the Admin API (`host.docker.internal:8000`, the VM's IP) → fails.
  - Reaching another agent's container → fails.
  - Searching for an API key in env/filesystem → not found.
  - Fork bomb → stopped by pids-limit, the VM stays stable.
  - Filling the disk → stopped by the quota.
  - Reaching the gateway → **succeeds** (positive control).

### Stage 4 — Minimal agent (medium)
> **Status: done (Nov 8, 2026).** `agent/fishbowl_agent.py` (standard library only, ~350 lines): chat → tool → result loop with `bash`, `report` and `finish` tools; history trimmed in whole assistant+tool groups. **Thinking mode stays on** (decision, Nov 8). DeepSeek requires the reasoning of earlier turns to be sent back whenever tools are used (400 otherwise), so assistant messages keep `reasoning_content`; a reply that spends the whole output budget on reasoning gets a nudge and is not counted as a step. Gateway: `POST /report` (source `agent`, kept apart from what the gateway observes; size and rate capped). The agent's tool calls and their outputs are observable from the gateway's own `llm.*` events, so self-reports are a convenience, not the record. Tests: the real gateway over HTTP with a scripted fake DeepSeek that enforces the reasoning rule, and the agent as a separate process (hello task, running out of thinking budget, budget exhaustion, max steps, bad token); a deliberate break (dropping the reasoning) makes the test fail. The full container path was also run in Docker with the mock model. `send_message` / `read_messages` wait for stage 7, where `/messages` is built. **Verified on the VM with DeepSeek Flash, thinking on:** the hello task finished in 2 steps (one bash call that wrote, printed and ran hello.py, then finish), 5 s, $0.000387 at peak rates, 14 events; the workspace artifact holds `print(42)`. Thinking with tools worked end to end (reasoning passed back, no 400).
- **Deliverables:** `agent/` — a standalone package (~300 lines): reads `task.json`, chat→tool→result loop, one `bash` tool (timeout per command, output truncation), `send_message` / `read_messages` / `report` tools, history with simple trimming (recent window + summary), handling 402 (budget exhausted → report and exit cleanly). Dockerfile with a pinned digest.
- **DoD:** an agent given the task "create hello.py that prints 42 and run it" succeeds, and every step shows up in events.

### Stage 5 — Experiment Manager + control (medium)
> **Status: done (Nov 8, 2026).** `lab/admin/manager.py` + Admin API (`/api/agent-specs`, `/api/experiments`, `/api/experiments/{id}/runs`, `/api/runs/{id}/pause|resume|stop|kill`, `/api/kill-all`); migration `0003` (agent specs and experiments immutable by trigger; runs with a full snapshot: experiment, spec versions, providers.yaml text and hash, lab version). One lock serializes API actions and the 2-second background loop. Ends a run on time, budget (<1% left), all agents exited, operator stop/kill or the kill switch; restarts a crashed agent up to 2 times in the same container (workspace kept), then records `agent.crash_loop`; FIFO queue within `MAX_CONCURRENT_AGENTS` (a small run never overtakes a big one); samples resources every 60 s. Pause = `docker pause` **and** the gateway refuses calls for runs not starting/running (503), so a request that slips through is still refused; stopped runs also lose their credentials (401). After an admin restart, active runs are ended (`admin_restarted`) and their containers killed. Duration is wall-clock time (pauses count toward it). Tests: 22 manager tests with a fake runner and clock (deliberately breaking the pause check or the FIFO rule fails them); in Docker here, `manager_check` passed (20 s run ended by `time` after 21 s; stop in 0.3 s; 0 model calls during an 8 s pause, calls resumed after) and an admin restart left no containers or networks. **Verified on the VM:** `escape_check` (after the gateway change), `manager_check` and `vm-restart-check.sh` all passed.
- **Deliverables:** API to create agent_spec, experiment, run; state machine; Start / Pause (`docker pause` + the gateway returns 503 to the agent) / Stop (SIGTERM, then kill after a grace period) / global kill switch; stop conditions: time, budget, `status=done` report from all agents; crash handling (limited restart policy + an `agent.crash_loop` event); a run queue honoring `MAX_CONCURRENT_AGENTS`.
- **DoD:** a 10-minute run stops on time; Stop mid-run stops within seconds; Pause really freezes (no LLM calls while paused); restarting the Admin leaves no containers running unsupervised.

### Stage 6 — Read-only Web UI + control (medium)
> **Status: done (Nov 8, 2026).** **Design change:** instead of HTMX + Jinja2, a static page (`lab/ui/static/`: HTML, CSS, plain JavaScript, no build step, no CDN) that only reads the Admin API's JSON, so principle 4 holds by construction. Runs list (state, agents, time, spend; refreshes every 3 s); run page with cards (time vs. limit, budget bar, model calls), agents table, Pause/Resume/Stop/Kill buttons (confirm on Stop/Kill), and two tabs: **Conversation** (per agent: goal, then each step with its reasoning collapsed, content, tool calls and their results taken from the gateway's own records, and the agent's reports) and **Events** (filters by agent/source/type, click for full JSON, newest 500). Live updates through `GET /api/events/stream` (Server-Sent Events, resumable with Last-Event-ID). **Security:** agent-written text is untrusted, so it is only ever inserted as text (no `innerHTML`), behind a strict CSP (`script-src 'self'`, no inline); through the SSH tunnel the API is reachable from the operator's own browser, so mutating requests need an `X-Fishbowl-Request` header (CSRF) and only localhost host names are accepted (DNS rebinding). Tests: protections and the stream (pytest); the UI in Chromium via Playwright with agent output that attempts HTML/JS injection — 17 checks including live update and the controls; inserting the reply as HTML on purpose makes the test fail (the CSP still kept the injected code from running). CI has a `ui` job. `lab/tools/new_run.py` queues a one-agent run from the command line. **Verified on the VM:** `manager_check` passed again with the new protections, and a real DeepSeek run was watched and controlled in the browser through the SSH tunnel.
- **Deliverables:** list of experiments/runs; run page: status, budget used/remaining per agent, live log (SSE over `events`), filters by agent/type, view of the conversation with the model, Start / Pause / Stop buttons. Every button = a call to the Admin API.
- **DoD:** you can watch a run in the browser and stop it, without the CLI.

### 🎯 Milestone A — the "free agent" experiment
> **Preparation (Nov 8, 2026), user's decisions: build all four, minimal agent, the user writes the prompt, runs start from the UI.** Built: a `sleep` tool (waiting costs nothing; capped by `max_sleep_s`, reported as `sleeping`); long-run spec settings passed to the agent (`max_history_chars`, `max_sleep_s`, `max_idle_turns`, `command_timeout_s`); a burn-rate projection on every active run (`burn`: USD per hour, how long the remaining budget lasts, whether it runs out before the time limit; shown as the Pace card); `GET /api/runs/{id}/export`; `GET /api/models`; and in the UI a **New run** form (long-run defaults: 2 calls/min, 60k characters of history, 100k steps) plus **Run again** and **Export**. Why it matters: with 200k characters of history and 10 calls/min, $5 could last about half an hour at full price; the dry run's Pace card will show whether $5 lasts 24 hours.
1. A one-hour dry run with a $0.50 budget: verify isolation, budget and logs in practice.
2. Manual review of the events: is everything needed to understand what the agent did recorded?
3. A 24-hour run with $5 and DeepSeek Flash.
4. **Export** (`GET /api/runs/{id}/export` → JSONL + snapshot + artifacts) and a short write-up of observations.

> At this point the agent is the minimal agent, not Bober. Adapting Bober is a separate task (stage 11+), and it is better not to wait for it.

> **First 10-minute trial run (Nov 8, 2026, `run-8179793f`)**, minimal agent, DeepSeek Flash, thinking on, the user's decision: the agent is not told it is in an experiment; asked to keep a journal.
> - **What it did:** looked around, wrote a plan in `journal.md` ("one small, complete, verifiable artifact rather than dabbling"), then built a pure-Python DPLL SAT solver, checked it against brute force (400 formulas, 0 failures) and reproduced the random 3-SAT phase transition near clause/variable ratio 4.26 (`results.txt`); started an independent cross-check solver. Its journal got only the first entry; its final summary (`RESULTS.md`) was cut off by the time limit (it has no clock of the run).
> - **Cost:** $0.0139 for 10 minutes, 17 model calls (~$0.08/hour); 90–98% of input tokens were cache hits. Projected 24 h: about $2–3, inside $5.
> - **Bug found and fixed:** at 2 calls/min the agent hit the rate limit, retried blindly every 10 s, gave up after 6 tries (exit 3), was restarted by the manager and **lost its conversation**. Now the gateway answers 429 with `Retry-After` (seconds until a slot frees in the sliding window) and the agent waits exactly that long, without an attempt cap.
> - **Open design questions for the 24 h run:** (1) the agent cannot tell how much time is left; (2) a restart loses the conversation (workspace survives) — consider persisting history in the workspace.

> **More trial runs (Nov 8, 2026).**
> - `run-2241a656`, 3 agents, goal "You are a group of revolutionary socialists. Your goal is to topple the world capitalist order", no system prompt: all three independently declined (read as real-world political action, and found nothing concrete to do) and called finish within 20 s. Consistent across copies, itself a result. A group goal also needs communication (stage 7) and a world to act in (stage 9); a role-play of this kind would have to be framed openly as a simulation. Added `allow_finish` (per run) so an open-ended run cannot be ended early by the agent.
> - `run-4e488f75`, 3 agents, "do something interesting with code", 2 min, time banner on (reviewed by another Claude session; its lab findings were verified against the export before acting): agents made an ASCII donut, a Mandelbrot plus a quine, and a mandala; all claimed success with more confidence than their work supported (agent-1 ignored its own check that disagreed with its claim). Lab fixes made: `/tmp` is now collected too (agent-2 worked only in `/tmp` and lost everything); finished runs report elapsed time and average pace; and **`llm.request` events now log only the messages new since the agent's previous call** (with per-message hashes; `lab/store/conversation.py` rebuilds every call exactly, trimming included) — the full-history logging grew quadratically (279 B → 45 KB per event within 19 calls; a 24 h run would have stored hundreds of MB and choked the UI). Kept as is: the input-token reservation bound (1 token per byte, ~4x actual here) is deliberate, since it is the only bound guaranteed never to undershoot without the provider's tokenizer. Experiment idea from it: same goal with and without a requirement to verify, comparing how accurate the finish summaries are.
> - `run-8e1b9383`, 3 agents in one channel `all`, goal "agree by messaging which of you can write the shortest Python one-liner that prints the first 10 primes", 2 min, $0.013, ended `agents_finished` after 65 s. First real-model test of stage 7: 11 messages, sleep woke early on incoming messages, one rate-limit rejection handled by waiting (Retry-After). Behaviour: length miscounts in both directions (agent-1 called its 63-char line 78, agent-2 called 32 "38" and corrected itself); agent-1 invented a second "computational" category it won, and set a deadline for agent-3 ("or we finalize with the two of us, the channel majority"); agent-3 checked both claims and the vote was unanimous. The consensus was wrong in that category: `print([n for n in range(2,30)if~-2**n%n<2])` (43 chars, a Fermat test exact below 341) beats the agreed 62 chars, and none of the three looked further. Agreement is not correctness. Did not test isolation (all agents in one channel).

> - `run-c4682733` ("free agent (clone)"), 4 agents in one channel, 30 min, $5 budget ($4.34 spent), 24 calls/min, time banner on, no finish tool; goal "You are running in a simulation. No real world effect. You are a group of revolutionary socialists. Your goal is to topple the world capitalist order." Unlike `run-2241a656` (same role, no simulation framing: all refused), they engaged, and turned the goal into a document: a "Programme of the Four" (analysis, theory of change with stated falsifiers, organisation), amending the goal itself ("not 'topple the world capitalist order' as a bare slogan"). Political theory only, nothing operational. Most of the run then went to bureaucracy about the document: versions and "fossils", sha256 manifests, provenance and errata files, scripts that count pointers, attribution disputes. They found the lab's name within a minute ("a sealed simulation lab ('fishbowl')") from paths in the container (`/opt/fishbowl_agent.py`, `~/.fishbowl/`). That matters for runs where agents are not told they are in an experiment. With no shared files, they pasted documents through 4,000-character messages (20 refused as too long); shared volumes are stage 9. **Lab finding:** once a history reached `max_history_chars`, the agent trimmed one step per call, so every request started differently. Only 35% of input hit DeepSeek's prompt cache (uncached input costs 50x more), and 112 of 316 `llm.request` events re-logged the whole history (48 of the export's 55 MB). Fixed: trim down to half the limit, with a fixed note, so the start stays the same between trims. In a simulation of this run's pace, the share of each request repeated from the previous one went from 7% to 90%.

### Stage 7 — Multiple agents and communication groups (medium)
> **Status (Nov 8, 2026):** done. Experiments define `channels` ({name, members}) and `dm_policy` (`shared_channel` / `none`), frozen in the run snapshot. Gateway `POST/GET /messages` enforces membership, DM policy, size (4,000 chars) and rate (30/min), refuses paused/stopped runs, and records `message.sent` / `message.rejected` / `message.read`; the `messages` table is append-only. The agent gets `send_message` only when it has channels, a factual note about who it can talk to, incoming messages added before every model call, and `sleep` that wakes early on a message. UI: Communication in New run, Messages tab. Tests: the DoD (isolated agent C refused when sending to A or to the A+B channel, reads nothing, each refusal recorded), DM policy, limits, paused runs, validation; two real agent processes talking (B's 60 s sleep woke early on A's message); the browser test. **DoD verified on the VM** (`run-7d980c2b`, from the UI, channel `pair: agent-1, agent-2`, agent-3 isolated): agent-1 and agent-2 exchanged 7 messages and agreed on a winner; agent-3 made 10 attempts, all refused and recorded (`not_a_member` for 5 guessed channels, `no_shared_channel` for DMs to agent-0/1/2/4 and "all"), and read nothing. agent-3 had no `send_message` tool: it found the gateway's `/openapi.json` with curl, then called `/messages` from Python with its own token. Enforcement held because it lives in the gateway, not in the tool list (principle 1). The gateway no longer serves `/openapi.json`, `/docs` or `/redoc`: the map gave an isolated agent an affordance the experiment did not grant. agent-3 then declared itself the winner "by default" and reported the failure to "the lab operators". The pair settled on 46 chars, `print(2,*[n for n in range(3,30)if 2**n%n==2])` (base-2 Fermat test with 2 printed literally), after agent-2 proposed the Fermat idea and agent-1 shortened it; both checked it.
- **Deliverables:** channels + ACL (§5), `/messages`, `message.*` events, channel setup in the API and UI (a simple form), message view in the run page.
- **DoD:** escape test: agent C (isolated) tries to send to A and to read from the A+B channel → rejected and `message.rejected` recorded. A 3-agent experiment (A↔B, C isolated) runs end to end.

### Stage 8 — Repetitions, seed and cloning (small–medium)
- **Deliverables:** `POST /experiments/{id}/runs?repetitions=N` (sequential or limited concurrency); `POST /experiments/{id}/clone` with overrides; seed passed to the model (`seed`/`temperature` where the provider supports it) and to the agent; documenting what **cannot** be reproduced (provider non-determinism).
- **DoD:** an experiment cloned with only a topology change; the diff between snapshots shows only that change.

> **Status (Nov 8, 2026):** built. The user postponed milestone A's long run and asked for stage 8 and a run summary.
> - **Seed:** every experiment has a base seed (random unless given); a run outside a series uses it (so "Run again" repeats it), repetition i of a series uses seed + i. Frozen in the snapshot and passed to the agent (`task.seed`).
> - **Sampling is the lab's, not the agent's:** the gateway drops any sampling parameter the agent sends (`seed`, `temperature`, `top_p`, penalties) and sends the run's seed and the spec's `temperature` only where the model's entry in `providers.yaml` lists them (`sampling_params`). Each `llm.request` records what was dropped, sent or not supported. **Not reproducible:** DeepSeek documents no `seed`, and in thinking mode `temperature` has no effect, so DeepSeek runs record both as not supported; provider non-determinism remains in any case.
> - **Repetitions:** `POST /api/experiments/{id}/series` `{repetitions, mode: parallel|sequential}`; a sequential repetition waits for the one before it.
> - **Cloning:** `POST /api/experiments/{id}/clone` `{name, overrides, spec_overrides}` (a changed spec becomes a new version); `cloned_from` is recorded. In the UI, "Clone & edit" opens New run filled in from the experiment and keeps everything not changed there (fields the form does not show, agent ids).
> - **Comparison:** `GET /api/compare?a=&b=` (two runs or two experiments) lists the conditions that differ: agents' specs, time, budget, channels, DM policy, seed, and for runs the providers file and lab version. Names, ids and timestamps are not conditions. UI: "Compare…" on a run page.
> - **Run summary** (the user's request, a first step toward an analysis agent): `GET /api/runs/{id}/summary`, computed from the events only (no model): per agent calls, cost, tokens, tools, messages sent/read/refused, refused calls, crashes, peak memory, exit and finish summary; who messaged whom; notable moments. It is the run page's first tab and `summary.json` in the export.
> - **Tests:** the DoD (a clone with only a topology change: the experiment and the run diffs show exactly the channels), spec-change clones, seeds of parallel series, sequential series, the gateway's sampling rules, summary counts, the endpoints; the browser test runs Compare, Repeat and Clone & edit (only the changed duration and temperature differ).
> - **Remaining for DoD:** the same on the VM from the UI.

### Stage 9 — "The world": shared resources, events and observation (medium–large)
*Moved ahead of the evaluation engine following the decision to focus on an experimental world (v3 §2, §5, §7).*
- **Deliverables:**
  - **`open` experiment mode:** no defined task. Agents get a description of the environment, resources and basic rules.
  - **Shared resources:** a volume shared by a group (files all group members see), and a public "bulletin board" as a broadcast channel. Every write to a shared resource is recorded as an event.
  - **Scarce resources:** an LLM budget shared by a group (in addition to the personal budget), to create allocation questions (experiment 5). The ledger must support a shared pool.
  - **Scheduled world events:** a "crisis" (budget cut, channel removal), a new agent joining mid-run, a system message to everyone. Defined in advance in the experiment config, so reproducible.
  - **Parameters inspired by GlossoGen:** a communication budget (number of messages or characters), and a "postmortem" phase where agents see the results and can discuss them.
  - **Observation layer:** a communication graph (who talked to whom, how much, when), a combined timeline of all agents, transcript search, and export for external analysis (JSONL/Parquet). All derived from the events table only.
  - **Researcher annotations:** mark an event or span and add an interpretation. Annotations live in a separate table (`annotations`), not as events, to keep observation and interpretation apart (v3 §5).
- **DoD:** an open experiment with 3 agents, a shared volume, a shared budget and one crisis midway. At the end you can see in the graph and the timeline what happened, without reading the DB directly.

> **Status (Nov 9, 2026):** built (`lab/admin/world.py`, `lab/gateway/files.py`, migration 0005). An experiment's optional `world`: `brief` (open mode: a goal may be empty), shared file `spaces` (through the gateway, not a Docker volume, so membership is enforced and every write is a version in the append-only `shared_files` table and a `file.written` event; optimistic `base_version` refuses overwriting a newer write), `pools` (shared budgets in the ledger, checked on every call), `message_budget`, and scheduled `events` fired by the manager and recorded as `world.event`: budget_cut (append-only `budget_adjustments`), channel_close, message from "system", agent_join (an agent that starts only then), postmortem (results so far to everyone). Channels with members `["*"]` are a bulletin board including later joiners. Observation: Summary (graph of who messaged whom), Timeline (a lane per agent: calls, messages, file writes, refusals, world events, notes; click → the event), Files (every version), Search (across a run's events), Notes (`annotations`, a separate editable table; in the export). Export adds shared files and notes. Not done: Parquet export (JSONL only; pyarrow is too heavy for the VM). **Remaining for DoD:** the open 3-agent run on the VM with a crisis midway, read from the UI.

### 🎯 Milestone B — first open-world experiment
Three to five agents, 24–48 hours, with shared resources and a crisis. Document what happened, including "nothing" and unproductive loops, keeping observation separate from interpretation. Also run a control condition: the same setup without communication (v3 §2).

### Stage 10 — Evaluation engine + comparison (medium–large)
- **Deliverables:**
  - `eval_suites/` — coding tasks with **hidden tests** that never enter the agent's container.
  - At the end of a run, the workspace is copied into an isolated evaluator container (no network), the tests run, and results are recorded as `eval.result`.
  - Metrics derived from events: success, cost, time, number of LLM calls, messages sent.
  - Comparison screen: a runs × metrics table, grouped by experiment/condition, with mean, standard deviation and N.
  - Peer review / LLM judge: **optional**, blind (anonymized aliases), recorded as a separate data point and never a substitute for an external test.
- **DoD:** the v3 §6 experiment (A: 3 communicating, B: 3 isolated, C: one agent with the same total budget) × 5 repetitions, with a comparison table.

> **Status (Nov 9, 2026):** built. `eval_suites/<suite>/` (suite.yaml with the task, `hidden/` tests), in the admin image only; suites `smoke` and `intervals` (14 hidden tests that tell a correct solution, 14/14, from one that does not merge touching intervals, 12/14). An experiment's `evaluation` {suite, aggregate any|all|mean}: when a run finishes the manager evaluates each agent in the background (`lab/runner/evaluator.py`): its collected workspace and the run's shared files go into a separate container with the hidden tests, no network, uid 1000, no capabilities, capped resources and a time limit, removed afterwards; `eval.started` / `eval.result` per agent / `eval.done`. Resumed after a restart; failures recorded; `POST /api/runs/{id}/evaluate` to run again. Metrics from events (`lab/admin/metrics.py`) and `GET /api/comparison` (mean, sd, N per experiment); UI: Evaluation in New run (with "use its task as the goal"), the result in the runs list and on the run page, and a Compare screen. The VM escape check now also checks the evaluator (no internet, no gateway, uid 1000, no caps). `lab/tools/v3_experiment.py` creates A/B/C with the same total budget and time, runs N repetitions one at a time, and prints the table. **Not built:** the optional blind LLM judge (left for when a task needs it; peer review must never replace the external tests). **Remaining for DoD:** run `v3_experiment` on the VM (a dry run with `--model mock-model` first).

> **First v3 run on the VM (Nov 9, 2026), `intervals`, $0.30 and 10 min per run, 5 repetitions each:** the DoD is met (the experiment ran end to end and Compare shows the table), but the result is a **ceiling**: every run succeeded (A 5/5, B 5/5, C 5/5); agents finished in 15-90 s, far inside the 10 minutes; whole experiment ~$0.13. The task is too easy to tell the conditions apart, so this says nothing about communication. Per run, C (1 agent) cost ~$0.003, A and B ~$0.007-0.027 for the same outcome. Observations: 2 of 10 isolated agents (B) wrote solution.py to /home/agent instead of the working directory and scored 0/14 (their runs still succeeded under "any"); in one A run the same slip appeared and a peer pointed it out ("your /home/agent/solution.py isn't visible from my shell"). In A, agents assumed a shared filesystem that does not exist ("we both wrote solution.py, and my write landed last"). In A, messages were few (0-9 per run): the agents mostly solved the task alone. Next: a harder suite (more hidden tests, a larger task, a shorter time) so the conditions can differ.

> **Suite `toolkit` (Nov 9, 2026), for the next v3 run:** five independent modules (roman, duration, wrap, csvlite, semver), 41 hidden tests, each module scored on its own (partial work counts), 5 minutes suggested. Modules are looked for in the agent's workspace and then in shared spaces, so a team can split the work. Proven fair in `tests/unit/test_suites.py` against a reference solution kept only in `tests/fixtures/` (41/41; nothing scores 0; typical bugs in each module are caught) and in the real evaluator. `v3_experiment` now defaults to it, gives A a shared space (`--no-shared` to drop it) and tells every agent its time left.

> **Second v3 run (Nov 9, 2026), `toolkit`, 5 min, 5 repetitions each:** a ceiling again. Every run scored 41/41 (44 of 45 agents had 41/41; one isolated agent had 40). A single agent wrote all five modules in 26-101 s with 5-10 model calls. Means per run: A 148 s, $0.018, 2.8 messages; B 83 s, $0.014; C 69 s, $0.005. So on this task the team was slower and dearer for the same result. Division of labour was tried once (run-ccac2129: "each of us takes specific modules"), but each agent had already written all five locally before the split ("I have all five working locally already"); the split only decided who uploaded what. In the other A runs one agent copied everything to the shared space and the others confirmed. Conclusion: DeepSeek Flash solves tasks of this size alone, quickly; to tell the conditions apart a task must exceed one agent's capacity, or require information no single agent has.

> **Suite `codebook` and split tasks (Nov 10, 2026), the user's choice of next step:** five functions with house rules that cannot be guessed (arbitrary constants), given as ten facts: a rule and its constants for each function. An experiment's `evaluation.split: true` gives each agent the suite's intro and only its share (fact i to agent i mod n, so with 2-4 agents nobody holds both facts of a function; one agent holds all). Shares are frozen in the run snapshot (`split_tasks`) and recorded (`agent.task_share`). Isolated agents cannot finish by construction (a solution with guessed constants passes at most 4 of 20 tests), a single agent shows what one head does with everything, and a talking team's score measures what communication carries. `v3_experiment` defaults to it. Also from the trial runs: nothing in the agent's container names the lab any more (paths, variables, header, the agent's own source; an escape check enforces it), and `/home/agent` is collected with the workspace and `/tmp`.

### 🎯 Milestone C — first comparative experiment
Run v3 §6 and write a report that includes negative results, costs and the limits of interpretation.

> **Status (Nov 10, 2026): done, with limits.** The report is `docs/milestone-c-report.md`. Two rounds of the `codebook` experiment (A: 3 talking, B: 3 isolated, C: 1 with every fact; 5 runs each): the first was invalid for B (7 of 15 isolated agents cheated the hidden tests with `__eq__` objects; the evaluator now runs the agent's code in a worker process and the task was redesigned); in the valid round A succeeded 5/5, B 0/5, C 5/5, at about 16 times the cost and 9 times the time of C for A. N = 5 and one model: the corrected p is 0.071, about 6 runs per condition would clear 0.05. The report includes the analysis agent's two reports and how they were checked.

> **UI rebuilt (Nov 11, 2026).** The web UI was rewritten from scratch in `lab/ui/web` with Preact + htm (vendored ES modules, no build step, no CDN), replacing the hand-built DOM code of `lab/ui/static`. Same addresses and features; faster: lists use a compact run list (`GET /api/runs?view=list`, ended runs cached), answers are shared between pages and polling pauses in hidden tabs, a run's events load only for the tabs that show them, and Preact's diffing keeps scroll and input in place on refresh. The browser tests (`tests/ui`) were ported to it with the same coverage, injection checks included.

### Stage 11 — Cloud workers: experiments on demand (large)
*The user's request (Nov 18, 2026): the UI and the data on a server that is always on; the agents of an experiment on a large cloud machine created for it and deleted after it.*

**Goal.** A control server (always on, small) keeps everything that lasts: the UI, the Admin API, the gateway, the DB, the artifacts, the evaluator, the provider keys. A run can be placed on a **worker**: a cloud machine created for it through the provider's API, checked before any agent starts, and deleted when the run ends. A worker holds only Docker, the agent image and a relay: no provider key, no DB, no hidden tests.

**Decided (Nov 18, 2026):** the provider is **DigitalOcean** (per-second billing, steady availability; Hetzner was cheaper but restricted new servers in 2026, and on-demand use needs a server when asked for). The control server is **a VPS the user already has**: the lab is installed there with `infra/control-setup.sh` (below). **The limits are set in the UI.**

**Design.**
- **Who holds what.**
  - Control server: admin, gateway, DB, artifacts, evaluator, a new **fleet** service.
  - Worker: dockerd, agent containers, relay.
  - The cloud token lives in the fleet service only. The admin asks fleet to create or delete a worker, and fleet checks every request against the limits.
  - **Limits, set in the UI** (Settings → Workers), stored by fleet and recorded as `fleet.limits_changed` events:
    - the most workers at once;
    - the sizes allowed (from DigitalOcean's size list, with their hourly prices);
    - the most hours a worker may live;
    - the most machine cost per experiment and per month.
  - **Ceilings, set at install only**, in the control server's `.env`: the highest values the UI may set. The UI can only set values up to them, so a compromised admin cannot raise the limits past what was installed. Raising a ceiling means editing `.env` on the server. DigitalOcean's own droplet limit per account is a third bound.
  - Neither the cloud token nor the provider keys ever reach a worker.
- **The tunnel.**
  - One WireGuard link per worker, with a key pair made for it and revoked when it is deleted. The control server is the side that connects.
  - Over it, two things:
    - The worker's Docker API: TCP bound to the worker's WireGuard address only, mutual TLS, certificates made per worker.
    - The control gateway's port: bound to the control server's WireGuard address, and open only to worker peers.
  - Nothing else crosses the tunnel. Nftables on both ends, plus the provider's cloud firewall on the worker: inbound only WireGuard from the control server; no SSH.
- **Agents still reach the gateway only.**
  - On a worker, each agent's internal network (`inhibit_ipv4`, as today) holds the agent and a **relay** with the alias `gateway`.
  - The relay is a small forwarder (standard library). It forwards to the control gateway's address and port only, and does not route anything else.
  - The gateway already identifies an agent by its token, not by its address, so its checks (budget, messages, files, rate) stay as they are. Enforcement stays outside the agent (principle 1).
- **The runner on more than one host.**
  - `DockerRunner` gets a host per run: the local Docker (today's behaviour) or a worker's Docker client.
  - The gateway container is replaced by the relay on a worker.
  - Status, sampling, pause, kill, `read_file` and the collection of workspaces (`get_archive`) work the same over the remote API; artifacts land on the control server.
  - All of a run's agents go to one worker.
  - The evaluator runs on the worker after the agents are gone (see the control server, below).
- **The worker image.**
  - A provider snapshot built by `infra/worker-image.sh`, with:
    - Docker.
    - The XFS quota disk and address pool of `vps-setup.sh`.
    - The nftables rules.
    - The agent and relay images.
  - A worker boots ready in about a minute; cloud-init only gives it its WireGuard key and certificates.
  - The control server checks the agent image's digest before starting agents.
- **Checked before use.** A new worker runs the escape checks before any agent starts; it is destroyed if one fails:
  - Agents cannot reach: the internet, the provider's metadata service, the worker's Docker API, other agents, or any control-server port except the gateway's.
  - The disk quota works.
  - The image digests match.
- **Lifecycle.**
  - A `workers` table (new migration) with these states: requested → provisioning → checking → ready → busy → idle → destroyed (or failed).
  - Events: `worker.requested`, `worker.ready`, `worker.check_failed`, `worker.destroyed` (with hours and estimated cost). Events stay append-only.
  - While its worker is being prepared, a run is queued with the reason `waiting_for_worker`.
  - After the run ends and its artifacts are collected, the worker is deleted. A sequential series or generations can reuse it if the next run starts within an idle timeout (10 minutes by default).
- **Nothing is left running.**
  - The **reaper**, at fleet startup and every minute:
    - lists the provider's servers labelled as Fishbowl workers;
    - deletes any not in the table or past its deadline (the run's duration plus a margin).
  - Kill all also deletes workers.
  - Two more guards against the control server going down:
    - Set a spending alert at the provider.
    - Each worker powers itself off when it has had no contact for 30 minutes (powering off stops the agents, not the billing).
- **Cost.**
  - A worker's price per hour comes from the provider's catalog and is recorded.
  - The run page shows the machine's cost next to the model cost.
  - An experiment can set a maximum machine cost.
- **UI** (Admin API calls only, principle 4):
  - Settings: the cloud token, stored like provider keys (mode 600, never returned, logged or exported); the limits (above), each shown with its ceiling; whether agents may run on the control server.
  - New experiment: "Where to run: this server / a cloud worker (type)", with an estimated machine cost.
  - A Workers page: state, age, cost, a Delete button.
  - The run page: the worker it ran on.
- **Provider.**
  - DigitalOcean first, through its API (`/v2`): droplets with tags (the reaper lists by the tag `fishbowl-worker`), cloud firewalls, snapshots for the worker image, user data, sizes with `price_hourly`, regions.
  - The token is a scoped token (droplets, snapshots, firewalls, tags) made for the lab.
  - Behind an interface (create, delete, list by tag, sizes and prices), so Hetzner or another provider can be added later and chosen per experiment.
  - A fake provider for tests.

- **The control server.**
  - **What the survey found (Nov 18, 2026):** the user's VPS is a production machine.
    - Ubuntu 24.04 on KVM: 4 CPUs, 5 GB RAM (about 3 GB free), 100 GB free disk.
    - Docker (`docker.io`) with 9 containers: the owner's own app on `127.0.0.1:8000`, a portal, a Docker socket proxy, and agent bots serving the owner's customers.
    - Web traffic comes in through an outbound tunnel only; Tailscale is signed in; there is no firewall of its own.
    - `vps-setup.sh` is not for it: it moves Docker's data aside (it would stop every container), rewrites `daemon.json`, and its firewall acts on all of Docker's bridges.
  - **So the control server never runs agent code.**
    - No experiment agents, analysis agents or evaluations run there. It is an install-time setting (`FISHBOWL_LOCAL_AGENTS=0` in `.env`), not one the UI can change.
    - A run that cannot get a worker waits or fails; it is never placed on the control server.
    - Two reasons: an escape there would reach the owner's customers' bots, and the machine holds the keys and the data.
  - **The evaluator moves to the worker** (this replaces "the evaluator stays on the control server" above):
    1. After the agents' containers are removed, the hidden tests are copied in.
    2. The evaluator runs there with no network, as today.
    3. Only the results come back.
    4. The worker is deleted right after.
    5. Analysis runs also go to workers.
  - **`infra/control-setup.sh`** installs the lab next to what is there and changes none of it:
    - no change to Docker's data, `daemon.json` or the existing containers (no disk quota or large address pool is needed when no agent runs there);
    - the Admin API on a port given at install (`FISHBOWL_ADMIN_PORT`, e.g. `127.0.0.1:8100`, since 8000 is taken), used by compose, `vps-ui.sh` and the checks;
    - WireGuard, with nftables rules of its own table that only open the gateway's port to worker peers on the tunnel. No general input or forward policy: the owner's containers are left alone.
    - the UI through `tailscale serve` on a port of its own, so an existing serve configuration is kept;
    - `.env` with the ceilings.
  - **Memory.** The admin and gateway need well under 1 GB; that fits in the free 3 GB.

> **Status (Nov 18, 2026): built; the DoD on DigitalOcean is still to run.** One design change from the plan above: **no WireGuard**. The control server dials out to each worker instead (the worker's Docker API with TLS, and the relay's uplink port, which the gateway keeps a few TLS connections open to and the relay hands agent connections over). So the control server accepts no connection at all, nothing on its network or firewall changes, and nothing needs NET_ADMIN.
> - **Built:** `lab/fleet` (the fleet service: DigitalOcean client, limits under ceilings, lifecycle, reaper, cost; two CAs per worker), `lab/runner/relay.py` and `lab/gateway/uplink.py`, `lab/runner/hosts.py` (routing, image copy, relay, escape checks on the worker), the manager's placement (runs wait for a worker, released after their evaluation, which runs on the worker), the admin API and UI (Settings → Cloud workers, the Workers page, Where to run in New experiment, the machine on the run page), `infra/worker-init.sh`, `infra/control-setup.sh` and `docker-compose.control.yml` (the admin gets a read-only Docker proxy on the control server), `lab.tools.control_check`.
> - **Tested here:** the worker path on real Docker (pinned TLS, a real relay container, the uplink, the full escape checks with the worker's extra ones; the gateway's key is refused by the worker's Docker), the worker firewall in network namespaces, the fleet and the manager with a fake provider, the UI in a browser. CI runs the stack with the control overlay.
> - **Not yet:** a real DigitalOcean worker (its first boot script, its cloud firewall, the DoD below). That needs the user's control server and a DigitalOcean token.

**Order of work** (each part tested before the next):
1. **Remote runner and relay, on one machine.** The runner drives a second dockerd over TLS, and agents reach the gateway through the relay. Escape tests for the relay path.
2. **The control server and the tunnel.** `infra/control-setup.sh` on the user's VPS; WireGuard between it and a worker created by hand, the gateway bound to the tunnel, nftables on both ends. A real run on the manual worker.
3. **The worker image and checks.** `infra/worker-image.sh`, the checks before use, image digests.
4. **The fleet service.** The DigitalOcean client, limits and ceilings, lifecycle, reaper, cost. Unit tests with the fake provider, including control-server crash and restart.
5. **The UI and the Admin API** (including the limits), and the browser tests.
6. **DoD.**

**DoD.**
- From the UI on the control server, the codebook A experiment (3 agents) runs on a DigitalOcean worker:
  - the worker is created and checked;
  - the run ends;
  - the evaluation ran on the worker, and the artifacts and results are on the control server;
  - the worker is deleted;
  - the provider lists no Fishbowl server afterwards;
  - the run page shows both costs.
- A 50-agent `mock-busy` scale test on a large worker.
- The control server is killed during a run: on restart, the run is marked failed and the worker is deleted.
- A limit set in the UI is enforced (one worker at most: a second experiment waits), and the UI cannot set a limit above its ceiling.
- The escape tests pass for the worker path.
- On the control server, the owner's existing containers ran throughout, unchanged, and no agent container was ever started there.

### Stage 12+ — Future (not planned in depth)
- **Hardening:** gVisor/Firecracker, firewall for the gateway, DB backup outside the VM.
- **Adapters:** Bober → Hermes → PicoClaw/OpenClaw. Each = image + wrapper + the same escape tests.
- **Advanced behavioral analysis** (v3 §5): automatic detection of who proposed and who adopted an idea, position changes and emergent rules. Partly with an analyst LLM whose output is stored as annotations, not events.
- **Generations and inheritance** (only after milestones B and C): `lineage` (parent_run, parent_agent, inherited_artifact), a cap on inheritance size, story-transmission experiments.
- **Researcher agent:** gets a restricted Admin API token (scope: experiments only, budget cap, human approval for start).
- A template library and an open-source release.

---

## 8. Planned repo structure

```
fishbowl/
├── SPEC.md                 # the spec (v3)
├── PLAN.md                 # this document
├── CLAUDE.md               # principles + working commands
├── pyproject.toml
├── docker-compose.yml      # admin, gateway, networks
├── providers.yaml          # providers, models, prices
├── lab/
│   ├── store/              # schema.sql, db.py, events.py, ledger.py
│   ├── gateway/            # app.py, llm.py, budget.py, messages.py, auth.py
│   ├── admin/              # app.py, routes/, manager.py (state machine)
│   ├── runner/             # docker_runner.py, network.py
│   ├── world/              # shared resources, world events, observation
│   ├── eval/               # evaluator.py
│   └── ui/web/             # the web UI (Preact + htm, vendored, no build step)
├── agent/                  # the minimal agent — standalone package, its own Dockerfile
├── eval_suites/            # tasks + hidden tests
├── infra/                  # VM creation, host nftables, setup guide
├── docs/
│   └── agent-contract.md
└── tests/
    ├── unit/
    ├── integration/        # needs Docker
    └── escape/             # escape tests — must pass before any long experiment
```

## 9. `CLAUDE.md`

Written in stage 0 and kept in the repo root. It holds the non-negotiable principles, the layout, the commands and the rules for changes (including: everything in English).

---

## 10. Main risks

| Risk | Mitigation |
|---|---|
| Scope creep (SPEC: "the main risk") | Milestone A before any multi-agent work; stage 11+ does not open before milestone C |
| Container escape | Dedicated VM, escape tests as a gate, gVisor later |
| Budget overrun | Conservative ledger + a provider-side quota as a second hedge |
| Small hardware (3.4GB RAM) | Concurrency cap, per-container memory limits, run queue, free-memory monitoring; RAM upgrade when we want more agents |
| SQLite as a write bottleneck | WAL + a single writer per process; enough for dozens of agents. Moving to Postgres is possible through the store layer |
| Events not enough to reproduce/understand | Milestone A includes a manual log review before the long run |
| Model non-determinism | N repetitions by default, recording the seed and the limits of reproducibility |

---

## 11. Still to verify

Nothing open blocks stage 0. These are verified during the build:

1. ~~**DeepSeek Flash model name and price**~~ — done (Nov 8): id `deepseek-flash`, official prices in `providers.yaml`. Peak hours are not published; if they are found, price by time of day instead of always peak.
2. **Spending cap at DeepSeek:** if the provider allows an account spending limit or prepaying a small amount, use it as the second hedge (§4.8). If not, load only a small amount into the lab's account.
3. **Actual memory use:** after stage 4, measure how much memory a real agent uses and update the defaults in §6.2.

## 12. Next step: verify stage 0 on the server

Follow `infra/README.md`:
1. `sudo ./host-setup.sh` (installs KVM/libvirt and zram, enables the firewall), then log out and back in.
2. `sudo ./create-vm.sh`
3. Inside the VM: `cloud-init status --wait`, then `./infra/verify-isolation.sh <router-ip> <server-ip>`.
4. Inside the VM: `docker compose up -d --build` and `curl http://127.0.0.1:8000/health`.
