"""What a run's export holds, written into a tar: run.json, snapshot.json, events.jsonl,
summary.json, the agents' collected files, shared files and the researcher's notes.
Used by the export endpoints and to give an analysis agent a run to study."""

from __future__ import annotations

import io
import json
import tarfile
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from lab.admin.summary import summarize
from lab.gateway.files import file_versions
from lab.store import connect, read_events
from lab.store.events import MAX_PAGE


def _run_events(run_id: str) -> Iterator[dict[str, Any]]:
    """All of a run's events, oldest first, read page by page."""
    cursor = 0
    conn = connect()
    try:
        while True:
            page = read_events(conn, since=cursor, limit=MAX_PAGE, run_id=run_id)
            for event in page.events:
                yield event.to_dict()
            if len(page.events) < MAX_PAGE:
                return
            cursor = page.next_cursor
    finally:
        conn.close()


PROMPT_LIMIT = 6000


def _quoted(text: str) -> str:
    text = str(text)
    cut = text[:PROMPT_LIMIT] + (
        f"\n[cut: {len(text)} characters in all]" if len(text) > PROMPT_LIMIT else ""
    )
    return "\n".join(f"> {line}" for line in cut.split("\n"))


def task_markdown(
    snapshot: dict[str, Any],
    prompts: dict[str, list[dict[str, Any]]],
    evaluation: list[dict[str, Any]],
) -> str:
    """What each agent was told (its first messages, verbatim) and how success is judged:
    the file a reader of a run starts with to know what the agents were asked to do and
    whether they did it. The hidden tests themselves are never in it."""
    config = snapshot["experiment"]["config"]
    lines = ["# What the agents were asked, and how success is judged", ""]
    world = config.get("world") or {}
    if world.get("brief"):
        lines += [
            "## The world's brief (shown to every agent before its own goal)",
            "",
            _quoted(world["brief"]),
            "",
        ]
    lines += ["## What each agent was told", "",
              "The first messages of its conversation, verbatim (the system prompt, then the goal, "
              "which for a split task is that agent's share of it).", ""]  # fmt: skip
    for agent in config["agents"]:
        agent_id = agent["agent_id"]
        lines.append(f"### {agent_id}")
        shown = False
        for message in prompts.get(agent_id, []):
            if message.get("role") in ("system", "user") and message.get("content"):
                lines += [f"**{message['role']}:**", "", _quoted(message["content"]), ""]
                shown = True
        if not shown:
            lines += ["(this agent made no model call: nothing was recorded)", ""]
    ev = config.get("evaluation")
    lines += ["## How success is judged", ""]
    if not ev:
        lines += ["No automatic evaluation: judge each agent by what it was asked above.", ""]
        return "\n".join(lines)
    description = ""
    try:
        from lab.eval.suites import load_suites

        description = load_suites()[ev["suite"]].description
    except Exception:  # a suite that is gone: the name still says which
        pass
    rule = {
        "any": "the run succeeds if at least one agent passes every test",
        "all": "the run succeeds only if every agent passes every test",
        "mean": "the run's score is the mean of the agents' scores",
    }.get(ev.get("aggregate", "any"), ev.get("aggregate", ""))
    suite = f"suite `{ev['suite']}`" + (f" ({description})" if description else "")
    lines += [
        f"Hidden tests, run after the session in a container with no network: {suite}.",
        f"Aggregate `{ev.get('aggregate', 'any')}`: {rule}.",
        "",
    ]
    if ev.get("split"):
        lines += ["The task was split: each agent was given only its share of the facts.", ""]
    results = [e for e in evaluation if e["type"] == "eval.result"]
    for e in results:
        failed = e.get("failures") or []
        lines.append(f"- {e.get('agent_id')}: {e.get('passed')}/{e.get('total')} tests"
                     + (f"; failed: {', '.join(failed)}" if failed else ""))  # fmt: skip
    done = next((e for e in evaluation if e["type"] == "eval.done"), None)
    if done:
        lines += ["", f"Result of the run: score {done.get('score')}, "
                      f"{'success' if done.get('success') else 'NOT successful'}."]  # fmt: skip
    elif not results:
        lines += ["", "No evaluation result was recorded (it did not run, or has not finished)."]
    lines.append("")
    return "\n".join(lines)


def _annotation(row) -> dict[str, Any]:
    return {k: row[k] for k in ("id", "run_id", "from_event_id", "to_event_id", "text",
                                "created_at", "updated_at")}  # fmt: skip


def _write_export(tar, run, snapshot, folder, artifacts_root: Path, scratch: Path | None) -> None:
    run_id = run["id"]

    def add_bytes(name: str, data: bytes) -> None:
        info = tarfile.TarInfo(f"{folder}/{name}")
        info.size = len(data)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(data))

    add_bytes("run.json", json.dumps(run, indent=2, ensure_ascii=False).encode())
    add_bytes("snapshot.json", json.dumps(snapshot, indent=2, ensure_ascii=False).encode())
    # One pass over the events, never all of them in memory: each is written to a
    # temporary file on disk (a tar member needs its size first) and fed to the summary.
    artifacts: list[str] = []
    prompts: dict[str, list[dict[str, Any]]] = {}  # each agent's first messages: what it was told
    evaluation: list[dict[str, Any]] = []  # eval.result / eval.done payloads
    with tempfile.TemporaryFile(dir=scratch) as events_file:

        def stream() -> Iterator[dict[str, Any]]:
            for event in _run_events(run_id):
                events_file.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
                if event["type"] == "llm.request" and event.get("agent_id") not in prompts:
                    prompts[event["agent_id"]] = (event.get("payload") or {}).get(
                        "new_messages"
                    ) or []
                elif event["type"] in ("eval.result", "eval.done"):
                    evaluation.append({"type": event["type"], **(event.get("payload") or {})})
                if event["type"] == "agent.container_exited":
                    payload = event.get("payload") or {}
                    found = payload.get("artifacts") or {"workspace": payload.get("artifact")}
                    for artifact in found.values():
                        if isinstance(artifact, dict) and artifact.get("path"):
                            artifacts.append(artifact["path"])
                yield event

        summary = summarize(run, stream())
        info = tarfile.TarInfo(f"{folder}/events.jsonl")
        info.size = events_file.tell()
        info.mtime = int(time.time())
        events_file.seek(0)
        tar.addfile(info, events_file)
    add_bytes("summary.json", json.dumps(summary, indent=2, ensure_ascii=False).encode())
    add_bytes("task.md", task_markdown(snapshot, prompts, evaluation).encode())
    for path in artifacts:
        resolved = Path(path).resolve()
        if resolved.is_file() and resolved.is_relative_to(artifacts_root):
            tar.add(resolved, arcname=f"{folder}/workspaces/{resolved.name}")
            if (snapshot["experiment"]["config"].get("analysis")
                    and resolved.name.endswith("-workspace.tar")):  # fmt: skip
                from lab.admin.analysis import read_report

                report = read_report(resolved)  # an analysis run: the report, ready to read
                if report is not None:
                    add_bytes("report.md", report.encode())
    conn = connect()
    try:
        versions = file_versions(conn, run_id)
        if versions:
            # Every version's metadata, and the content of each file's last version.
            add_bytes("shared/versions.json", json.dumps(versions, indent=2).encode())
            latest = {}
            for v in versions:
                latest[(v["space"], v["path"])] = v
            for (space, path), v in sorted(latest.items()):
                if v["deleted"]:
                    continue
                row = conn.execute(
                    "SELECT content FROM shared_files WHERE run_id = ? AND space = ? AND path = ?"
                    " AND version = ?",
                    (run_id, space, path, v["version"]),
                ).fetchone()
                add_bytes(f"shared/{space}/{path}", bytes(row["content"]))
        notes = conn.execute(
            "SELECT * FROM annotations WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        if notes:
            add_bytes("annotations.json",
                      json.dumps([_annotation(n) for n in notes], indent=2,
                                 ensure_ascii=False).encode())  # fmt: skip
    finally:
        conn.close()
