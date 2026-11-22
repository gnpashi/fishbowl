"""Agent Gateway: the only endpoint an agent container can reach.

It proxies LLM calls with budget enforcement, and later will broker messages
between agents and accept reports. Provider API keys live here, never in agents.

Every model call goes: authenticate -> validate -> cap max_tokens -> reserve the
worst-case cost (budget + rate checked atomically) -> call the provider ->
settle the actual cost. Each step is recorded as an event.
"""

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import anyio.to_thread
import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from lab import __version__, provider_keys
from lab.gateway import files, messages, monitor, sampling
from lab.gateway.config import ProvidersConfig, extra_models_path, load_providers
from lab.gateway.pricing import (
    actual_nusd,
    input_tokens_bound,
    off_peak_call,
    output_tokens_that_fit,
    prompt_shape,
    reported_nusd,
    reservation_nusd,
)
from lab.gateway.providers import call_provider
from lab.store import append_event, connect, conversation, migrate
from lab.store.budget import (
    BudgetBusy,
    BudgetExceeded,
    CallsExhausted,
    Credential,
    RateLimited,
    calls_left,
    lookup_credential,
    nusd_to_usd,
    pools_of,
    record_rejection,
    reserve,
    settle,
    spend,
)
from lab.store.events import MAX_PAYLOAD_BYTES

MAX_REQUEST_BYTES = 2_000_000
MAX_REPORT_BYTES = 64_000
MAX_REPORTS_PER_MIN = 60
REPORT_KINDS = frozenset({"progress", "status", "artifact", "note"})
# Leave room in the event payload for the fields around the messages.
MAX_LOGGED_MESSAGES_BYTES = MAX_PAYLOAD_BYTES - 50_000


DEFAULT_THREADS = 100  # concurrent model calls (each waits for the provider in a thread)


def create_app(
    providers: ProvidersConfig | None = None,
    transport: httpx.BaseTransport | None = None,
    monitor_providers: bool | None = None,
) -> FastAPI:
    """Build the gateway. Tests pass a config and a mock HTTP transport. The provider
    monitor (keys, balances) runs in the service, not in tests, unless asked."""
    if monitor_providers is None:
        monitor_providers = providers is None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.providers = providers or load_providers()
        app.state.fixed_providers = providers is not None
        app.state.extra_mtime = _extra_mtime()
        # Every model call waits for the provider in a thread of its own: the default
        # of 40 threads would queue 100 agents. (Idle threads cost almost nothing.)
        threads = int(os.environ.get("FISHBOWL_GATEWAY_THREADS", DEFAULT_THREADS))
        anyio.to_thread.current_default_thread_limiter().total_tokens = threads
        app.state.threads = threads
        app.state.http = httpx.Client(
            transport=transport,
            limits=httpx.Limits(max_connections=threads + 10, max_keepalive_connections=50),
        )
        conn = connect()
        try:
            migrate(conn)
        finally:
            conn.close()
        stop = threading.Event()
        if monitor_providers:
            monitor.start(app.state.http, app.state.providers, stop)
        uplink = None
        if os.environ.get("FISHBOWL_UPLINK") == "1":  # cloud workers (PLAN.md, stage 11)
            from lab.gateway.uplink import Uplink, targets_from_db

            port = int(os.environ.get("FISHBOWL_GATEWAY_PORT", "8080"))
            uplink = Uplink(targets_from_db(), gateway=("127.0.0.1", port))
            uplink.start_thread()
        yield
        stop.set()
        if uplink:
            uplink.stop()
        app.state.http.close()

    # No schema or docs pages: agents can reach this service, and a map of its
    # endpoints would hand them affordances an experiment did not grant (an
    # isolated agent found /messages through /openapi.json). Enforcement does
    # not depend on this; it only keeps the experimental condition clean.
    app = FastAPI(
        title="Fishbowl Agent Gateway",
        version=__version__,
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )

    def get_db() -> Iterator[sqlite3.Connection]:
        conn = connect()
        try:
            yield conn
        finally:
            conn.close()

    Db = Annotated[sqlite3.Connection, Depends(get_db)]

    def authenticate(request: Request, db: Db) -> Credential | JSONResponse:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        cred = lookup_credential(db, token.strip()) if scheme.lower() == "bearer" else None
        if cred is None:
            return _error(401, "invalid or missing gateway token", "authentication_error")
        return cred

    Auth = Annotated[Credential | JSONResponse, Depends(authenticate)]

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "gateway", "version": __version__}

    @app.get("/v1/models")
    def list_models(cred: Auth, request: Request):
        if isinstance(cred, JSONResponse):
            return cred
        config: ProvidersConfig = request.app.state.providers
        return {
            "object": "list",
            "data": [
                {"id": name, "object": "model", "owned_by": "fishbowl"}
                for name in cred.allowed_models
                if name in config.models
            ],
        }

    @app.get("/self")
    def whoami(cred: Auth, db: Db):
        if isinstance(cred, JSONResponse):
            return cred
        return {
            "agent_id": cred.agent_id,
            "run_id": cred.run_id,
            "allowed_models": list(cred.allowed_models),
            "max_output_tokens": cred.max_output_tokens,
            "rate_per_min": cred.rate_per_min,
            "budget": spend(db, cred.run_id, cred.agent_id).to_dict(),
            **messages.membership(db, cred).to_dict(),
            "message_budget": messages.message_budget(db, cred),
            "shared_spaces": [
                {"name": n, "members": m} for n, m in sorted(files.spaces_of(db, cred).items())
            ],
            "shared_budgets": [
                {"pool": pool, **spend(db, cred.run_id, pool=pool).to_dict()}
                for pool in pools_of(db, cred.run_id, cred.agent_id)
            ],
        }

    @app.post("/messages")
    async def send_message(request: Request, cred: Auth, db: Db):
        """Post to a channel ({"channel", "text"}) or to one agent ({"to", "text"})."""
        if isinstance(cred, JSONResponse):
            return cred
        raw = await request.body()
        return await run_in_threadpool(_send_message, db, cred, raw)

    @app.get("/messages")
    def read_messages(cred: Auth, db: Db, since: int = 0):
        """Messages for this agent after `since` (its channels and direct messages)."""
        if isinstance(cred, JSONResponse):
            return cred
        return messages.read(db, cred, max(0, since))

    @app.get("/files")
    def list_shared_files(cred: Auth, db: Db, space: str = ""):
        """Files in a shared space this agent belongs to."""
        if isinstance(cred, JSONResponse):
            return cred
        return _files_call(db, cred, files.list_files, space)

    @app.get("/files/read")
    def read_shared_file(cred: Auth, db: Db, space: str = "", path: str = ""):
        if isinstance(cred, JSONResponse):
            return cred
        return _files_call(db, cred, files.read_file, space, path)

    @app.post("/files/write")
    async def write_shared_file(request: Request, cred: Auth, db: Db):
        """{"space", "path", "content", "base_version"?}; "delete": true removes the file."""
        if isinstance(cred, JSONResponse):
            return cred
        raw = await request.body()
        return await run_in_threadpool(_write_file, db, cred, raw)

    @app.post("/report")
    async def report(request: Request, cred: Auth, db: Db):
        """Self-reported progress from the agent, recorded with source 'agent'.

        These are claims, kept apart from what the gateway itself observed (llm.*).
        """
        if isinstance(cred, JSONResponse):
            return cred
        raw = await request.body()
        return await run_in_threadpool(_record_report, db, cred, raw)

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request, cred: Auth, db: Db):
        if isinstance(cred, JSONResponse):
            return cred
        raw = await request.body()
        # The DB and the provider call block; run them off the event loop so one slow
        # model call does not stall every other agent.
        return await run_in_threadpool(
            _complete, _providers(request.app), request.app.state.http, db, cred, raw
        )

    return app


def _complete(
    config: ProvidersConfig,
    http: httpx.Client,
    db: sqlite3.Connection,
    cred: Credential,
    raw: bytes,
) -> JSONResponse:
    if len(raw) > MAX_REQUEST_BYTES:
        return _reject(db, cred, 413, "request_too_large", "request body too large")
    try:
        body = json.loads(raw)
    except ValueError:
        return _reject(db, cred, 400, "invalid_json", "request body is not valid JSON")
    problem = _validate(body)
    if problem:
        return _reject(db, cred, 400, "invalid_request", problem)

    # A run managed by the experiment manager gets service only while it runs: a
    # paused or stopped run is refused even if a request slips through.
    run = db.execute("SELECT state FROM runs WHERE id = ?", (cred.run_id,)).fetchone()
    if run is not None and run["state"] not in ("starting", "running"):
        return _reject(db, cred, 503, "run_not_running", f"the run is {run['state']}")

    lab_model = body["model"]
    model = config.models.get(lab_model)
    if lab_model not in cred.allowed_models or model is None:
        return _reject(db, cred, 403, "model_not_allowed", f"model {lab_model!r} is not allowed")
    provider = config.providers[model.provider]
    if provider.kind == "openai" and not provider_keys.provider_key(
        model.provider, provider.key_env
    ):
        return _reject(
            db, cred, 503, "provider_unavailable", f"provider {model.provider!r} not configured"
        )

    requested = body.get("max_completion_tokens") or body.get("max_tokens")
    caps = [cred.max_output_tokens, model.max_output]
    if isinstance(requested, int) and requested > 0:
        caps.append(requested)
    max_tokens = min(caps)

    upstream_body = {
        k: v for k, v in body.items() if k not in ("max_completion_tokens", "stream_options")
    }
    upstream_body.update({"model": model.upstream, "max_tokens": max_tokens, "stream": False})
    upstream_body, sampling_record = sampling.apply(
        upstream_body, sampling.conditions(db, cred), model.sampling_params
    )

    request_id = uuid.uuid4().hex
    input_upper, input_basis = input_tokens_bound(upstream_body, _previous_call(db, cred))
    reserved = reservation_nusd(model, input_upper, max_tokens)
    # The last calls of an agent: if its worst case does not fit in what is left (what is
    # really spent; calls in flight are budget_busy's business), ask for fewer output
    # tokens so that it does, down to a floor. Below the floor it is refused as before.
    cut_from = None
    available = _unspent_nusd(db, cred)
    if reserved > available:
        fits = output_tokens_that_fit(model, input_upper, available)
        if MIN_OUTPUT_TOKENS <= fits < max_tokens:
            cut_from, max_tokens = max_tokens, fits
            upstream_body["max_tokens"] = max_tokens
            reserved = reservation_nusd(model, input_upper, max_tokens)
    try:
        reservation_id = reserve(
            db,
            cred,
            request_id=request_id,
            amount_nusd=reserved,
            event_payload={
                "model": lab_model,
                "provider": model.provider,
                "upstream_model": model.upstream,
                "max_tokens": max_tokens,
                "input_tokens_upper_bound": input_upper,
                "input_bound": input_basis,
                "prompt_shape": prompt_shape(upstream_body),
                **({"max_tokens_cut_from": cut_from} if cut_from else {}),
                "reserved_usd": nusd_to_usd(reserved),
                "params": {
                    k: v for k, v in upstream_body.items() if k not in ("messages", "model")
                },
                **({"sampling": sampling_record} if sampling_record else {}),
                **_loggable_messages(db, cred, upstream_body.get("messages")),
            },
        )
    except CallsExhausted as exc:
        return _reject(
            db, cred, 402, "calls", str(exc), extra={"scope": exc.scope, "max_calls": exc.limit}
        )
    except BudgetBusy as exc:  # (a RateLimited: the agent waits, as for the rate)
        response = _reject(
            db, cred, 429, "budget_busy", str(exc),
            extra={"retry_after_s": exc.retry_after_s, "scope": exc.scope},
        )  # fmt: skip
        response.headers["Retry-After"] = str(exc.retry_after_s)
        return response
    except RateLimited as exc:
        response = _reject(
            db, cred, 429, "rate", str(exc), extra={"retry_after_s": exc.retry_after_s}
        )
        response.headers["Retry-After"] = str(exc.retry_after_s)
        return response
    except BudgetExceeded as exc:
        return _reject(
            db,
            cred,
            402,
            "budget",
            str(exc),
            extra={"scope": exc.scope, "needed_usd": nusd_to_usd(exc.needed_nusd)},
        )

    started = wall_clock()
    result = call_provider(http, provider, model.provider, upstream_body)
    # The reservation was priced at peak; the settlement uses off-peak prices only if
    # the whole call fell outside the provider's peak hours.
    off_peak = off_peak_call(provider, model, started, wall_clock())

    if result.ok:
        usage = result.body.get("usage") or {}
        by_tokens = actual_nusd(model, usage, off_peak=off_peak)
        reported = reported_nusd(usage) if provider.cost_in_usage else None
        # The provider's own charge when it reports one (and the token count is known:
        # the conversation's bound for the next call rests on it); else from tokens.
        cost = reported if reported is not None and by_tokens is not None else by_tokens
        cost_source = "provider" if cost is not None and cost == reported else "tokens"
        usage_known = cost is not None
        after = settle(
            db,
            cred,
            reservation_id=reservation_id,
            request_id=request_id,
            amount_nusd=cost if usage_known else reserved,
            event_type="llm.response",
            event_payload={
                "choices": result.body.get("choices"),
                "usage": result.body.get("usage"),
                "usage_known": usage_known,
                "cost_source": cost_source,
                **(
                    {"tokens_usd": nusd_to_usd(by_tokens)}
                    if by_tokens is not None and cost_source == "provider"
                    else {}
                ),
                "price_period": "off_peak" if off_peak else "peak",
                "actual_usd": nusd_to_usd(cost if usage_known else reserved),
                "latency_ms": result.latency_ms,
            },
        )
        response = JSONResponse(result.body)
        response.headers["x-remaining-usd"] = f"{nusd_to_usd(after.remaining_nusd):.9f}"
        left = calls_left(db, cred)
        if left is not None:
            response.headers["x-remaining-calls"] = str(max(0, left))
        return response

    # Failure. A 4xx error response is the provider refusing the request, so nothing
    # was charged. Anything else (5xx, timeout, broken response) may have been
    # charged: settle the full reservation to stay on the safe side.
    refused = result.error is None and 400 <= result.status_code < 500
    charged = 0 if refused else reserved
    settle(
        db,
        cred,
        reservation_id=reservation_id,
        request_id=request_id,
        amount_nusd=charged,
        event_type="llm.error",
        event_payload={
            "status_code": result.status_code,
            "error": result.error or _provider_error_message(result.body),
            "charged_usd": nusd_to_usd(charged),
            "assumed_charged": not refused,
            "latency_ms": result.latency_ms,
        },
    )
    if refused:
        return JSONResponse(result.body, status_code=result.status_code)
    return _error(502, result.error or "provider error", "provider_error")


def _send_message(db: sqlite3.Connection, cred: Credential, raw: bytes) -> JSONResponse:
    run = db.execute("SELECT state FROM runs WHERE id = ?", (cred.run_id,)).fetchone()
    if run is not None and run["state"] not in ("starting", "running"):
        return _error(503, f"the run is {run['state']}", "server_error", "run_not_running")
    try:
        body = json.loads(raw) if len(raw) <= 2 * messages.MAX_TEXT_CHARS * 4 else None
    except ValueError:
        body = None
    try:
        sent = messages.send(db, cred, body if isinstance(body, dict) else {})
    except messages.MessageRefused as exc:
        return _error(exc.status, str(exc), "invalid_request_error", exc.reason)
    return JSONResponse(sent)


def _run_live(db: sqlite3.Connection, cred: Credential) -> JSONResponse | None:
    run = db.execute("SELECT state FROM runs WHERE id = ?", (cred.run_id,)).fetchone()
    if run is not None and run["state"] not in ("starting", "running"):
        return _error(503, f"the run is {run['state']}", "server_error", "run_not_running")
    return None


def _files_call(db: sqlite3.Connection, cred: Credential, fn, *args) -> JSONResponse:
    stopped = _run_live(db, cred)
    if stopped:
        return stopped
    try:
        return JSONResponse(fn(db, cred, *args))
    except files.FileRefused as exc:
        return _error(exc.status, str(exc), "invalid_request_error", exc.reason)


def _write_file(db: sqlite3.Connection, cred: Credential, raw: bytes) -> JSONResponse:
    if len(raw) > files.MAX_FILE_BYTES * 7:  # JSON escaping can grow text up to ~6x
        return _error(413, "request too large", "invalid_request_error", "too_large")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return _error(400, "body must be a JSON object", "invalid_request_error", "invalid")
    base = body.get("base_version")
    if base is not None and (not isinstance(base, int) or base < 0):
        return _error(400, "'base_version' must be a whole number", "invalid_request_error")
    return _files_call(db, cred, files.write_file, body.get("space"), body.get("path"),
                       body.get("content"), base, body.get("delete") is True)  # fmt: skip


def _record_report(db: sqlite3.Connection, cred: Credential, raw: bytes) -> JSONResponse:
    if len(raw) > MAX_REPORT_BYTES:
        return _error(413, f"report larger than {MAX_REPORT_BYTES} bytes", "invalid_request_error")
    try:
        body = json.loads(raw)
    except ValueError:
        return _error(400, "report is not valid JSON", "invalid_request_error")
    if not isinstance(body, dict) or body.get("kind") not in REPORT_KINDS:
        return _error(400, f"'kind' must be one of {sorted(REPORT_KINDS)}", "invalid_request_error")
    data = body.get("data", {})
    if not isinstance(data, dict):
        return _error(400, "'data' must be a JSON object", "invalid_request_error")
    since = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="milliseconds")
    recent = db.execute(
        "SELECT COUNT(*) FROM events WHERE run_id = ? AND agent_id = ? AND type = 'agent.report'"
        " AND ts > ?",
        (cred.run_id, cred.agent_id, since.replace("+00:00", "Z")),
    ).fetchone()[0]
    if recent >= MAX_REPORTS_PER_MIN:
        return _error(429, f"at most {MAX_REPORTS_PER_MIN} reports per minute", "rate_limit_error")
    append_event(
        db,
        experiment_id=cred.experiment_id,
        run_id=cred.run_id,
        agent_id=cred.agent_id,
        source="agent",
        type="agent.report",
        payload={"kind": body["kind"], "data": data},
    )
    return JSONResponse({"ok": True})


def _extra_mtime() -> float | None:
    try:
        return extra_models_path().stat().st_mtime
    except OSError:
        return None


def _providers(app) -> ProvidersConfig:
    """The provider config, reloaded when a model was added or removed in the UI."""
    if not app.state.fixed_providers:
        mtime = _extra_mtime()
        if mtime != app.state.extra_mtime:
            app.state.providers = load_providers()
            app.state.extra_mtime = mtime
    return app.state.providers


def wall_clock() -> float:
    """Time used to pick peak or off-peak prices (replaced in tests)."""
    return time.time()


def _validate(body: Any) -> str | None:
    if not isinstance(body, dict):
        return "request body must be a JSON object"
    if not isinstance(body.get("model"), str):
        return "'model' is required"
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return "'messages' must be a non-empty list"
    if body.get("stream"):
        return "streaming is not supported by the gateway yet"
    if body.get("n") not in (None, 1):
        return "only n=1 is supported"
    for key in ("max_tokens", "max_completion_tokens"):
        value = body.get(key)
        if value is not None and (not isinstance(value, int) or value <= 0):
            return f"'{key}' must be a positive integer"
    return None


MIN_OUTPUT_TOKENS = 1024  # a call is never cut to fewer output tokens than this to fit


def _previous_call(db: sqlite3.Connection, cred: Credential) -> dict[str, Any] | None:
    """This agent's previous model call, if it was answered with a known prompt size: its
    message hashes, prompt shape and the provider's prompt token count."""
    row = db.execute(
        "SELECT payload FROM events WHERE run_id = ? AND agent_id = ? AND type = 'llm.request'"
        " ORDER BY id DESC LIMIT 1",
        (cred.run_id, cred.agent_id),
    ).fetchone()
    if row is None:
        return None
    request = json.loads(row[0])
    answer = db.execute(
        "SELECT payload FROM events WHERE run_id = ? AND agent_id = ? AND type = 'llm.response'"
        " AND json_extract(payload, '$.request_id') = ? LIMIT 1",
        (cred.run_id, cred.agent_id, request.get("request_id")),
    ).fetchone()
    if answer is None:
        return None
    response = json.loads(answer[0])
    usage = response.get("usage") or {}
    if not response.get("usage_known") or not isinstance(usage.get("prompt_tokens"), int):
        return None
    return {"hashes": request.get("message_hashes") or [], "shape": request.get("prompt_shape"),
            "prompt_tokens": usage["prompt_tokens"]}  # fmt: skip


def _unspent_nusd(db: sqlite3.Connection, cred: Credential) -> int:
    """The least that is left unspent (budget minus settled) in any budget this call
    draws on: the agent's, the run's, its pools'."""
    current = [spend(db, cred.run_id, cred.agent_id), spend(db, cred.run_id)]
    current += [spend(db, cred.run_id, pool=p) for p in pools_of(db, cred.run_id, cred.agent_id)]
    return min(c.budget_nusd - c.settled_nusd for c in current)


def _loggable_messages(db: sqlite3.Connection, cred: Credential, messages: Any) -> dict[str, Any]:
    """The conversation for the llm.request event: only what is new since this agent's
    previous call (see lab.store.conversation), cut if it still would not fit."""
    previous = db.execute(
        "SELECT payload FROM events WHERE run_id = ? AND agent_id = ? AND type = 'llm.request'"
        " ORDER BY id DESC LIMIT 1",
        (cred.run_id, cred.agent_id),
    ).fetchone()
    previous_hashes = json.loads(previous[0]).get("message_hashes", []) if previous else []
    logged = conversation.delta(previous_hashes, messages)
    encoded = json.dumps(logged["new_messages"], ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_LOGGED_MESSAGES_BYTES:
        tail, size = [], 0
        for message in reversed(logged["new_messages"]):
            item = len(json.dumps(message, ensure_ascii=False).encode("utf-8"))
            if size + item > MAX_LOGGED_MESSAGES_BYTES // 2:
                break
            tail.insert(0, message)
            size += item
        logged["new_messages"] = tail
        logged["new_messages_truncated"] = True
        logged["new_messages_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return logged


def _provider_error_message(body: dict[str, Any] | None) -> str:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))[:500]
    return ""


def _error(status: int, message: str, error_type: str, code: str | None = None) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": error_type, "code": code or error_type}},
        status_code=status,
    )


def _reject(
    db: sqlite3.Connection,
    cred: Credential,
    status: int,
    reason: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    record_rejection(db, cred, {"reason": reason, "message": message, **(extra or {})})
    return _error(
        status, message, "invalid_request_error" if status < 500 else "server_error", reason
    )


app = create_app()
