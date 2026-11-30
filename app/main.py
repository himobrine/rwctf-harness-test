from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import ValidationError

from app import __version__
from app.agent.loop import AgentLoop
from app.config import Settings
from app.contract.adapter import challenge_ack, to_turn_input, to_turn_response
from app.contract.models import ChallengeRequest, TurnRequest
from app.core.deadline import DeadlineBudget
from app.core.errors import AgentError, AuthError, BadRequest, Conflict, DeadlineExceeded
from app.core.evidence import EvidenceStore
from app.core.idempotency import IdempotencyStore
from app.core.logging import get_logger, log_event
from app.core.match import MatchStore
from app.core.memory import MemoryStore
from app.core.metrics import Metrics
from app.core.processes import CleanupService, ProcessTracker
from app.core.queue import QueueStore
from app.core.rate_limit import RateLimiter
from app.core.scheduler import Scheduler
from app.core.security import trace_id_from_headers, verify_auth
from app.models.base import ModelClient
from app.models.router import ModelRouter
from app.storage.db import Database
from app.tools.registry import ToolLimits, ToolRegistry

load_dotenv()


def _trace(request: Request) -> str:
    trace = getattr(request.state, "trace_id", "")
    if trace:
        return trace
    trace = trace_id_from_headers(request.headers) or uuid.uuid4().hex
    request.state.trace_id = trace
    return trace


def _validation_details(exc: ValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for error in exc.errors():
        details.append(
            {
                "loc": [str(item) for item in error.get("loc", [])],
                "type": str(error.get("type", "")),
                "msg": str(error.get("msg", "")),
            }
        )
    return details


def create_app(
    settings: Settings | None = None,
    *,
    model: ModelClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()

    log_file = settings.logs_dir / "agent.jsonl"
    logger = get_logger(
        "agent",
        settings.log_level,
        log_file=log_file,
        log_max_bytes=settings.log_max_bytes,
        log_backup_count=settings.log_backup_count,
    )
    tool_logger = get_logger(
        "tools",
        settings.log_level,
        log_file=log_file,
        log_max_bytes=settings.log_max_bytes,
        log_backup_count=settings.log_backup_count,
    )
    model_logger = get_logger(
        "models",
        settings.log_level,
        log_file=log_file,
        log_max_bytes=settings.log_max_bytes,
        log_backup_count=settings.log_backup_count,
    )
    metrics = Metrics()

    db = Database(settings.db_path)
    db.init_schema()
    evidence = EvidenceStore(settings.data_dir, db)
    evidence.cleanup(
        settings.evidence_ttl_seconds,
        settings.evidence_max_bytes,
        min_age_seconds=0,
    )
    memory = MemoryStore(db, logger=logger)
    match_store = MatchStore(db)
    idempotency = IdempotencyStore(db, settings.idempotency_ttl_seconds)
    queue = QueueStore(db)
    rate_limiter = RateLimiter(
        settings.rate_limit_per_minute,
        settings.rate_limit_burst,
    )
    process_tracker = ProcessTracker(
        persist_path=settings.data_dir / "run" / "processes.json",
    )
    cleanup = CleanupService(
        process_tracker,
        settings.workspace_dir,
        logger=logger,
    )
    cleanup.cleanup_stale_processes()
    cleanup.cleanup_stale_temp()
    tools = ToolRegistry(
        settings.tools_config,
        evidence,
        settings.workspace_dir,
        logger=tool_logger,
        process_tracker=process_tracker,
        limits=ToolLimits(
            memory_mb=settings.tool_memory_limit_mb,
            cpu_seconds=settings.tool_cpu_seconds,
            file_size_mb=settings.tool_file_size_mb,
            nofile=settings.tool_nofile,
        ),
        metrics=metrics,
        sandbox_backend=settings.sandbox_backend,
    )
    scheduler = Scheduler(
        max_steps_per_challenge=settings.max_steps_per_challenge,
        no_progress_limit=settings.no_progress_limit,
    )
    model_router = ModelRouter(
        settings,
        injected=model,
        logger=model_logger,
        metrics=metrics,
    )
    # Names only: never log token values.  This makes the next hosted attempt
    # self-diagnosing when the platform's variable names differ.
    env_keys = sorted(
        key
        for key in os.environ
        if key.startswith(("BENCHMARK_", "MODEL_", "OPENAI_"))
    )
    model_info = model_router.describe()
    log_event(
        model_logger,
        "model_config",
        env_keys=env_keys,
        **model_info,
    )
    if not model_info.get("configured"):
        log_event(
            model_logger,
            "model_config_missing",
            level="warning",
            message="no model configured; using deterministic planner",
            env_keys=env_keys,
        )
    loop = AgentLoop(
        settings=settings,
        memory=memory,
        tools=tools,
        model=model_router,
        scheduler=scheduler,
        queue=queue,
        match_store=match_store,
        cleanup=cleanup,
        metrics=metrics,
        logger=logger,
    )

    app = FastAPI(
        title="RWCTF Harness Agent",
        version=__version__,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.evidence = evidence
    app.state.memory = memory
    app.state.match_store = match_store
    app.state.idempotency = idempotency
    app.state.metrics = metrics
    app.state.queue = queue
    app.state.rate_limiter = rate_limiter
    app.state.process_tracker = process_tracker
    app.state.cleanup = cleanup
    app.state.tools = tools
    app.state.loop = loop
    app.state.model = model_router
    app.router.add_event_handler("shutdown", cleanup.cleanup_all)

    @app.middleware("http")
    async def trace_and_limit(request: Request, call_next):
        started = time.monotonic()
        trace = trace_id_from_headers(request.headers) or uuid.uuid4().hex
        request.state.trace_id = trace
        if request.url.path not in {"/healthz", "/metrics"}:
            client_key = request.client.host if request.client else "unknown"
            if settings.trust_proxy_headers:
                forwarded = request.headers.get("x-forwarded-for", "")
                if forwarded:
                    client_key = forwarded.split(",", 1)[0].strip() or client_key
            if not rate_limiter.allow(client_key):
                metrics.inc("rate_limited_total")
                metrics.inc(
                    "requests_total",
                    path=request.url.path,
                    status=429,
                )
                return JSONResponse(
                    {
                        "type": "error",
                        "code": "RATE_LIMITED",
                        "message": "too many requests",
                        "retryable": True,
                        "trace_id": trace,
                    },
                    status_code=429,
                    headers={
                        "X-Trace-Id": trace,
                        "Retry-After": str(rate_limiter.retry_after_seconds()),
                    },
                )
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                length = int(content_length)
            except ValueError:
                length = 0
            if length > settings.max_body_bytes:
                metrics.inc("payload_too_large_total")
                metrics.inc(
                    "requests_total",
                    path=request.url.path,
                    status=413,
                )
                return JSONResponse(
                    {
                        "type": "error",
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": "request body too large",
                        "retryable": False,
                        "trace_id": trace,
                    },
                    status_code=413,
                    headers={"X-Trace-Id": trace},
                )
        response = await call_next(request)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        metrics.inc(
            "requests_total",
            path=request.url.path,
            status=response.status_code,
        )
        metrics.observe(
            "request_latency",
            elapsed_ms,
            path=request.url.path,
        )
        response.headers["X-Trace-Id"] = trace
        return response

    async def _read_body(request: Request) -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > settings.max_body_bytes:
                raise BadRequest(
                    "request body too large",
                    code="PAYLOAD_TOO_LARGE",
                    status_code=413,
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @app.get("/")
    def root() -> dict[str, str]:
        return {
            "name": "rwctf-harness-agent",
            "version": __version__,
            "mode": "harness",
        }

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/metrics")
    def metrics_endpoint(request: Request):
        if not settings.metrics_enabled:
            return JSONResponse(
                {
                    "type": "error",
                    "code": "NOT_FOUND",
                    "message": "metrics are disabled",
                    "retryable": False,
                    "trace_id": _trace(request),
                },
                status_code=404,
            )
        if settings.metrics_token:
            authorization = request.headers.get("authorization", "")
            if not hmac.compare_digest(
                authorization,
                f"Bearer {settings.metrics_token}",
            ):
                return JSONResponse(
                    {
                        "type": "error",
                        "code": "UNAUTHORIZED",
                        "message": "invalid metrics token",
                        "retryable": False,
                        "trace_id": _trace(request),
                    },
                    status_code=401,
                )
        return PlainTextResponse(
            metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/v1/challenge")
    @app.post("/challenge")
    async def challenge(request: Request):
        trace = _trace(request)
        body = await _read_body(request)
        verify_auth(request.headers, body, settings)
        try:
            payload = ChallengeRequest.model_validate_json(body)
        except ValidationError as exc:
            raise BadRequest(
                "invalid challenge payload",
                details=_validation_details(exc),
            ) from exc
        metrics.inc("challenges_total")
        log_event(
            logger,
            "challenge_received",
            trace_id=trace,
            match_id=payload.match_id,
            challenge_id=payload.challenge_id,
        )
        return JSONResponse(challenge_ack(payload))

    @app.post("/v1/turn")
    @app.post("/turn")
    async def turn(request: Request):
        trace = _trace(request)
        body = await _read_body(request)
        verify_auth(request.headers, body, settings)
        try:
            payload = TurnRequest.model_validate_json(body)
        except ValidationError as exc:
            raise BadRequest(
                "invalid turn payload",
                details=_validation_details(exc),
            ) from exc

        fallback_challenge_id = None
        if not payload.challenge_id:
            fallback_challenge_id = queue.choose(payload.match_id)
            if fallback_challenge_id:
                log_event(
                    logger,
                    "challenge_auto_selected",
                    match_id=payload.match_id,
                    challenge_id=fallback_challenge_id,
                )
        evidence.cleanup_if_due(
            settings.evidence_ttl_seconds,
            settings.evidence_max_bytes,
        )
        turn_input = to_turn_input(
            payload,
            trace,
            fallback_challenge_id=fallback_challenge_id,
        )
        if payload.challenge_id:
            default_idempotency_key = (
                f"{payload.match_id}:{turn_input.challenge_id}:{payload.turn}"
            )
        else:
            # If the platform omits challenge_id, do not let a changing
            # queue choice split retries of the same turn across keys.
            default_idempotency_key = f"{payload.match_id}:turn-{payload.turn}"
        idempotency_key = (
            request.headers.get("Idempotency-Key")
            or request.headers.get("idempotency-key")
            or default_idempotency_key
        )
        request_hash = hashlib.sha256(body).hexdigest()
        deadline = DeadlineBudget(payload.deadline_ms)

        begin = idempotency.begin(idempotency_key, request_hash)
        if begin.status == "cached":
            metrics.inc("idempotency_hits_total")
            log_event(
                logger,
                "idempotency_hit",
                trace_id=trace,
                match_id=payload.match_id,
                challenge_id=turn_input.challenge_id,
                turn=payload.turn,
            )
            headers = {"X-Idempotent-Replay": "true"}
            return JSONResponse(begin.record.response or {}, headers=headers)

        if begin.status == "terminal":
            error = dict(begin.record.error or {})
            status_code = int(error.pop("status_code", 400))
            error.setdefault("trace_id", trace)
            return JSONResponse(error, status_code=status_code)

        if begin.status == "in_flight":
            wait_seconds = max(0.05, deadline.remaining_total_ms / 1000.0 - 0.2)
            record = idempotency.wait(idempotency_key, wait_seconds)
            if record is not None and record.status == "completed":
                return JSONResponse(
                    record.response or {},
                    headers={"X-Idempotent-Replay": "true"},
                )
            if record is not None and record.status == "failed_terminal":
                error = dict(record.error or {})
                status_code = int(error.pop("status_code", 400))
                error.setdefault("trace_id", trace)
                return JSONResponse(error, status_code=status_code)
            metrics.inc("idempotency_in_flight_total")
            return JSONResponse(
                {
                    "type": "error",
                    "code": "IN_FLIGHT",
                    "message": "the original request is still running",
                    "retryable": True,
                    "trace_id": trace,
                },
                status_code=409,
                headers={"Retry-After": "1"},
            )

        try:
            outcome = loop.run(turn_input, deadline)
            response = to_turn_response(
                status=outcome.status,
                message=outcome.message,
                flag=outcome.flag,
                usage=outcome.usage,
                trace_id=trace,
            )
            if outcome.flag is not None:
                idempotency.record_side_effect(
                    idempotency_key,
                    "flag_submit",
                    outcome.flag,
                    done=False,
                )
                idempotency.record_side_effect(
                    idempotency_key,
                    "flag_submit",
                    outcome.flag,
                    done=True,
                )
            idempotency.complete(idempotency_key, response)
            metrics.inc("turns_total", status=outcome.status)
            if outcome.flag is not None:
                metrics.inc("flag_submit_total")
            log_event(
                logger,
                "turn_completed",
                trace_id=trace,
                match_id=payload.match_id,
                challenge_id=turn_input.challenge_id,
                turn=payload.turn,
                status=outcome.status,
                steps=outcome.usage.steps,
                tool_calls=outcome.usage.tool_calls,
            )
            return JSONResponse(response)
        except DeadlineExceeded as exc:
            error = exc.to_dict(trace)
            error["status_code"] = exc.status_code
            idempotency.fail(idempotency_key, error, retryable=True)
            raise
        except AgentError as exc:
            error = exc.to_dict(trace)
            error["status_code"] = exc.status_code
            idempotency.fail(idempotency_key, error, retryable=exc.retryable)
            raise
        except Exception as exc:  # noqa: BLE001 - convert to a contract error
            log_event(
                logger,
                "unhandled_error",
                level="error",
                trace_id=trace,
                error=str(exc),
            )
            error = {
                "type": "error",
                "code": "INTERNAL",
                "message": "internal error",
                "retryable": True,
                "trace_id": trace,
                "status_code": 500,
            }
            idempotency.fail(idempotency_key, error, retryable=True)
            raise

    @app.exception_handler(AuthError)
    async def auth_error_handler(request: Request, exc: AuthError):
        trace = _trace(request)
        metrics.inc("auth_failures_total")
        metrics.inc("errors_total", code=exc.code)
        return JSONResponse(exc.to_dict(trace), status_code=exc.status_code)

    @app.exception_handler(Conflict)
    async def conflict_handler(request: Request, exc: Conflict):
        trace = _trace(request)
        metrics.inc("errors_total", code=exc.code)
        return JSONResponse(exc.to_dict(trace), status_code=exc.status_code)

    @app.exception_handler(AgentError)
    async def agent_error_handler(request: Request, exc: AgentError):
        trace = _trace(request)
        metrics.inc("errors_total", code=exc.code)
        return JSONResponse(exc.to_dict(trace), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(request: Request, exc: RequestValidationError):
        trace = _trace(request)
        metrics.inc("errors_total", code="INVALID_PAYLOAD")
        return JSONResponse(
            {
                "type": "error",
                "code": "INVALID_PAYLOAD",
                "message": "invalid request",
                "retryable": False,
                "trace_id": trace,
                "details": _validation_details(exc),
            },
            status_code=400,
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        trace = _trace(request)
        metrics.inc("errors_total", code="INTERNAL")
        log_event(
            logger,
            "unhandled_error",
            level="error",
            trace_id=trace,
            error=str(exc),
        )
        return JSONResponse(
            {
                "type": "error",
                "code": "INTERNAL",
                "message": "internal error",
                "retryable": True,
                "trace_id": trace,
            },
            status_code=500,
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=app.state.settings.host,
        port=app.state.settings.port,
    )