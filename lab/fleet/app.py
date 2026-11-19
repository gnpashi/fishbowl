"""The fleet service's API (PLAN.md, stage 11): reached by the admin service only.

It sits on the control network (with the admin) and on an egress network of its own (to
the cloud provider's API); the gateway, which agents reach, is on neither. It holds the
cloud token on its own volume, never returns it, and runs the boot/delete/reaper loop.
"""

import base64
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from lab.fleet.service import Fleet, FleetBusy, FleetError
from lab.store import connect, migrate

TICK_S = float(os.environ.get("FISHBOWL_FLEET_TICK_S", "15"))
logger = logging.getLogger("fishbowl.fleet")


def make_fleet() -> Fleet:
    return Fleet(
        state_dir=os.environ.get("FISHBOWL_FLEET_STATE", "/fleet"),
        docker_certs_dir=os.environ.get("FISHBOWL_WORKER_DOCKER_CERTS", "/worker-certs"),
        uplink_certs_dir=os.environ.get("FISHBOWL_WORKERS_DIR", "/data/workers"),
        control_ip=os.environ.get("FISHBOWL_CONTROL_IP") or None,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = connect()
    try:
        migrate(conn)
    finally:
        conn.close()
    fleet = make_fleet()
    app.state.fleet = fleet
    stop = threading.Event()

    def loop():
        while not stop.wait(TICK_S):
            try:
                fleet.tick()
            except Exception:
                logger.exception("fleet tick failed")

    thread = threading.Thread(target=loop, name="fleet", daemon=True)
    thread.start()
    yield
    stop.set()


app = FastAPI(title="Fishbowl fleet", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)  # fmt: skip


@app.exception_handler(Exception)
async def unexpected(_request: Request, exc: Exception):  # the admin shows this: say what
    logger.exception("fleet request failed")
    return JSONResponse({"detail": f"fleet service error: {type(exc).__name__}: {exc}"[:500]},
                        status_code=500)  # fmt: skip


@app.exception_handler(FleetError)
async def fleet_error(_request: Request, exc: FleetError):
    return JSONResponse({"detail": str(exc), "busy": isinstance(exc, FleetBusy)},
                        status_code=exc.status)  # fmt: skip


def _fleet(request: Request) -> Fleet:
    return request.app.state.fleet


class TokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=300)


class WorkerIn(BaseModel):
    run_id: str
    experiment_id: str
    size: str | None = None
    hours: float | None = None


class DetailIn(BaseModel):
    detail: str = ""
    checks: dict[str, Any] | None = None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/status")
def status(request: Request) -> dict[str, Any]:
    return _fleet(request).status()


@app.put("/token")
def set_token(body: TokenIn, request: Request) -> dict[str, Any]:
    return _fleet(request).set_token(body.token)


@app.delete("/token")
def remove_token(request: Request) -> dict[str, Any]:
    return {"removed": _fleet(request).remove_token()}


@app.get("/limits")
def limits(request: Request) -> dict[str, Any]:
    fleet = _fleet(request)
    from dataclasses import asdict

    return {"limits": asdict(fleet.limits()), "ceilings": fleet.ceilings}


@app.put("/limits")
def set_limits(body: dict[str, Any], request: Request) -> dict[str, Any]:
    from dataclasses import asdict

    fleet = _fleet(request)
    return {"limits": asdict(fleet.set_limits(body)), "ceilings": fleet.ceilings}


@app.get("/sizes")
def sizes(request: Request) -> list[dict[str, Any]]:
    return _fleet(request).sizes()


@app.get("/workers")
def workers(request: Request) -> list[dict[str, Any]]:
    return _fleet(request).list_workers()


@app.post("/workers", status_code=201)
def request_worker(body: WorkerIn, request: Request) -> dict[str, Any]:
    return _fleet(request).request(run_id=body.run_id, experiment_id=body.experiment_id,
                                   size=body.size, hours=body.hours)  # fmt: skip


@app.get("/workers/{worker_id}")
def get_worker(worker_id: str, request: Request) -> dict[str, Any]:
    fleet = _fleet(request)
    return fleet.describe(fleet.get(worker_id))


@app.get("/workers/{worker_id}/relay-files")
def relay_files(worker_id: str, request: Request) -> dict[str, str]:
    files = _fleet(request).relay_files(worker_id)
    if not files:
        raise HTTPException(404, "no relay files for this worker")
    return {name: base64.b64encode(data).decode() for name, data in files.items()}


@app.post("/workers/{worker_id}/ready")
def ready(worker_id: str, body: DetailIn, request: Request) -> dict[str, Any]:
    return _fleet(request).mark_ready(worker_id, body.checks)


@app.post("/workers/{worker_id}/failed")
def failed(worker_id: str, body: DetailIn, request: Request) -> dict[str, Any]:
    return _fleet(request).mark_failed(worker_id, body.detail or "failed")


@app.post("/workers/{worker_id}/release")
def release(worker_id: str, request: Request) -> dict[str, Any]:
    return _fleet(request).release(worker_id)


@app.delete("/workers/{worker_id}")
def delete(worker_id: str, request: Request) -> dict[str, Any]:
    return _fleet(request).delete(worker_id, "operator")
