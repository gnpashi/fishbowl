"""Admin API: the control surface for experiments.

Listens only on 127.0.0.1 of the lab VM and is never attached to the network
that agent containers live on. The web UI is a client of this API.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query

from lab import __version__
from lab.store import connect, migrate, read_events
from lab.store.events import MAX_PAGE, SOURCES


@asynccontextmanager
async def lifespan(_app: FastAPI):
    conn = connect()
    try:
        migrate(conn)
    finally:
        conn.close()
    yield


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
