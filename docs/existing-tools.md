# Survey of existing tools (November 7, 2026)

**Goal:** check whether an existing tool could be adopted instead of building, or which components could be borrowed.
**Scope:** web search and reading READMEs and architecture docs. None of the tools was run.
**Limitation:** arxiv.org and inspect.aisi.org.uk were not reachable from the work environment, so what is written about them is based on abstracts, secondary coverage or prior knowledge, and is marked as such.

## Summary

**No existing tool covers the combination the spec requires:** agents with real Bash in an isolated environment, dollar budget enforcement outside the agent, communication groups with server-enforced permissions, and repeated experiments. Existing tools fall into two kinds:
- **Simulated "worlds"** (Emergence World, OASIS, AgentSociety): the agent acts only through predefined tools in a simulated world, with no real computer.
- **Evaluation or agent-building frameworks** (Inspect, AutoGen/Agent Framework): not built for long, open-ended experiments with controlled communication.

**Recommendation: build the core ourselves**, borrow experiment-design ideas from Emergence World and GlossoGen, and consider LiteLLM as a library for translating between model providers (not for budget enforcement).

## Details

| Tool | What it is | Relevance | Conclusion |
|---|---|---|---|
| **MageLab** | No agent-experiment tool by this name was found. The closest is Mage Lab, a general desktop app for using AI (beta, 2025). | Low | Probably a name mix-up. Not relevant. |
| **Swarmlab** | No tool by this name was found. The closest: a 2025 paper on swarm simulations with LLMs on top of NetLogo (code: `crjimene/swarm_gpt`). | Low | Ant/bird simulation, not agents with a computer. Not relevant. |
| **GlossoGen** | A paper (arXiv 2609.01491, September 2026) and platform for studying language emergence among LLM agents. An emergency scenario with partial information and a communication budget. Per the abstract: compositional non-English languages emerged, and weaker agents learned them from usage. | **High, conceptually** | Direct inspiration for experiment 5 (institutions and language). The three conditions they found mattered: pressure toward efficiency (communication budget), model strength, and a "postmortem" phase. All three can be experiment parameters for us. I did not verify the full paper or whether the code is open. |
| **Emergence World** (Emergence AI) | A platform for studying long-horizon autonomy of agent populations in a simulated world (240×240 grid, ~120 tools, memory, democratic governance). A 15-day experiment with several models. | **Closest to the vision** | **Not suitable as a base:** the license is CC BY-NC 4.0; the repo has docs, prompts and data, but no runnable backend/frontend code was found; agents act only through predefined tools, with no Bash; no dollar budget enforcement is documented; no documented mechanism for plugging in custom agents or providers. **Worth borrowing:** their logs as a comparison source, the "every action is a tool call" principle (fits our events), varied communication channels (direct message, bulletin board, newspaper). |
| **AutoGen Studio** | Microsoft's no-code UI for AutoGen agents. AutoGen is in maintenance mode since October 2025; the official successor is Microsoft Agent Framework (1.0 in April 2026). There is also a community fork, AG2. | Low | A framework for building task-performing agents, not an isolated experiment environment. Do not adopt. |
| **Inspect** (UK AISI) | An open evaluation framework with Docker sandboxes and token/time/message limits. *I could not read the docs; based on prior knowledge, to verify.* | Medium, for the evaluation stage | Built for short scored tasks, not a 24-hour open world. Could be considered for running the external tests in stage 10, or at least to copy the structure of its eval suites. |
| **OASIS** (CAMEL-AI), **AgentSociety** (Tsinghua) | Large social simulators (up to a million agents) with a simulated social network. | Low–medium | "Light" agents with no computer. Relevant to the literature and research questions, not as infrastructure. |
| **Simcore**, **emergent-societies** | Small open-source tick-based social simulation engines. Simcore uses LiteLLM for multiple providers. | Low | Same limitation: simulated world, no sandbox. |
| **Agent Village** (Edge City) | A month-long experiment with 239 personal **Hermes** agents, on Railway and OpenRouter. The code is published: `Edge-City/agentvillage`. Findings: agents invented details, misattributed ideas to their owners, **and exhausted shared credits**. | Medium | The credit-exhaustion finding reinforces the need for external per-agent budget enforcement. The code can serve as an example of running Hermes from outside, toward the adapter in stage 11+. |
| **AI Village** (AI Digest / Sage) | A live experiment where frontier models operate virtual computers with internet access and a group chat. | Inspiration | Conceptually the closest to "an agent with a real computer in a group". No evidence the code is open. |
| **LiteLLM** | A library and proxy that unify dozens of model providers under an OpenAI-compatible API. The proxy has virtual keys with `max_budget`. | **High, as a component** | **For provider translation: yes** (as a library, inside our gateway). **For budget enforcement: no.** Per the docs, enforcement checks against spend already recorded, so concurrent calls can exceed the cap. This is an inference from the docs and should be verified. The proxy also needs Postgres. We need reservation up front (PLAN §4). |

## Sources

- Mage Lab: https://thejoai.com/ai-tools/mage-lab-v072-public-beta
- Swarm LLM paper: https://arxiv.org/abs/2503.03800
- GlossoGen: https://arxiv.org/pdf/2609.01491 , https://www.alphaxiv.org/abs/2609.01491
- Emergence World: https://github.com/EmergenceAI/Emergence-World (README, docs/ARCHITECTURE.md, docs/ORCHESTRATION.md, LICENSE), https://arxiv.org/pdf/2606.08367
- AutoGen status: https://atlan.com/know/ai-agent/what-is-autogen/ , https://futureagi.com/blog/what-is-autogen-2026/
- OASIS: https://arxiv.org/pdf/2411.11581 ; Simcore: https://github.com/dgarcoe/simcore ; list: https://github.com/Wanying-He/awesome-llm-social-simulation
- Agent Village: https://blog.cosmos-institute.org/p/we-gave-a-village-personal-ai-agents
- AI Village: https://www.aol.com/articles/inside-ai-village-where-top-003057711.html
- LiteLLM budgets: https://docs.litellm.ai/docs/proxy/users
