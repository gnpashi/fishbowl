"""Admin API: the control surface for experiments.

Listens only on 127.0.0.1 of the lab VM and is never attached to the network
that agent containers live on. The web UI is a client of this API.
"""

import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from lab import __version__
from lab.store import connect, migrate, read_events
from lab.store.budget import (
    BudgetError,
    allocate_run_budget,
    issue_credential,
    revoke_credential,
    spend,
)
from lab.store.events import MAX_PAGE, SOURCES


@asynccontextmanager
async def lifespan(_app: FastAPI):
    conn = connect()
    try:
        migrate(conn)
    finally:
        conn.close()
    if os.environ.get("FISHBOWL_CLEANUP_ON_START") == "1":
        _cleanup_orphans()
    yield


def _cleanup_orphans() -> None:
    """Kill agent containers left from before this start: nothing supervises them now."""
    from lab.runner.docker_runner import DockerRunner

    try:
        removed = DockerRunner(require_disk_quota=False).cleanup_orphans()
    except Exception as exc:  # Docker unreachable must not stop the admin API
        logger.warning("orphan cleanup skipped: %s", exc)
        return
    if removed:
        logger.warning("removed orphaned agent resources: %s", ", ".join(removed))


logger = logging.getLogger("fishbowl.admin")

app = FastAPI(title="Fishbowl Admin API", version=__version__, lifespan=lifespan)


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
