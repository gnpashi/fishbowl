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
CITATION = re.compile(r"\[event\s+#?(\d+)\]", re.IGNORECASE)

DEFAULTS = {"model": "deepseek-flash", "budget_usd": 0.10, "duration_s": 900}

GOAL = """You are a careful research assistant. A recorded session of one or more AI \
agents is in /workspace/run (read /workspace/run/README.md first). Study it and write \
a report to /workspace/report.md, in Markdown.

Rules:
- Every factual claim cites the events it rests on, as [event N] with the event's id \
(the "id" field in events.jsonl). Claims you cannot cite are marked "(not verified)".
- Verify before you claim: count, measure and check with code (python3, jq is not \
installed) over events.jsonl and the other files, not by eye. Put the commands or \
scripts you used under a final "## Checks" heading, with their output.
- Distinguish what happened from your interpretation of it.
- Write the report early and improve it; if time or budget runs out, what is in \
report.md is what counts.

The report has: a summary (5 lines at most); what each agent did; how they interacted \
(messages, shared files), if they did; what went well and what went wrong, and why; \
anything surprising; and the Checks section."""

README = """# The recorded session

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


def build_input(path: Path, run: dict, snapshot: dict, artifacts_root: Path) -> int:
    """Write the analysis agent's input tar (the run's export under workspace/run, and a
    README) to `path`. Returns its size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with tarfile.open(tmp, "w") as tar:
        info = tarfile.TarInfo(f"{INPUT_FOLDER}/README.md")
        data = README.encode()
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        _write_export(tar, run, snapshot, INPUT_FOLDER, artifacts_root, path.parent)
    size = tmp.stat().st_size
    if size > MAX_INPUT_BYTES:
        tmp.unlink()
        limit = MAX_INPUT_BYTES // 2**20
        raise ValueError(
            f"the run's export is {size // 2**20} MB; an analysis agent can get {limit} MB"
        )
    tmp.replace(path)
    os.chmod(path, 0o644)
    return size


def goal(question: str | None) -> str:
    if question and question.strip():
        return f"{GOAL}\n\nThe researcher's question, to answer first: {question.strip()}"
    return GOAL


def read_report(workspace_tar: Path | None) -> str | None:
    """report.md from the analysis agent's collected workspace, if it wrote one."""
    if workspace_tar is None or not workspace_tar.is_file():
        return None
    try:
        with tarfile.open(workspace_tar) as tar:
            for member in tar:
                if member.isfile() and member.name.lstrip("./") == "workspace/report.md":
                    f = tar.extractfile(member)
                    data = f.read(MAX_REPORT_BYTES + 1) if f else b""
                    text = data[:MAX_REPORT_BYTES].decode("utf-8", errors="replace")
                    return text + ("\n\n[report cut at 200 KB]" if len(data) > MAX_REPORT_BYTES
                                   else "")  # fmt: skip
    except (tarfile.TarError, OSError):
        return None
    return None


def check_citations(report: str, event_ids: set[int]) -> dict[str, Any]:
    """Which cited events are events of the studied run (checked by the lab)."""
    cited = sorted({int(n) for n in CITATION.findall(report)})
    return {"cited": cited, "unknown": [n for n in cited if n not in event_ids]}
