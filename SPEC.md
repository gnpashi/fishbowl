# Agent Lab — Initial Specification Conversation Summary

**Date:** November 7, 2026
**Status:** Idea and initial planning, before implementation

> Translated from the Hebrew original (v3). The content is unchanged.

## The vision

Build an **AI agent experimentation lab**: a convenient system for creating several agents, giving them goals and prompts, dividing them into communication groups, running them in isolated environments, examining the results and comparing them. In the future it could be used to study evolution, cooperation and culture among agents — and perhaps be released as an open tool after the first experiments.

The goal is not just a system that runs agents on useful tasks, but an **experimental tool** for asking questions about their behavior and testing them in a repeatable, measurable way.

## Decisions and directions that came up

- Start small, but design an architecture that can be extended later.
- Build a **simple, convenient Web UI**, and expose the same capabilities through an **API**.
- The core that manages experiments will be relatively deterministic software, **with no dependence on a managing AI agent**.
- Later, a **researcher agent** could be added that designs experiments, runs them through the API, analyzes results and proposes next steps — subject to approval and limits.
- Support a minimal built-in agent, and later external agents through adapters (e.g. Bober, Hermes, PicoClaw and OpenClaw). These are compatibility goals, not capabilities already implemented.
- Do not build a full evolution system up front: first build a flexible experiment engine; generations and selection can be built on top of it.

## Desired workflow in the Web UI

1. **Create an agent:** name, type/implementation, model, system prompt, goal, budget and resources.
2. **Create more agents:** independent settings for each, and the option to save templates for reuse.
3. **Define communication:** groups or channels; for example, two agents that can talk to each other and a third isolated agent. Separation is enforced by the system, not only by verbal instruction.
4. **Define an experiment:** individual and group goals, duration, stop conditions, resources and total budget.
5. **Define evaluation:** which tests will run, who evaluates whom, which scores or metrics are recorded, and how agent evaluations are weighted against external tests.
6. **Run and monitor:** watch actions, messages, costs, progress, errors and status; stop or pause an agent or an experiment.
7. **Results:** comparison between agents and experiments, timeline, logs, metrics and a summary report.

## The minimal built-in agent

The intent is a small, simple Python agent, without the complexity of large agent systems:

- A **model → action → result → model** loop.
- Settings for identity, model, prompt, goal and budget.
- One main tool: **Bash**, through which it can work with files, run programs and write code inside the isolated environment.
- A messaging mechanism through the lab's communication service, to enable groups and permissions.
- Basic memory/action history and activity reporting to the experiment manager.
- The first version need not allow modifying the agent engine itself; self-modification is a type of experiment that can be enabled later.

**Important distinction:** Bash enables many capabilities *within the allocated environment*, but must not grant permissions on the host server or over other agents.

## Proposed architecture

- **Backend/API:** manages experiments, agents, budgets, messages, permissions, metrics and results.
- **Web UI:** defining and running experiments and watching them in real time.
- **Runner/Orchestrator:** creates a separate runtime environment per agent, starts and stops it, and collects events.
- **Sandbox:** containers or stronger isolation depending on the threat model. For running free, untrusted code, consider an isolated VM in addition to containers; Docker alone is not a perfect security boundary.
- **Model API gateway:** keeps keys outside agent environments, meters usage and enforces quotas and limits.
- **Message broker:** routes messages according to groups and permissions, and records who talked to whom.
- **Storage:** experiment definitions, events, logs, artifacts, results, versions and relations between generations. SQLite may be enough to start.
- **Evaluation engine:** automatic tests and agent evaluations, with the option to hide identities to reduce bias.
- **Adapters:** a uniform interface for the built-in agent and external implementations.

Design principle: every major action in the UI is also available through the API, so that in the future an AI researcher can use it without direct admin access to the server.

## Experiments that came up in the conversation

### 1. A free agent for 24 hours

A copy of Bober in an isolated environment gets an open-ended instruction: choose goals, explore, create tools, modify its own code and document what it did. The discussion was to start with **DeepSeek Flash** and an experiment budget of about **$5**, with external enforcement. The goal is to see what it chooses to do, not to guarantee improvement.

### 2. Agent evolution

Several copies start from the same base, get time and resources to improve themselves, and are then tested. Judge agents can evaluate blindly, but the decision must also rely on **objective external tests**: success on new tasks, reliability, cost, time and so on. Selected versions continue to the next generation.

### 3. Culture and inheritance

Each generation leaves knowledge to the next: documents, code, rules or summaries. The transferred knowledge can be limited (e.g. 1,000 words) to examine what is kept, changed or lost across generations.

### 4. Communication vs. isolation

Compare agents working alone with agents that share information, with other conditions similar. Examine whether communication improves results or only increases costs.

### 5. Emergence of institutions and language

Give agents shared resources and see whether they develop allocation rules, role division, conventions and shorthand. Crises or new agents can be added to see how behavior changes.

### 6. Passing stories between generations

The first generation receives information about an event; each generation passes only its own version to the next. At the end, compare with the original and look for distortions, omissions and recurring patterns.

## What makes this a lab and not just running bots?

- The ability to **clone an experiment** and change one variable.
- Preserving conditions: model and version, prompt, tools, time, budget, communication settings and code version.
- **Tests not controlled by the competitors**; peer evaluations are an additional data point, not proof of performance.
- Comparison between groups, metrics and logs, including negative results.
- Ideally run several repetitions and account for randomness and costs.
- The ability to export data and a report from which the experiment can be reproduced.

## Security and control

Since agents may run Bash and download code:

- Run copies, not the original installations.
- Restrict access to the home network, the host system, keys and other services.
- Define controlled access to the internet and package repositories; a proxy alone does not guarantee read-only browsing.
- Enforce CPU, RAM, disk, process, time and cost limits **outside the agent**.
- Keep logs and backups outside the agent's writable environment.
- Allow external stopping, version rollback and handling of crash loops.
- Start with a short, controlled run and verify that isolation works before a long autonomous experiment.

## Existing software mentioned for review

- **AutoGen Studio** — an example of a UI for defining agents and workflows; check its maintenance status and current alternatives.
- **MageLab** — mentioned as a possible tool for managing agents; verify the project's identity and capabilities before relying on it.
- **Swarmlab** — mentioned in the context of simulations and multi-agent experiments; details need verification.
- **GlossoGen** — mentioned in the context of agent communication and culture; details need verification.

**Note:** the names and descriptions of the tools came up in the conversation but were not verified while preparing the summary. Do not treat them as an established market survey.

## MVP — recommended first version

1. Web UI and API for creating an experiment and agents.
2. A minimal Python agent with Bash and model calls.
3. An isolated runtime environment per agent.
4. Communication groups with permission enforcement.
5. Prompt, goal, model, time and budget settings per agent.
6. A simple external test and a results comparison screen.
7. Real-time activity log, messages, costs and status.
8. Start / Pause / Stop buttons, and an external stop mechanism.

**Possible opening experiment:** three agents, two in a communication group and one isolated; all get a similar task and are tested with the same tests. Then the experiment can be cloned, changing only the communication structure.

## Future development

- Adapters for Bober, Hermes, PicoClaw and OpenClaw.
- A library of agent and experiment templates.
- Generations, inheritance, mutations, selection and family trees.
- A communication graph and interactive timeline.
- A researcher agent that proposes, runs and analyzes experiments through a restricted API.
- Automatic research reports and data export.
- Release as an open-source tool, if it proves useful.

## Open questions for planning with Claude Code

- What is the shared API contract for the different agent types?
- Will the MVP run Docker inside a dedicated VM, or another isolation mechanism?
- How do we define a reproducible external test?
- How do we represent communication groups and permissions flexibly?
- What event and data model will enable comparing experiments and generations?
- How do we prevent budget overruns when the cost of calls is not known in real time?
- What is the minimal UI scope that lets us start running experiments quickly?

## Implementation recommendations (feedback after the summary)

**The main risk is scope.** Even the MVP above is a large project, and Claude Code tends to build everything broad and shallow when given all the requirements at once. The following recommendations aim to narrow and sharpen.

### 1. The real MVP: the 24-hour experiment

Start with one agent in one container, a gateway that enforces the budget, an event log and a stop button. This experiment tests the critical parts — isolation, budget and logs — before building groups, evaluation and a full UI.

### 2. The event model first

A single `events` table that is only appended to (append-only):

```
ts | experiment_id | run_id | agent_id | type | payload (JSON)
```

The live log, costs, timeline, comparisons and reproduction are all derived from it. If it is right, the UI is mostly a view on top of it.

### 3. Minimal agent contract (answering the API contract question)

The agent communicates with the lab **only** over HTTP:

- `POST /llm` — an OpenAI-compatible proxy; the keys stay outside the container.
- `GET/POST /messages` — sending and receiving messages; the server enforces groups and permissions.
- `POST /report` — reporting progress, status and artifacts.

The container has no network other than this address. So permissions are enforced on the server, and an adapter for an external agent (Bober, Hermes, etc.) is mainly a `base_url` redirect.

### 4. Budget enforcement (answering the budget overrun question)

- Before every call, the gateway **reserves** the maximum possible cost (from `max_tokens` and the model's pricing).
- After the call returns, it updates to the actual cost and releases the difference.
- When the balance is insufficient, the call is rejected.

This way there is no overrun even when the cost is not known in advance.

### 5. Isolation (answering the isolation mechanism question)

- Docker on a **dedicated VM**, not on the home computer.
- `--network none` or an internal network that reaches only the lab's API.
- CPU, memory, disk and process-count limits (`--cpus`, `--memory`, `--pids-limit`).
- A non-root user and a filesystem with minimal permissions.

### 6. Evaluation and repetitions

- Start with tasks that have **hidden automatic checks**, e.g. coding tasks with tests the agent cannot see.
- One run of three agents proves nothing about communication vs. isolation. Repetitions are needed, so build in from the start **running the same experiment N times** with a seed and full documentation of conditions.

### 7. Proposed stack

- Backend: FastAPI + SQLite + Docker SDK for Python.
- UI: minimal (HTMX or a small React app); read-only at first.
- No separate message broker at first: the API itself serves as the broker.

### 8. Working with Claude Code

- Keep this document in the repo as `SPEC.md`.
- Write a short `CLAUDE.md` with the non-negotiable principles:
  - All enforcement (budget, network, permissions) is external to the agent.
  - Every action is recorded as an event.
  - No API keys inside containers.
  - Every UI capability is also available through the API.
- Build in stages, each working end to end before moving to the next:
  1. Model gateway with budget enforcement
  2. Container runner
  3. Minimal Python agent
  4. Events table and logs
  5. Read-only UI
  6. Communication groups
  7. Evaluation engine
- **Escape tests:** an agent that tries to reach the internet, exceed the budget or send a message to an isolated agent. The test passes only if the attempt fails.

### 9. Existing tools

Verify MageLab, Swarmlab and GlossoGen (and current alternatives) before relying on them or deciding to build from scratch.

---

**Summary sentence:** Agent Lab is a platform for controlled experiments with AI agents — starting with creating, connecting and evaluating several agents through a Web UI and API, and later studying evolution, culture, and agents that design experiments on other agents.

---

# v3 additions — conclusions from a critical reading (November 7, 2026)

> **Version note:** all v2 content above is kept unchanged. The following sections are additions only: conceptual distinctions, recommendations and caveats that came up in the critical reading. They are not decisions already made and not experiment results.

## 1. Defining Agent Lab's identity

The proposed distinction is between a multi-agent system whose purpose is to perform tasks efficiently, and an **environment for experiments in agent behavior**. The research question is not only "how do agents succeed at a task?" but also "what happens when agents are given an environment, resources, freedom of action and the ability to communicate?". This differentiation is a product and research hypothesis, not a verified claim that no similar tools exist on the market.

## 2. An open experiment before evolution

Consider an experiment where several agents get a Linux environment, a budget, safety limits and the ability to communicate, but no well-defined performance goal. Examine whether they choose goals, create tools, divide roles, or fall into unproductive loops. A negative result is also data.

**Interpretive caveat:** the appearance of a shared language, rules or division of labor does not by itself prove the formation of culture or institutions; it may be reproduction of patterns learned in training. Control conditions and careful analysis are needed.

## 3. Further narrowing the opening version

Despite the broad MVP list in v2, one could start with a single end-to-end flow: a minimal Web UI for start/stop and viewing; an experiment manager in FastAPI; one Python agent in an isolated environment; and event logging in SQLite. First prove that you can run an agent, record what it did, enforce limits and stop it from outside; only then add agents and communication. This is a suggested prioritization, not a change to the original requirements list.

## 4. Two technical caveats for planning

- **HTTP and isolation:** restricting the agent to the lab's API is not enough on its own to guarantee isolation. Separate the agent's restricted entry point from internal management services, and check permissions, access paths and failure cases. Adapting Hermes or Bober may take more than swapping `base_url`, e.g. adapting tools, messages and lifecycle.
- **Budget:** reserving cost before a model call is the right direction, but a no-overrun guarantee also depends on reliable token limits, current pricing, concurrency, retries and a safety margin. This should be tested in practice.
- **Security boundary:** when running untrusted code, consider an isolated VM as the main security boundary, and do not rely on Docker alone.

## 5. A behavioral observation layer, beyond success metrics

Store raw events in a way that does not depend on interpretation, and allow qualitative analysis after the fact. Example questions: who initiated communication, who proposed a goal and who adopted it, whether an agent changed position because of another, whether rules emerged that were not defined, and whether mistakes repeated. Some questions can be measured automatically; others require reading transcripts or separate analysis. It is important to separate **observation** from **interpretation**.

## 6. Control groups for cooperation experiments

A proposed comparative experiment:

| Group | Conditions |
|---|---|
| A | Three agents that can communicate |
| B | Three isolated agents |
| C | One agent with the same total budget |

Compare on the same tasks or environments, document conditions, run several repetitions and compare success, cost and time. Distinguish an advantage that comes from communication from one that comes from budget or number of agents. A result from a single experiment is not enough to generalize, and the effect of communication may vary by task type.

## 7. Two experiment modes on the same infrastructure

- **Directed experiments:** a defined task, clear metrics and comparison groups; e.g. testing whether communication improves problem solving.
- **Open experiments:** an environment, resources and basic rules with no dictated outcome; e.g. testing whether a division of labor emerges.

These are two different kinds of research, but both can be supported by the same experiment engine. The first is easier to evaluate quantitatively; the second is better suited to observing unexpected behavior.

## 8. Defer the evolution mechanism until there is reliable experimental infrastructure

Before building generations and selection, decide what is inherited — code, prompt, memory, tools or strategies — and define success in a way that does not encourage gaming the scoring mechanism. Defer implementation until isolation, documentation, reproduction and evaluation work well.

## 9. An open focus question

Is the main goal a **tool for comparing AI agent performance**, or a **small experimental world where agents act, communicate and may surprise us**? A shared infrastructure can be designed, but the answer will affect the development order, the kinds of metrics and the first experiments. The impression from the reading is that the second direction is the more distinctive concept; this is a recommendation for discussion, not a decision.
