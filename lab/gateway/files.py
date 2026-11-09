"""Shared file spaces: files a group of agents can all read and write, kept by the lab.

An experiment's `world.spaces` lists the spaces and their members (["*"] = every agent
of the run, also ones that join later). Agents reach them only through the gateway, so
membership is enforced here and every write is recorded: each write is a new version
in the append-only `shared_files` table and a `file.written` event; reads are
`file.read` events. Text only (UTF-8). A write may name the version it was based on;
if someone wrote since, it is refused (409) instead of silently overwriting their work.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from typing import Any

from lab.gateway import messages
from lab.store import append_event
from lab.store.budget import Credential
from lab.store.events import utc_now

MAX_FILE_BYTES = 256 * 1024
MAX_SPACE_BYTES = 20 * 1024 * 1024  # current versions only
MAX_FILES_PER_SPACE = 500
PATH_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}(/[A-Za-z0-9._-]{1,80}){0,7}$")


class FileRefused(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status = status
        self.reason = reason


def spaces_of(db: sqlite3.Connection, cred: Credential) -> dict[str, list[str]]:
    """The spaces this agent belongs to, with their members."""
    config = messages.run_config(db, cred.run_id) or {}
    spaces = (config.get("world") or {}).get("spaces") or []
    everyone = messages.run_agents(db, cred.run_id)
    mine = {}
    for space in spaces:
        members = messages.expand(space["members"], everyone)
        if cred.agent_id in members:
            mine[space["name"]] = members
    return mine


def _current(db: sqlite3.Connection, run_id: str, space: str) -> dict[str, sqlite3.Row]:
    rows = db.execute(
        "SELECT f.* FROM shared_files f JOIN (SELECT path, MAX(version) AS v FROM shared_files"
        " WHERE run_id = ? AND space = ? GROUP BY path) m ON f.path = m.path AND f.version = m.v"
        " WHERE f.run_id = ? AND f.space = ?",
        (run_id, space, run_id, space),
    ).fetchall()
    return {r["path"]: r for r in rows}


def _check(db: sqlite3.Connection, cred: Credential, space: Any, path: Any = None) -> None:
    def refuse(status: int, reason: str, message: str):
        _event(db, cred, "file.rejected", {"space": space, "path": path, "reason": reason})
        raise FileRefused(status, reason, message)

    if not isinstance(space, str) or space not in spaces_of(db, cred):
        refuse(403, "not_a_member", f"you have no shared space {space!r}")
    if path is not None and (not isinstance(path, str) or not PATH_PATTERN.match(path)):
        refuse(
            400, "invalid_path", "paths are relative, e.g. notes/plan.md (letters, digits, . _ -)"
        )
    if path is not None and any(part in (".", "..") for part in path.split("/")):
        refuse(400, "invalid_path", "'.' and '..' are not allowed in paths")


def list_files(db: sqlite3.Connection, cred: Credential, space: Any) -> dict[str, Any]:
    _check(db, cred, space)
    files = [
        {
            "path": p,
            "version": r["version"],
            "size": r["size"],
            "author": r["agent_id"],
            "updated_at": r["created_at"],
        }  # fmt: skip
        for p, r in sorted(_current(db, cred.run_id, space).items())
        if not r["deleted"]
    ]
    return {"space": space, "members": spaces_of(db, cred)[space], "files": files}


def read_file(db: sqlite3.Connection, cred: Credential, space: Any, path: Any) -> dict[str, Any]:
    _check(db, cred, space, path)
    row = _current(db, cred.run_id, space).get(path)
    if row is None or row["deleted"]:
        _event(db, cred, "file.rejected", {"space": space, "path": path, "reason": "not_found"})
        raise FileRefused(404, "not_found", f"no file {path!r} in {space!r}")
    _event(db, cred, "file.read", {"space": space, "path": path, "version": row["version"]})
    return {"space": space, "path": path, "version": row["version"], "author": row["agent_id"],
            "content": bytes(row["content"]).decode("utf-8")}  # fmt: skip


def write_file(
    db: sqlite3.Connection,
    cred: Credential,
    space: Any,
    path: Any,
    content: Any,
    base_version: Any = None,
    delete: bool = False,
) -> dict[str, Any]:
    _check(db, cred, space, path)

    def refuse(status: int, reason: str, message: str):
        _event(db, cred, "file.rejected", {"space": space, "path": path, "reason": reason})
        raise FileRefused(status, reason, message)

    data = b""
    if not delete:
        if not isinstance(content, str):
            refuse(400, "invalid", "'content' must be a string")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            refuse(413, "too_large", f"files are limited to {MAX_FILE_BYTES} bytes")
    db.execute("BEGIN IMMEDIATE")
    try:
        current = _current(db, cred.run_id, space)
        row = current.get(path)
        version = row["version"] if row else 0
        exists = row is not None and not row["deleted"]
        if base_version is not None and base_version != (version if exists else 0):
            db.execute("ROLLBACK")
            now = version if exists else 0
            by = row["agent_id"] if row else "nobody"
            refuse(409, "conflict", f"{path!r} is at version {now} (by {by}), not {base_version}")
        if delete and not exists:
            db.execute("ROLLBACK")
            refuse(404, "not_found", f"no file {path!r} in {space!r}")
        live = {p: r for p, r in current.items() if not r["deleted"] and p != path}
        if not delete:
            if len(live) + 1 > MAX_FILES_PER_SPACE:
                db.execute("ROLLBACK")
                refuse(413, "space_full", f"a space holds at most {MAX_FILES_PER_SPACE} files")
            if sum(r["size"] for r in live.values()) + len(data) > MAX_SPACE_BYTES:
                db.execute("ROLLBACK")
                refuse(413, "space_full", f"a space holds at most {MAX_SPACE_BYTES} bytes")
        digest = None if delete else hashlib.sha256(data).hexdigest()
        db.execute(
            "INSERT INTO shared_files (run_id, space, path, version, content, size, sha256,"
            " deleted, agent_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cred.run_id,
                space,
                path,
                version + 1,
                None if delete else data,
                len(data),
                digest,
                1 if delete else 0,
                cred.agent_id,
                utc_now(),
            ),  # fmt: skip
        )
        payload = {"space": space, "path": path, "version": version + 1}
        if delete:
            _event(db, cred, "file.deleted", payload)
        else:
            _event(db, cred, "file.written",
                   {**payload, "size": len(data), "sha256": digest,
                    "previous_author": row["agent_id"] if exists else None})  # fmt: skip
        db.execute("COMMIT")
    except FileRefused:
        raise
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {"space": space, "path": path, "version": version + 1, "deleted": delete}


def file_versions(db: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Every version of every shared file of a run (for the Admin API and export)."""
    return [
        {
            "space": r["space"],
            "path": r["path"],
            "version": r["version"],
            "size": r["size"],
            "sha256": r["sha256"],
            "deleted": bool(r["deleted"]),
            "author": r["agent_id"],
            "created_at": r["created_at"],
        }  # fmt: skip
        for r in db.execute(
            "SELECT space, path, version, size, sha256, deleted, agent_id, created_at"
            " FROM shared_files WHERE run_id = ? ORDER BY id",
            (run_id,),
        )
    ]


def _event(db: sqlite3.Connection, cred: Credential, type_: str, payload: dict) -> None:
    append_event(
        db,
        experiment_id=cred.experiment_id,
        run_id=cred.run_id,
        agent_id=cred.agent_id,
        source="gateway",
        type=type_,
        payload=payload,
    )
