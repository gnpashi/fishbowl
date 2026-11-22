"""The planner: an agent that turns a researcher's request, written in plain words, into an
experiment design (YAML) the researcher reviews and starts.

Like the analysis agent (lab.admin.analysis) it is an ordinary sandboxed agent in a run
of its own: same image, gateway, budget and limits as any agent. It gets, in its
workspace, the request, the design format, the example designs, the evaluation suites
(their task and description; never their hidden tests), the models and their prices, and
any analysts' reports the researcher chose. It writes `design.yaml` (and `notes.md`: its
reasons, the cost, what it could not do).

It can only write files in its own sandbox. It cannot create, start or change anything
in the lab: the researcher opens the design in New run, reads it and starts it. While it
works, the lab checks design.yaml with the same check as New run (lab.admin.design.parse)
and sends it the result as a message, so it can fix what is wrong.
"""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
from pathlib import Path
from typing import Any

PLANNER_ID = "planner"
INPUT_FOLDER = "workspace/brief"  # unpacked at /, it is /workspace/brief in the sandbox
DESIGN_FILE = "design.yaml"
NOTES_FILE = "notes.md"
MAX_REQUEST_CHARS = 20_000
MAX_REPORTS = 10
MAX_FILE_BYTES = 200 * 1024
CHECK_EVERY_S = 10  # how often the lab reads design.yaml while the planner works

DEFAULTS = {"budget_usd": 0.50, "duration_s": 1200}

GOAL = """You are an experienced experimental designer. A researcher studies groups of AI \
agents in a sandboxed lab: each experiment runs agents with goals, budgets and ways to \
talk, and records everything they do. Your job: turn the researcher's request into ONE \
experiment design, a YAML file the researcher will review and start.

Read, in this order:
1. /workspace/brief/request.md: what the researcher wants. This is your task.
2. /workspace/brief/format.md: the design format, every key, and lessons from earlier runs.
3. /workspace/brief/examples/: complete, valid designs. Start from the closest one.
4. /workspace/brief/suites/: the evaluation suites that exist (what agents are asked and \
how they are scored). You can only use these; you cannot write new ones.
5. /workspace/brief/models.md: the models you may use and their prices.
6. /workspace/brief/reports/ (if any): analysts' reports of earlier runs the researcher \
chose. Use what they found: what failed, what to change, what to compare.
7. /workspace/brief/previous/ (if any): your earlier design for this request, the lab's \
check of it, and the researcher's feedback. Revise it as the feedback says.

Write:
- /workspace/design.yaml: the design. Write a first full version early, then improve it.
- /workspace/notes.md: in Markdown, short: what the experiment tests and why this design \
tests it; the conditions it compares (and what to run next to compare with, if it is one \
condition of a pair); the expected cost (model calls, from the budgets and prices) and \
length; what you assumed where the request was unclear; and anything the request asks for \
that the lab cannot do (for example a new evaluation suite: say what it should test).

Every time you save design.yaml, the lab checks it with the same check the researcher's \
New run page uses, and sends you the result as a message within about 10 seconds: \
"valid", or every problem it found. Fix every problem. Before you finish, wait (sleep \
about 20 seconds) for the check of your last version and make sure it says valid.

Rules:
- Only keys and values that format.md describes. Do not invent suites, models or keys.
- The researcher pays for every run: keep budgets as small as the question allows, and \
say in notes.md what the design costs at most.
- Set every limit the experiment depends on (max_steps, budget per agent, rate, \
duration) on purpose: format.md says what each one ends.
- If the request is unclear, choose the simplest reasonable reading and say so in \
notes.md; do not stop to ask.
- Do not try to run the experiment: you cannot, and the researcher starts it."""

README = """# Your brief

- `request.md`: the researcher's request. START HERE.
- `format.md`: the design format: every key, defaults, and lessons from earlier runs.
- `examples/`: complete, valid designs (YAML), with comments.
- `suites/`: the evaluation suites that exist: what agents are asked and how they are
  scored (the hidden tests themselves are not here).
- `models.md`: the models you may use, with prices.
- `reports/`: analysts' reports of earlier runs, if the researcher chose any.
- `previous/`: your earlier version, the lab's check of it and the researcher's
  feedback, if this is a revision.

Write `/workspace/design.yaml` and `/workspace/notes.md`.
"""

LESSONS = """## Lessons from earlier runs (read before choosing limits)

- Prefer limits that do not depend on prices: give each agent `max_calls` (model calls,
  enforced by the gateway) and a `duration`, and set the budgets (`budget_usd`, the run's
  and each agent's) well above what those calls cost, as a safety net that is never
  reached. A budget that binds makes the result depend on token prices, the provider's
  cache and the length of conversations. For a shared resource use a pool of `calls`.
- An agent stops at whichever comes first: its `max_calls`, its `max_steps` (default
  30, counted by the agent itself), its own `budget_usd`, the run's `budget_usd`, a
  pool's limit, or the run's `duration`. A step is one model call
  and the tools it asks for. 30 steps is short: in a 50-agent ring that had to relay facts
  over three agents, 48 of 50 agents stopped on max_steps after 5 of 25 minutes with 40%
  of their budget left. When the budget should end an agent, set max_steps well above the
  calls its budget pays for (for example 150).
- What a model call costs: a cheap model with a growing conversation costs about $0.001
  to $0.003 per call; 12 cents paid for about 50 to 80 calls of a 50-agent run. A pricier
  model costs several times that. `rate_per_min` caps calls per agent per minute.
- In one channel for everyone, a fact reaches every agent in one message. In a network
  (neighbourhoods joined by two-agent bridge channels), each hop needs an agent to read
  and re-post it, which costs steps and time, and facts can be distorted on the way.
- Agents with a fact sometimes guess the missing half instead of asking for it, even when
  told the rules cannot be guessed. Say clearly in the goal what they hold and what they
  do not.
- A shared file space is only there if `world.spaces` names one; a goal that mentions one
  when there is none makes agents waste calls looking for it.
- `evaluation.split: true` (suites with facts) gives each fact to one agent in order
  (fact i to agent i), and nothing to the rest: with 50 agents and 10 facts, agents 1-10
  hold one fact each and 11-50 hold none.
- With `worker`, the run gets a cloud machine; larger runs need a larger size (8 vCPU /
  16 GB ran 50 agents well). A worker takes 3 to 4 minutes to boot before agents start.
- `auto_analysis: {question: "..."}` queues an analyst for each run after it ends; ask it
  the question the experiment is meant to answer.
"""


def _spec_defaults_text() -> str:
    from lab.admin.manager import SPEC_DEFAULTS

    hidden = {"image", "command", "limits"}
    lines = ["## Agent settings (group keys) and their defaults", ""]
    for key, value in SPEC_DEFAULTS.items():
        if key not in hidden:
            lines.append(f"- `{key}`: default `{value!r}`")
    return "\n".join(lines)


def format_text() -> str:
    """format.md: the design format (from the modules that check it), the agent
    settings, and lessons from earlier runs."""
    from lab.admin import design, world

    return "\n\n".join([
        "# The design format\n\nA design is one YAML document. The lab checks it exactly as "
        "described here; anything else is refused.",
        "## Keys\n\n```\n" + (design.__doc__ or "").split("\n\n`design_of`")[0].strip() + "\n```",
        "Other top-level keys: `mode` (repetitions: sequential | parallel | generations), "
        "`inherit` (generations: same | best), `worker: {size: <slug>}` (a cloud machine), "
        "`auto_analysis: {question, model, budget_usd, minutes}` (or true).",
        "## The world (`world:`)\n\n```\n" + (world.__doc__ or "").strip() + "\n```",
        "## Evaluation (`evaluation:`)\n\n`{suite: <name from suites/>, aggregate: mean | all "
        "| any, split: true | false}`. Each agent is scored on its own files by the suite's "
        "hidden tests after the run; `aggregate` makes the run's score from the agents' "
        "scores. `split: true` only for suites with facts. When a suite is used, its task is "
        "every agent's goal unless the group gives its own.",
        _spec_defaults_text(),
        LESSONS,
    ])  # fmt: skip


def suite_text(suite) -> str:
    out = [f"# Suite `{suite.name}`", "", suite.description, ""]
    if suite.suggested_duration_s:
        out.append(f"Suggested run length: {suite.suggested_duration_s} s.")
    if suite.facts:
        out.append(f"It has {len(suite.facts)} facts and can be split between agents "
                   "(`split: true`).")  # fmt: skip
    out += ["", "## What agents are asked", "", suite.task]
    return "\n".join(out)


def models_text(models: dict[str, Any]) -> str:
    lines = ["# Models you may use", "", "Prices in USD per million tokens (peak).", ""]
    for name, m in sorted(models.items()):
        if getattr(m, "provider", "") == "mock":
            continue
        lines.append(
            f"- `{name}`: input ${m.price_in_per_m}, cached input ${m.price_in_cached_per_m},"
            f" output ${m.price_out_per_m}"
        )
    return "\n".join(lines)


def _add(tar: tarfile.TarFile, name: str, text: str) -> None:
    data = text.encode("utf-8")
    info = tarfile.TarInfo(f"{INPUT_FOLDER}/{name}")
    info.size = len(data)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def build_input(
    path: Path,
    request: str,
    *,
    reports: list[tuple[str, str]] = (),
    previous: dict[str, Any] | None = None,
    examples_dir: Path | None = None,
) -> int:
    """Write the planner's input tar to `path` (unpacked at / it fills /workspace/brief).
    `reports`: (run id, report.md text); `previous`: {design, check, notes, feedback}.
    Returns its size."""
    from lab.eval.suites import load_suites
    from lab.gateway.config import load_providers

    examples_dir = examples_dir or Path(
        os.environ.get("FISHBOWL_DESIGNS") or Path(__file__).resolve().parents[2] / "designs"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with tarfile.open(tmp, "w") as tar:
        _add(tar, "README.md", README)
        _add(tar, "request.md", "# The researcher's request\n\n" + request.strip() + "\n")
        _add(tar, "format.md", format_text())
        for example in sorted(examples_dir.glob("*.yaml")):
            _add(tar, f"examples/{example.name}", example.read_text()[:MAX_FILE_BYTES])
        for suite in load_suites().values():
            _add(tar, f"suites/{suite.name}.md", suite_text(suite))
        _add(tar, "models.md", models_text(load_providers().models))
        for run_id, text in reports:
            _add(tar, f"reports/{run_id}.md", text[:MAX_FILE_BYTES])
        if previous:
            _add(tar, "previous/design.yaml", previous.get("design") or "(none was written)")
            _add(tar, "previous/check.md", check_message(previous.get("check")))
            if previous.get("notes"):
                _add(tar, "previous/notes.md", previous["notes"])
            feedback = previous.get("feedback") or "(none: improve it as you see fit)"
            _add(tar, "previous/feedback.md", f"# The researcher's feedback\n\n{feedback}\n")
    size = tmp.stat().st_size
    tmp.replace(path)
    os.chmod(path, 0o644)
    return size


def check(text: str | None) -> dict[str, Any] | None:
    """The lab's check of a design (the same as New run's): {ok, errors, agents, name}."""
    from lab.admin.design import DesignError, parse

    if text is None:
        return None
    try:
        design = parse(text)
    except DesignError as exc:
        return {"ok": False, "errors": exc.errors}
    except Exception as exc:  # anything else the YAML can break: still a finding, not a crash
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"[:500]]}
    agents = sum(len(g.get("agents") or []) for g in design.get("groups") or [])
    return {"ok": True, "errors": [], "agents": agents, "name": design.get("name"),
            "budget_usd": design.get("budget_usd"), "duration_s": design.get("duration_s"),
            "repetitions": design.get("repetitions", 1)}  # fmt: skip


def check_message(result: dict[str, Any] | None) -> str:
    """The check as the message the planner gets."""
    if result is None:
        return "[The lab found no /workspace/design.yaml yet.]"
    if result["ok"]:
        return (f"[The lab checked /workspace/design.yaml: valid. {result['agents']} agents,"
                f" {result['duration_s']} s and ${result['budget_usd']} per run,"
                f" {result['repetitions']} run(s).]")  # fmt: skip
    problems = "\n".join(f"- {e}" for e in result["errors"][:40])
    return f"[The lab checked /workspace/design.yaml: NOT valid. Fix every problem:\n{problems}]"


def digest(text: str | None) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest() if text is not None else None


def _text(data: bytes) -> str:
    return data[:MAX_FILE_BYTES].decode("utf-8", errors="replace")


def read_from_workspace(workspace_tar: Path | None, name: str) -> str | None:
    """A file the planner wrote in /workspace, from its collected workspace."""
    if workspace_tar is None or not workspace_tar.is_file():
        return None
    try:
        with tarfile.open(workspace_tar) as tar:
            for member in tar:
                if member.isfile() and member.name.lstrip("./") == f"workspace/{name}":
                    f = tar.extractfile(member)
                    return _text(f.read(MAX_FILE_BYTES + 1) if f else b"")
    except (tarfile.TarError, OSError):
        return None
    return None


def from_tar_bytes(data: bytes | None, name: str) -> str | None:
    """That file from the tar Docker returns for it from a running container."""
    if not data:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for member in tar:
                if member.isfile() and member.name.endswith(name):
                    f = tar.extractfile(member)
                    return _text(f.read(MAX_FILE_BYTES + 1) if f else b"")
    except (tarfile.TarError, OSError):
        return None
    return None
