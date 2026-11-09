"""Admin API: the control surface for experiments.

Listens only on 127.0.0.1 of the lab VM and is never attached to the network
that agent containers live on. The web UI is a client of this API.
"""

import asyncio
import io
import json
import logging
import os
import re
import sqlite3
import tarfile
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from lab import __version__
from lab.admin.manager import Manager, ManagerError
from lab.admin.providers_api import router as providers_router
from lab.admin.summary import summarize
from lab.gateway.files import file_versions
from lab.store import connect, migrate, read_events
from lab.store.budget import (
    BudgetError,
    allocate_run_budget,
    issue_credential,
    revoke_credential,
    spend,
)
from lab.store.events import MAX_PAGE, SOURCES, utc_now


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = connect()
    try:
        migrate(conn)
    finally:
        conn.close()
    app.state.manager = None
    if os.environ.get("FISHBOWL_MANAGER") == "1":
        app.state.manager = _start_manager()
    yield
    if app.state.manager is not None:
        app.state.manager.stop_loop()


def _start_manager() -> Manager | None:
    """End runs left from before this start, kill their containers, start the loop."""
    from lab.runner.docker_runner import DockerRunner

    try:
        # FISHBOWL_REQUIRE_DISK_QUOTA=0 is for development machines only; never in the VM.
        quota = os.environ.get("FISHBOWL_REQUIRE_DISK_QUOTA", "1") != "0"
        runner = DockerRunner(require_disk_quota=quota)
    except Exception as exc:  # Docker unreachable must not stop the admin API
        logger.warning("experiment manager disabled: %s", exc)
        return None
    manager = Manager(runner)
    ended = manager.recover_on_start()
    removed = runner.cleanup_orphans()
    if ended or removed:
        logger.warning("after restart: ended runs %s, removed %s", ended, removed)
    manager.start_loop()
    return manager


logger = logging.getLogger("fishbowl.admin")

app = FastAPI(title="Fishbowl Admin API", version=__version__, lifespan=lifespan)

# --- browser-facing protections ------------------------------------------------------
# Through an SSH tunnel the API is on the operator's own computer at localhost:8000,
# where any web page they visit could send it requests.
# - DNS rebinding: an attacker's page can make the browser treat its domain as
#   127.0.0.1; the Host header still carries the attacker's name, so accept only
#   local names.
# - CSRF: a page can POST to localhost without any custom header; mutating requests
#   must carry X-Fishbowl-Request, which a foreign page cannot add (no CORS here).
# - The UI shows text written by agents: a strict CSP lets only the lab's own
#   scripts run, as a second line of defence behind always inserting text as text.
ALLOWED_HOSTS = os.environ.get("FISHBOWL_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver").split(
    ","
)
CSRF_HEADER = "x-fishbowl-request"
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != "1":
        return JSONResponse(
            {"detail": f"missing {CSRF_HEADER} header (required on state-changing requests)"},
            status_code=403,
        )
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
app.include_router(providers_router)

UI_DIR = Path(__file__).resolve().parents[1] / "ui" / "static"
app.mount("/ui", StaticFiles(directory=UI_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/ui/")


def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


Db = Annotated[sqlite3.Connection, Depends(get_db)]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "admin", "version": __version__}


@app.get("/api/events")
def list_events(
    db: Db,
    since: Annotated[int, Query(ge=0, description="Return events with id > since")] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
    experiment_id: str | None = None,
    run_id: str | None = None,
    agent_id: str | None = None,
    source: str | None = None,
    type: str | None = None,
) -> dict[str, Any]:
    """Read events in order. Poll with `since=<next_cursor>` to follow a live run."""
    if source is not None and source not in SOURCES:
        raise HTTPException(422, f"unknown source {source!r}; expected one of {sorted(SOURCES)}")
    page = read_events(
        db,
        since=since,
        limit=limit,
        experiment_id=experiment_id,
        run_id=run_id,
        agent_id=agent_id,
        source=source,
        type=type,
    )
    return {"events": [e.to_dict() for e in page.events], "next_cursor": page.next_cursor}


STREAM_POLL_SECONDS = 1.0
STREAM_HEARTBEAT_SECONDS = 15.0


@app.get("/api/events/stream")
async def stream_events(
    request: Request,
    run_id: str | None = None,
    experiment_id: str | None = None,
    since: Annotated[int, Query(ge=0)] = 0,
    follow: bool = True,
) -> StreamingResponse:
    """Server-Sent Events: every event after `since`, then new ones as they happen.

    Each SSE message carries the event id, so a reconnecting EventSource resumes
    exactly where it stopped (Last-Event-ID). With follow=false the stream ends
    after the events that exist now.
    """
    last_id = request.headers.get("last-event-id")
    cursor = int(last_id) if last_id and last_id.isdigit() else since

    def read(after: int):
        conn = connect()
        try:
            return read_events(
                conn, since=after, limit=MAX_PAGE, run_id=run_id, experiment_id=experiment_id
            )
        finally:
            conn.close()

    async def generate() -> AsyncIterator[str]:
        nonlocal cursor
        quiet = 0.0
        while True:
            page = await run_in_threadpool(read, cursor)
            for event in page.events:
                yield f"id: {event.id}\ndata: {json.dumps(event.to_dict(), ensure_ascii=False)}\n\n"
            cursor = page.next_cursor
            if len(page.events) == MAX_PAGE:
                continue  # more waiting; read on without sleeping
            if not follow:
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(STREAM_POLL_SECONDS)
            quiet = 0.0 if page.events else quiet + STREAM_POLL_SECONDS
            if quiet >= STREAM_HEARTBEAT_SECONDS:
                quiet = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- budgets and agent credentials -------------------------------------------
# Scaffolding until the experiment manager (stage 5) creates these when a run starts.


class RunBudgetIn(BaseModel):
    experiment_id: str = Field(min_length=1)
    budget_usd: float = Field(ge=0)


class AgentCredentialIn(BaseModel):
    budget_usd: float = Field(ge=0)
    allowed_models: list[str] = Field(min_length=1)
    max_output_tokens: int = Field(default=4096, gt=0)
    rate_per_min: int = Field(default=10, gt=0)


@app.post("/api/runs/{run_id}/budget", status_code=201)
def create_run_budget(run_id: str, body: RunBudgetIn, db: Db) -> dict[str, Any]:
    try:
        allocate_run_budget(
            db, experiment_id=body.experiment_id, run_id=run_id, budget_usd=body.budget_usd
        )
    except BudgetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run_id": run_id, **spend(db, run_id).to_dict()}


@app.get("/api/runs/{run_id}/budget")
def get_run_budget(run_id: str, db: Db) -> dict[str, Any]:
    try:
        total = spend(db, run_id)
    except BudgetError as exc:
        raise HTTPException(404, str(exc)) from exc
    agents = [
        row["agent_id"]
        for row in db.execute(
            "SELECT agent_id FROM agent_credentials WHERE run_id = ? ORDER BY agent_id", (run_id,)
        )
    ]
    return {
        "run_id": run_id,
        **total.to_dict(),
        "agents": {agent: spend(db, run_id, agent).to_dict() for agent in agents},
    }


@app.post("/api/runs/{run_id}/agents/{agent_id}/credential", status_code=201)
def create_agent_credential(
    run_id: str, agent_id: str, body: AgentCredentialIn, db: Db
) -> dict[str, Any]:
    """Issue the agent's gateway token. It is returned once and never stored in clear."""
    try:
        token = issue_credential(
            db,
            run_id=run_id,
            agent_id=agent_id,
            budget_usd=body.budget_usd,
            allowed_models=body.allowed_models,
            max_output_tokens=body.max_output_tokens,
            rate_per_min=body.rate_per_min,
        )
    except BudgetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run_id": run_id, "agent_id": agent_id, "token": token}


@app.delete("/api/runs/{run_id}/agents/{agent_id}/credential")
def delete_agent_credential(run_id: str, agent_id: str, db: Db) -> dict[str, Any]:
    if not revoke_credential(db, run_id=run_id, agent_id=agent_id):
        raise HTTPException(404, "no active credential")
    return {"run_id": run_id, "agent_id": agent_id, "revoked": True}


# --- experiment manager -----------------------------------------------------------


def get_manager(request: Request) -> Manager:
    manager = request.app.state.manager
    if manager is None:
        raise HTTPException(503, "the experiment manager is not running")
    return manager


Mgr = Annotated[Manager, Depends(get_manager)]


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ManagerError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


class SpecIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    config: dict[str, Any]


class ExperimentAgentIn(BaseModel):
    agent_id: str
    spec_id: str


class ChannelIn(BaseModel):
    name: str
    members: list[str]


class ExperimentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    agents: list[ExperimentAgentIn] = Field(min_length=1)
    duration_s: int = Field(gt=0)
    budget_usd: float = Field(gt=0)
    channels: list[ChannelIn] = Field(default_factory=list)
    dm_policy: str = "shared_channel"
    seed: int | None = None
    cloned_from: str | None = None
    world: dict[str, Any] | None = None
    evaluation: dict[str, Any] | None = None


class SeriesIn(BaseModel):
    repetitions: int = Field(ge=1)
    mode: str = "parallel"


class CloneIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    overrides: dict[str, Any] = Field(default_factory=dict)
    spec_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)


@app.post("/api/agent-specs", status_code=201)
def create_spec(body: SpecIn, manager: Mgr) -> dict[str, Any]:
    """Create an agent template, or a new version of one with the same name."""
    return _call(manager.create_spec, body.name, body.config)


@app.get("/api/agent-specs")
def list_specs(manager: Mgr) -> list[dict[str, Any]]:
    return manager.list_specs()


@app.get("/api/agent-specs/{spec_id}")
def get_spec(spec_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.get_spec, spec_id)


@app.post("/api/experiments", status_code=201)
def create_experiment(body: ExperimentIn, manager: Mgr) -> dict[str, Any]:
    return _call(
        manager.create_experiment,
        body.name,
        [a.model_dump() for a in body.agents],
        body.duration_s,
        body.budget_usd,
        [c.model_dump() for c in body.channels],
        body.dm_policy,
        body.seed,
        body.cloned_from,
        body.world,
        body.evaluation,
    )


@app.post("/api/experiments/{experiment_id}/clone", status_code=201)
def clone_experiment(experiment_id: str, body: CloneIn, manager: Mgr) -> dict[str, Any]:
    """A new experiment with some conditions changed (see Manager.clone_experiment)."""
    return _call(
        manager.clone_experiment, experiment_id, body.name, body.overrides, body.spec_overrides
    )


@app.post("/api/experiments/{experiment_id}/series", status_code=201)
def create_series(experiment_id: str, body: SeriesIn, manager: Mgr) -> list[dict[str, Any]]:
    """Queue N repetitions of an experiment; repetition i runs with its seed + i."""
    return _call(manager.create_runs, experiment_id, body.repetitions, body.mode)


@app.get("/api/compare")
def compare(a: str, b: str, manager: Mgr) -> dict[str, Any]:
    """The conditions that differ between two runs (or two experiments)."""
    return _call(manager.compare, a, b)


@app.get("/api/experiments")
def list_experiments(manager: Mgr) -> list[dict[str, Any]]:
    return manager.list_experiments()


@app.get("/api/experiments/{experiment_id}")
def get_experiment(experiment_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.get_experiment, experiment_id)


@app.post("/api/experiments/{experiment_id}/runs", status_code=201)
def create_run(experiment_id: str, manager: Mgr) -> dict[str, Any]:
    """Queue a run; it starts as soon as there is room for all its agents."""
    return _call(manager.create_run, experiment_id)


@app.get("/api/runs")
def list_runs(manager: Mgr, state: str | None = None) -> list[dict[str, Any]]:
    return manager.list_runs(state)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.get_run, run_id)


def _memory_mb() -> dict[str, int | None]:
    """The VM's memory as the kernel reports it (a container sees the host's figures)."""
    found: dict[str, int | None] = {"MemTotal": None, "MemAvailable": None}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                if key in found:
                    found[key] = int(rest.split()[0]) // 1024
    except OSError:
        pass
    return {"total_mb": found["MemTotal"], "available_mb": found["MemAvailable"]}


@app.get("/api/limits")
def limits(manager: Mgr) -> dict[str, Any]:
    """What the UI needs to build an experiment and warn about it: the agent limit
    (null = none), each agent's default memory cap, and the VM's memory."""
    from lab.runner.docker_runner import Limits

    return {
        "max_concurrent_agents": manager.max_agents or None,
        "agent_memory_mb": Limits().memory_mb,
        "memory": _memory_mb(),
    }


@app.get("/api/models")
def list_models() -> list[dict[str, Any]]:
    """Models agents can be given, with their prices (USD per million tokens)."""
    from lab.gateway.config import load_providers

    config = load_providers()
    return [
        {
            "name": name,
            "provider": model.provider,
            "price_in_per_m": model.price_in_per_m,
            "price_in_cached_per_m": model.price_in_cached_per_m,
            "price_out_per_m": model.price_out_per_m,
            "max_output": model.max_output,
            "mock": config.providers[model.provider].kind == "mock",
        }
        for name, model in config.models.items()
    ]


def export_name(experiment_name: str, run_id: str) -> str:
    """Folder and file name of an export: the experiment's name, then the run id
    (several runs of one experiment must not collide). Letters in any script are
    kept; everything else becomes '-'."""
    slug = re.sub(r"[^\w-]+", "-", experiment_name.lower()).strip("-_")[:60].strip("-_")
    return f"{slug}-{run_id}" if slug else run_id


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


class DesignIn(BaseModel):
    yaml: str | None = None
    design: dict[str, Any] | None = None
    start: bool = True


def _design_source(body: DesignIn):
    if (body.yaml is None) == (body.design is None):
        raise HTTPException(422, "give exactly one of yaml or design")
    return body.yaml if body.yaml is not None else body.design


@app.get("/api/experiments/{experiment_id}/design")
def experiment_design(experiment_id: str, manager: Mgr) -> dict[str, Any]:
    """An experiment as a design: the YAML text and the same as JSON."""
    from lab.admin.design import design_of, to_yaml

    design = _call(design_of, manager, experiment_id)
    return {"yaml": to_yaml(design), "design": design}


@app.get("/api/experiments/{experiment_id}/design.yaml")
def experiment_design_file(experiment_id: str, manager: Mgr):
    from fastapi.responses import Response

    from lab.admin.design import design_of, to_yaml

    design = _call(design_of, manager, experiment_id)
    name = export_name(design["name"], experiment_id)
    return Response(to_yaml(design), media_type="application/yaml", headers={
        "Content-Disposition": f'attachment; filename="{experiment_id}.yaml"; '
        f"filename*=UTF-8''{quote(name)}.yaml"})  # fmt: skip


@app.post("/api/designs/check")
def check_design(body: DesignIn) -> dict[str, Any]:
    """Check a design without creating anything: every problem found, or the design
    normalised (duration in seconds, agent ids filled in)."""
    from lab.admin.design import DesignError, parse

    try:
        return {"ok": True, "errors": [], "design": parse(_design_source(body))}
    except DesignError as exc:
        return {"ok": False, "errors": exc.errors, "design": None}


@app.post("/api/designs/render")
def render_design(body: DesignIn) -> dict[str, Any]:
    """A design (as JSON, e.g. from the New run form) as YAML text."""
    from lab.admin.design import tidy, to_yaml

    if body.design is None:
        raise HTTPException(422, "give a design")
    return {"yaml": to_yaml(tidy(body.design))}


@app.post("/api/designs/run", status_code=201)
def run_design(body: DesignIn, manager: Mgr) -> dict[str, Any]:
    """Create the experiment a design describes and (unless start is false) its runs."""
    from lab.admin.design import DesignError, create, parse

    try:
        design = parse(_design_source(body))
    except DesignError as exc:
        raise HTTPException(422, "; ".join(exc.errors)) from exc
    return _call(create, manager, design, body.start)


@app.get("/api/designs/examples")
def design_examples() -> list[dict[str, str]]:
    """Example designs shipped with the lab (designs/*.yaml)."""
    root = Path(
        os.environ.get("FISHBOWL_DESIGNS") or Path(__file__).resolve().parents[2] / "designs"
    )
    return [{"name": p.stem, "yaml": p.read_text()} for p in sorted(root.glob("*.yaml"))]


@app.get("/api/eval-suites")
def eval_suites() -> list[dict[str, Any]]:
    """Evaluation suites: their task for agents (the hidden tests are not shown)."""
    from lab.eval.suites import load_suites

    return [s.to_dict() for s in load_suites().values()]


@app.post("/api/runs/{run_id}/evaluate")
def evaluate_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    """Run (again) the evaluation of a finished run; waits for it."""
    return _call(manager.evaluate_run, run_id)


@app.get("/api/comparison")
def comparison(manager: Mgr, experiments: str = "") -> list[dict[str, Any]]:
    """Experiments side by side: each one's finished runs and the mean, standard
    deviation and N of success, score, cost, time, model calls and messages.
    `experiments`: comma-separated ids (default: every experiment with a finished run)."""
    from lab.admin.metrics import compare_experiments

    all_runs = manager.list_runs()
    if experiments:
        chosen = [_call(manager.get_experiment, e) for e in experiments.split(",") if e]
    else:
        with_runs = {r["experiment_id"] for r in all_runs if r["state"] == "finished"}
        chosen = [e for e in manager.list_experiments() if e["id"] in with_runs]
    return compare_experiments(
        chosen,
        lambda exp_id: [r for r in all_runs if r["experiment_id"] == exp_id],
        _run_events,
    )


@app.get("/api/runs/{run_id}/files")
def run_files(run_id: str, manager: Mgr, db: Db) -> list[dict[str, Any]]:
    """Every version of every shared file of a run, oldest first."""
    _call(manager.get_run, run_id)
    return file_versions(db, run_id)


@app.get("/api/runs/{run_id}/files/content")
def run_file_content(
    run_id: str, manager: Mgr, db: Db, space: str, path: str, version: int
) -> dict[str, Any]:
    _call(manager.get_run, run_id)
    row = db.execute(
        "SELECT content, deleted, agent_id FROM shared_files"
        " WHERE run_id = ? AND space = ? AND path = ? AND version = ?",
        (run_id, space, path, version),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "no such file version")
    content = None if row["deleted"] else bytes(row["content"]).decode("utf-8", "replace")
    return {"space": space, "path": path, "version": version, "author": row["agent_id"],
            "deleted": bool(row["deleted"]), "content": content}  # fmt: skip


MAX_SEARCH_RESULTS = 200


@app.get("/api/runs/{run_id}/search")
def search_run(
    run_id: str, manager: Mgr, db: Db, q: Annotated[str, Query(min_length=2, max_length=200)]
) -> dict[str, Any]:
    """Events of a run whose content contains `q` (any case): what agents said, thought,
    ran and wrote, and everything else recorded. Returns a snippet around each hit."""
    _call(manager.get_run, run_id)
    pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = db.execute(
        "SELECT id, ts, agent_id, source, type, payload FROM events WHERE run_id = ?"
        " AND payload LIKE ? ESCAPE '\\' ORDER BY id LIMIT ?",
        (run_id, pattern, MAX_SEARCH_RESULTS + 1),
    ).fetchall()
    hits = []
    for r in rows[:MAX_SEARCH_RESULTS]:
        text = json.loads(r["payload"])
        flat = json.dumps(text, ensure_ascii=False)
        at = flat.lower().find(q.lower())
        snippet = flat[max(0, at - 120) : at + len(q) + 120] if at >= 0 else flat[:240]
        hits.append({"id": r["id"], "ts": r["ts"], "agent_id": r["agent_id"],
                     "source": r["source"], "type": r["type"], "snippet": snippet})  # fmt: skip
    return {"query": q, "hits": hits, "truncated": len(rows) > MAX_SEARCH_RESULTS}


class AnnotationIn(BaseModel):
    text: str = Field(min_length=1, max_length=10_000)
    from_event_id: int | None = None
    to_event_id: int | None = None


def _annotation(row) -> dict[str, Any]:
    return {k: row[k] for k in ("id", "run_id", "from_event_id", "to_event_id", "text",
                                "created_at", "updated_at")}  # fmt: skip


@app.get("/api/runs/{run_id}/annotations")
def list_annotations(run_id: str, db: Db) -> list[dict[str, Any]]:
    """The researcher's notes on a run (interpretation; kept apart from the events)."""
    rows = db.execute(
        "SELECT * FROM annotations WHERE run_id = ? ORDER BY COALESCE(from_event_id, 0), id",
        (run_id,),
    ).fetchall()
    return [_annotation(r) for r in rows]


@app.post("/api/runs/{run_id}/annotations", status_code=201)
def add_annotation(run_id: str, body: AnnotationIn, manager: Mgr, db: Db) -> dict[str, Any]:
    _call(manager.get_run, run_id)
    for event_id in (body.from_event_id, body.to_event_id):
        if (
            event_id is not None
            and not db.execute(
                "SELECT 1 FROM events WHERE id = ? AND run_id = ?", (event_id, run_id)
            ).fetchone()
        ):
            raise HTTPException(422, f"event {event_id} is not in run {run_id}")
    now = utc_now()
    cur = db.execute(
        "INSERT INTO annotations (run_id, from_event_id, to_event_id, text, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (run_id, body.from_event_id, body.to_event_id, body.text, now, now),
    )
    return _annotation(
        db.execute("SELECT * FROM annotations WHERE id = ?", (cur.lastrowid,)).fetchone()
    )


@app.put("/api/annotations/{annotation_id}")
def edit_annotation(annotation_id: int, body: AnnotationIn, db: Db) -> dict[str, Any]:
    cur = db.execute(
        "UPDATE annotations SET text = ?, from_event_id = ?, to_event_id = ?, updated_at = ?"
        " WHERE id = ?",
        (body.text, body.from_event_id, body.to_event_id, utc_now(), annotation_id),
    )
    if cur.rowcount == 0:
        raise HTTPException(404, "no such annotation")
    return _annotation(
        db.execute("SELECT * FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
    )


@app.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: int, db: Db) -> dict[str, Any]:
    if db.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,)).rowcount == 0:
        raise HTTPException(404, "no such annotation")
    return {"deleted": annotation_id}


@app.get("/api/runs/{run_id}/summary")
def run_summary(run_id: str, manager: Mgr) -> dict[str, Any]:
    """Counts and notable moments computed from the run's events (no model involved)."""
    run = _call(manager.get_run, run_id)
    return summarize(run, _run_events(run_id))


EXPORT_CHUNK = 64 * 1024


MAX_BATCH_EXPORT = 200


@app.get("/api/runs/{run_id}/export")
def export_run(run_id: str, manager: Mgr) -> StreamingResponse:
    """Everything needed to study a run later, as one .tar.gz: run.json, snapshot.json,
    events.jsonl, summary.json and each agent's collected workspace.

    The archive is streamed while it is built: nothing is buffered whole, so the
    download starts at once and memory stays flat however large the run. (The admin
    service's /tmp is in memory and counts against its 192 MB; the one temporary file,
    the events, goes on the data disk instead.)"""
    run = _call(manager.get_run, run_id)
    snapshot = manager.snapshot(run_id)
    folder = export_name(snapshot["experiment"]["name"], run_id)
    return _stream_export([(run, snapshot, folder)], f"fishbowl-{run_id}", folder)


@app.get("/api/export")
def export_runs(manager: Mgr, runs: str = "") -> StreamingResponse:
    """Several runs in one .tar.gz, each in its own folder exactly as its own export.
    `runs`: comma-separated run ids."""
    ids = list(dict.fromkeys(r for r in runs.split(",") if r))
    if not ids:
        raise HTTPException(422, "give at least one run id: ?runs=run-a,run-b")
    if len(ids) > MAX_BATCH_EXPORT:
        raise HTTPException(422, f"at most {MAX_BATCH_EXPORT} runs per export")
    items = []
    for run_id in ids:
        run = _call(manager.get_run, run_id)
        snapshot = manager.snapshot(run_id)
        items.append((run, snapshot, export_name(snapshot["experiment"]["name"], run_id)))
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"fishbowl-{len(ids)}-runs-{stamp}"
    return _stream_export(items, name, name, top=name)


def _stream_export(items, ascii_name: str, display_name: str, top: str | None = None):
    """Stream a .tar.gz of runs, built in a thread into a pipe. `top`: a folder that
    holds every run's folder (batch exports)."""
    artifacts_root = Path(os.environ.get("FISHBOWL_ARTIFACTS", "/data/artifacts")).resolve()
    scratch: Path | None = artifacts_root.parent / "tmp"
    try:
        scratch.mkdir(parents=True, exist_ok=True)
    except OSError:  # no data disk here (a development machine, CI): the system's temp
        scratch = None
    read_fd, write_fd = os.pipe()

    def build() -> None:
        try:
            with (
                os.fdopen(write_fd, "wb") as out,
                tarfile.open(fileobj=out, mode="w|gz", compresslevel=6) as tar,
            ):
                for run, snapshot, folder in items:
                    path = f"{top}/{folder}" if top else folder
                    _write_export(tar, run, snapshot, path, artifacts_root, scratch)
        except BrokenPipeError:
            pass  # the client went away
        except Exception:
            logger.exception("export of %s failed", ascii_name)

    threading.Thread(target=build, name=f"export-{ascii_name}", daemon=True).start()

    def chunks() -> Iterator[bytes]:
        with os.fdopen(read_fd, "rb") as source:
            while chunk := source.read(EXPORT_CHUNK):
                yield chunk

    return StreamingResponse(
        chunks(),
        media_type="application/gzip",
        headers={
            # ASCII fallback, then the real name (it may be Hebrew) per RFC 6266.
            "Content-Disposition": f'attachment; filename="{ascii_name}.tar.gz"; '
            f"filename*=UTF-8''{quote(display_name)}.tar.gz"
        },
    )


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
    with tempfile.TemporaryFile(dir=scratch) as events_file:

        def stream() -> Iterator[dict[str, Any]]:
            for event in _run_events(run_id):
                events_file.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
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
    for path in artifacts:
        resolved = Path(path).resolve()
        if resolved.is_file() and resolved.is_relative_to(artifacts_root):
            tar.add(resolved, arcname=f"{folder}/workspaces/{resolved.name}")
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


@app.post("/api/runs/{run_id}/pause")
def pause_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.pause, run_id)


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.resume, run_id)


@app.post("/api/runs/{run_id}/stop")
def stop_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    """Graceful: SIGTERM, then kill after a grace period; workspaces are collected."""
    return _call(manager.stop, run_id)


@app.post("/api/runs/{run_id}/kill")
def kill_run(run_id: str, manager: Mgr) -> dict[str, Any]:
    return _call(manager.stop, run_id, "operator_kill", kill=True)


@app.post("/api/kill-all")
def kill_all(manager: Mgr) -> dict[str, Any]:
    """Emergency stop: kill every active run immediately."""
    return {"killed": manager.kill_all()}
