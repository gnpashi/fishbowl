"""Admin API for cloud workers (PLAN.md, stage 11): what the UI's Settings → Workers and
Workers pages call. Each call is passed to the fleet service, which holds the cloud token
and enforces the limits under their install-time ceilings; the admin never stores the
token (it only passes it on once)."""

from dataclasses import asdict, is_dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from lab.fleet.service import FleetError

router = APIRouter()


class TokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=300)


def _fleet(request: Request):
    manager = request.app.state.manager
    fleet = getattr(manager, "fleet", None)
    if fleet is None:
        raise HTTPException(404, "cloud workers are not set up on this server (no fleet service)")
    return fleet


async def _call(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except FleetError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/api/fleet")
async def fleet_status(request: Request) -> dict[str, Any]:
    manager = request.app.state.manager
    local = getattr(manager, "local_agents", True) if manager else True
    if manager is None or getattr(manager, "fleet", None) is None:
        return {"enabled": False, "local_agents": local}
    status = await _call(manager.fleet.status)
    return {"enabled": True, "local_agents": local, **status}


@router.put("/api/fleet/token")
async def set_token(body: TokenIn, request: Request) -> dict[str, Any]:
    return await _call(_fleet(request).set_token, body.token)


@router.delete("/api/fleet/token")
async def remove_token(request: Request) -> dict[str, Any]:
    return {"removed": await _call(_fleet(request).remove_token)}


def _limits(fleet, got) -> dict[str, Any]:
    """{limits, ceilings}: from the fleet's client as is, from a Fleet object (tests) too."""
    if is_dataclass(got):
        return {"limits": asdict(got), "ceilings": fleet.ceilings}
    return got


@router.get("/api/fleet/limits")
async def limits(request: Request) -> dict[str, Any]:
    fleet = _fleet(request)
    return _limits(fleet, await _call(fleet.limits))


@router.put("/api/fleet/limits")
async def set_limits(body: dict[str, Any], request: Request) -> dict[str, Any]:
    fleet = _fleet(request)
    return _limits(fleet, await _call(fleet.set_limits, body))


@router.get("/api/fleet/sizes")
async def sizes(request: Request) -> list[dict[str, Any]]:
    return await _call(_fleet(request).sizes)


@router.get("/api/workers")
async def workers(request: Request) -> list[dict[str, Any]]:
    return await _call(_fleet(request).list_workers)


@router.delete("/api/workers/{worker_id}")
async def delete_worker(worker_id: str, request: Request) -> dict[str, Any]:
    return await _call(_fleet(request).delete, worker_id, "operator")
