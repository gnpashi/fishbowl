"""The analysis agent: an agent that studies a finished run and writes a report.

It is an ordinary sandboxed agent in a run of its own (same image, gateway, budget and
limits as any agent), started after the studied run has ended, so the studied run's
agents can never see it. It gets a copy of the run's export in its workspace (read-only
in effect: a copy; the lab's database and files are out of its reach) and writes
`report.md`. The lab, not the agent, checks the report's citations: every `[event N]`
must be an event of the studied run.
"""

from __future__ import annotations

import io
import os
import re
import tarfile
from pathlib import Path
from typing import Any

from lab.admin.export import _write_export

ANALYST_ID = "analyst"
INPUT_FOLDER = "workspace/run"  # unpacked at /, it is /workspace/run in the sandbox
MAX_INPUT_BYTES = 300 * 1024 * 1024  # the sandbox's disk is 1 GB by default
MAX_REPORT_BYTES = 200 * 1024
# [event 12], and the lists a model naturally writes: [event 12, 15, 20] (words after the
# ids are allowed: "[event 12, 15 in every run]").
CITATION = re.compile(r"\[events?\s+#?(\d+(?:\s*(?:,|and|&)\s*#?\d+)*)[^\]]*\]", re.IGNORECASE)

DEFAULTS = {"model": "deepseek-flash", "budget_usd": 0.10, "duration_s": 900}
# Without a budget given, an analysis of a bigger run gets more: its record is longer (the
# two analysts of the 50-agent round-2 runs spent $0.10 in about 25 calls and never wrote
# report.md).
BUDGET_PER_AGENT_USD = 0.01
MAX_DEFAULT_BUDGET_USD = 1.00


def default_budget(agents: int) -> float:
    """The default budget of an analysis of runs with this many agents in all."""
    budget = DEFAULTS["budget_usd"] + BUDGET_PER_AGENT_USD * agents
    return round(min(MAX_DEFAULT_BUDGET_USD, budget), 2)


GOAL = """You are a careful research assistant. A recorded session of one or more AI \
agents is in /workspace/run (read /workspace/run/README.md first). Study it and write \
a report to /workspace/report.md, in Markdown.

Start with /workspace/run/task.md: what the agents were told and how success is judged. \
Say, for each agent and for the whole session, whether it did what it was asked, and on \
what evidence (the evaluation result, and what the agent actually produced).

Rules:
- Every factual claim cites the events it rests on, as [event N] with the event's id \
(the "id" field in events.jsonl), one id per bracket: [event 12] [event 15]. Claims you \
cannot cite are marked "(not verified)".
- Verify before you claim: count, measure and check with code (python3, jq is not \
installed) over events.jsonl and the other files, not by eye. Put the commands or \
scripts you used under a final "## Checks" heading, with their output.
- Distinguish what happened from your interpretation of it.
- Write the report early and improve it; if time or budget runs out, what is in \
report.md is what counts. Every tool result says how much time and budget you have \
left: write a first full report.md before half of either is gone, and once only a few \
model calls are left, stop exploring and finish report.md.

The report has: a summary (5 lines at most); what each agent did; how they interacted \
(messages, shared files), if they did; what went well and what went wrong, and why; \
anything surprising; and the Checks section."""

README = """# The recorded session

- `task.md`: START HERE: what each agent was told (its first messages, verbatim) and how \
success is judged (the evaluation, each agent's result). "Success" means doing what the \
agents were asked, which that file says.
- `run.json`: the run: its state, times, budget spent, agents, evaluation result.
- `snapshot.json`: every condition, frozen when the run was created: the agents' \
specs (goal, model, budget), channels, the world, the evaluation.
- `events.jsonl`: every recorded event, one JSON object per line, oldest first: \
`id`, `ts`, `type`, `source`, `agent_id`, `payload`. Main types: `llm.request` (only \
the messages new in that call: a tool's result reaches the model here, as a "tool" \
message) and `llm.response` (the model's answer and the tool calls it asked for, \
tokens, cost), `llm.error` / `llm.rejected`, `budget.*`, `agent.report` (progress \
notes), `message.sent` / `message.read` / `message.rejected`, `file.written` / \
`file.read` / `file.deleted` (shared files), `agent.*` (container start and exit, \
restarts, resource samples), `run.state_changed`, `world.event`, and `eval.*` (the \
hidden tests, run after the session: the agents never saw them).
- `summary.json`: the lab's summary of the run computed from the events.
- `workspaces/*.tar`: each agent's files at the end (`tar -xf` them somewhere).
- `shared/`: shared file spaces (each file's last version, and versions.json).
- `annotations.json`: the researcher's notes on events, if any.

Event ids are global: they are not 1, 2, 3... within this session. Cite them as \
[event N].
"""


def build_input(
    path: Path,
    runs: list[tuple[dict, dict, str]],
    artifacts_root: Path,
    readme: str = README,
    readme_at: str = INPUT_FOLDER,
) -> int:
    """Write the analysis agent's input tar to `path`: a README, and each run's export in
    its folder ((run, snapshot, folder) in `runs`). Returns its size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with tarfile.open(tmp, "w") as tar:
        info = tarfile.TarInfo(f"{readme_at}/README.md")
        data = readme.encode()
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for run, snapshot, folder in runs:
            _write_export(tar, run, snapshot, folder, artifacts_root, path.parent)
    size = tmp.stat().st_size
    if size > MAX_INPUT_BYTES:
        tmp.unlink()
        limit = MAX_INPUT_BYTES // 2**20
        raise ValueError(f"the export is {size // 2**20} MB; an analysis agent can get {limit} MB")
    tmp.replace(path)
    os.chmod(path, 0o644)
    return size


EXPERIMENT_FOLDER = "workspace/experiment"  # one folder per run inside

EXPERIMENT_GOAL = """You are a careful research assistant. /workspace/experiment holds the \
recorded sessions of every ended run of one experiment: the same conditions, run several \
times (read /workspace/experiment/README.md first, then one folder per run; each run's \
task.md says what its agents were told and how success is judged). Study them TOGETHER \
and write a report to /workspace/report.md, in Markdown. Say whether each run did what its \
agents were asked, and on what evidence.

Rules:
- Every factual claim cites the events it rests on, as [event N] with the event's id (the \
"id" field in events.jsonl; ids are global, so the run is not needed), one id per bracket: \
[event 12] [event 15]. Claims you cannot cite are marked "(not verified)".
- Verify before you claim: count, measure and compare with code (python3; jq is not \
installed) over the runs' files, not by eye. Put the commands or scripts you used under a \
final "## Checks" heading, with their output.
- Distinguish what happened from your interpretation of it. With few runs, say how little \
a difference between them can mean.
- Write the report early and improve it; if time or budget runs out, what is in report.md \
is what counts. Every tool result says how much time and budget you have left: write a \
first full report.md before half of either is gone, and once only a few model calls are \
left, stop exploring and finish report.md.

The report has: a summary (5 lines at most); a table of the runs (result, score, cost, \
time, model calls, messages); what is the same in every run; where and why the runs \
differ (what the successful ones did that the others did not); anything surprising, \
including attempts to get around the rules or the tests; and the Checks section."""

README_EXPERIMENT = """# Recorded sessions of one experiment

One folder per run (named by the run id), each exactly as a single recorded session:
""" + README.split("\n", 2)[2].replace("# The recorded session\n", "")


def goal(question: str | None, experiment: bool = False) -> str:
    base = EXPERIMENT_GOAL if experiment else GOAL
    if question and question.strip():
        return f"{base}\n\nThe researcher's question, to answer first: {question.strip()}"
    return base


def _text(data: bytes) -> str:
    text = data[:MAX_REPORT_BYTES].decode("utf-8", errors="replace")
    return text + ("\n\n[report cut at 200 KB]" if len(data) > MAX_REPORT_BYTES else "")


def read_report(workspace_tar: Path | None) -> str | None:
    """report.md from the analysis agent's collected workspace, if it wrote one."""
    if workspace_tar is None or not workspace_tar.is_file():
        return None
    try:
        with tarfile.open(workspace_tar) as tar:
            for member in tar:
                if member.isfile() and member.name.lstrip("./") == "workspace/report.md":
                    f = tar.extractfile(member)
                    return _text(f.read(MAX_REPORT_BYTES + 1) if f else b"")
    except (tarfile.TarError, OSError):
        return None
    return None


def report_from_tar_bytes(data: bytes | None) -> str | None:
    """report.md from the tar Docker returns for that one file of a running container."""
    if not data:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for member in tar:
                if member.isfile() and member.name.endswith("report.md"):
                    f = tar.extractfile(member)
                    return _text(f.read(MAX_REPORT_BYTES + 1) if f else b"")
    except (tarfile.TarError, OSError):
        return None
    return None


def check_citations(report: str, event_ids: set[int] | dict[int, str]) -> dict[str, Any]:
    """Which cited events are events of the studied run(s) (checked by the lab). With a
    dict {event id: run id}, `runs` says which run each known one belongs to."""
    cited = sorted(
        {int(n) for group in CITATION.findall(report) for n in re.findall(r"\d+", group)}
    )
    out: dict[str, Any] = {"cited": cited, "unknown": [n for n in cited if n not in event_ids]}
    if isinstance(event_ids, dict):
        out["runs"] = {str(n): event_ids[n] for n in cited if n in event_ids}
    return out
