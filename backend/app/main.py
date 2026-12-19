"""
RepoMind Backend – FastAPI Application Entry Point
===================================================
Creates and configures the FastAPI application, OpenAPI visibility controls,
standardized error responses, ASGI rate-limit headers, CORS policy, routers,
and lifecycle startup recovery/shutdown draining.
"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1.router import api_router
from app.core.config import Settings, settings
from app.core.logging import get_logger, setup_logging
from app.database.session import check_database_connection, engine
from app.schemas.error import clean_validation_errors, error_code_for_status
from app.security.rate_limit import (
    MAX_LOGIN_BODY_BYTES,
    RateLimitExceededError,
    enforce_auth_refresh_rate_limit,
    enforce_auth_register_rate_limit,
    enforce_login_ip_admission,
    enforce_login_post_body_rate_limit,
    limiter,
)
from app.services.concurrency import (
    begin_agent_shutdown,
    close_agent_writes,
    drain_all_agent_tasks,
    get_tracked_agent_task_count,
    is_agent_shutdown_in_progress,
    reset_agent_shutdown,
)

# Initialize logging before anything else
setup_logging()
logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _BodyReadResult:
    status: Literal["ok", "oversized", "timeout", "disconnected"]
    body: bytes = b""


async def _read_bounded_request_body(
    scope: Scope,
    receive: Receive,
    *,
    max_bytes: int,
    timeout_seconds: float,
) -> _BodyReadResult:
    """
    Read an ASGI login request body within strict size (`max_bytes`) and total wall-clock
    (`timeout_seconds`) bounds while detecting `http.disconnect` explicitly without
    spawning extra receive tasks.
    """
    headers = MutableHeaders(scope=scope)
    raw_content_length = headers.get("content-length")
    if raw_content_length is not None:
        try:
            if int(raw_content_length) > max_bytes:
                return _BodyReadResult(status="oversized")
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    try:
        async with asyncio.timeout(timeout_seconds):
            while True:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "http.disconnect":
                    return _BodyReadResult(status="disconnected")
                if msg_type != "http.request":
                    continue
                body_part = message.get("body", b"")
                if body_part:
                    total += len(body_part)
                    if total > max_bytes:
                        return _BodyReadResult(status="oversized")
                    chunks.append(body_part)
                if not message.get("more_body", False):
                    break
    except TimeoutError:
        return _BodyReadResult(status="timeout")
    return _BodyReadResult(status="ok", body=b"".join(chunks))


async def _send_early_error_response(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
    detail: str,
    error_code: str,
    headers: Optional[dict[str, str]] = None,
) -> None:
    response = JSONResponse(
        status_code=status_code,
        content={"detail": detail, "error_code": error_code},
        headers=headers or {},
    )
    await response(scope, receive, send)


class RateLimitHeaderMiddleware:
    """
    Raw ASGI middleware handling two non-buffering tasks:
      1. Enforces pre-body-parse rate limits on public `/api/v1/auth/{login,register,refresh}`
         routes (with two-stage IP-then-account admission and bounded body-read timeout on
         `/login`) so slowloris uploads, malformed JSON, invalid UTF-8, and oversized payloads
         cannot occupy request resources or bypass rate limits.
      2. Propagates computed `X-RateLimit-*` headers from `scope['state']['rate_limit_headers']`
         onto all HTTP responses (JSON, 408, 413, 422, 401, and SSE StreamingResponse frames)
         without buffering streamed response bodies or altering SSE cancellation semantics.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "").upper()
        norm_path = (scope.get("path") or "").rstrip("/")
        app_receive = receive

        if method == "POST" and norm_path in (
            "/api/v1/auth/login",
            "/api/v1/auth/register",
            "/api/v1/auth/refresh",
        ):
            scope.setdefault("state", {})
            req = Request(scope, receive=receive)
            if norm_path == "/api/v1/auth/login":
                try:
                    # Stage A: IP admission BEFORE reading any request-body bytes.
                    client_ip = await enforce_login_ip_admission(req)
                except RateLimitExceededError as exc:
                    await _send_early_error_response(
                        scope,
                        receive,
                        send,
                        status_code=429,
                        detail=str(exc.detail),
                        error_code="rate_limit_exceeded",
                        headers=dict(exc.headers),
                    )
                    return

                read_result = await _read_bounded_request_body(
                    scope,
                    receive,
                    max_bytes=MAX_LOGIN_BODY_BYTES,
                    timeout_seconds=settings.login_body_read_timeout_seconds,
                )
                if read_result.status == "disconnected":
                    logger.info("login_request_client_disconnected")
                    return
                if read_result.status == "timeout":
                    state_hdrs = dict(scope.get("state", {}).get("rate_limit_headers") or {})
                    await _send_early_error_response(
                        scope,
                        receive,
                        send,
                        status_code=408,
                        detail="Request body timed out.",
                        error_code="request_timeout",
                        headers=state_hdrs,
                    )
                    return

                is_oversized = read_result.status == "oversized"
                try:
                    # Stage B: Account or malformed-IP accounting ONLY (IP admitted in Stage A).
                    await enforce_login_post_body_rate_limit(
                        req,
                        read_result.body,
                        is_oversized=is_oversized,
                        client_ip=client_ip,
                    )
                except RateLimitExceededError as exc:
                    await _send_early_error_response(
                        scope,
                        receive,
                        send,
                        status_code=429,
                        detail=str(exc.detail),
                        error_code="rate_limit_exceeded",
                        headers=dict(exc.headers),
                    )
                    return

                if is_oversized:
                    state_hdrs = dict(scope.get("state", {}).get("rate_limit_headers") or {})
                    await _send_early_error_response(
                        scope,
                        receive,
                        send,
                        status_code=413,
                        detail="Login payload exceeds maximum allowed size.",
                        error_code="payload_too_large",
                        headers=state_hdrs,
                    )
                    return

                raw_body = read_result.body
                sent_body = False

                async def _replay_receive() -> Message:
                    nonlocal sent_body
                    if not sent_body:
                        sent_body = True
                        return {
                            "type": "http.request",
                            "body": raw_body,
                            "more_body": False,
                        }
                    return await receive()

                app_receive = _replay_receive
            else:
                try:
                    if norm_path == "/api/v1/auth/register":
                        await enforce_auth_register_rate_limit(req)
                    elif norm_path == "/api/v1/auth/refresh":
                        await enforce_auth_refresh_rate_limit(req)
                except RateLimitExceededError as exc:
                    await _send_early_error_response(
                        scope,
                        receive,
                        send,
                        status_code=429,
                        detail=str(exc.detail),
                        error_code="rate_limit_exceeded",
                        headers=dict(exc.headers),
                    )
                    return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                state = scope.get("state")
                hdrs = (
                    state.get("rate_limit_headers")
                    if isinstance(state, dict)
                    else getattr(state, "rate_limit_headers", None)
                )
                if hdrs:
                    headers = MutableHeaders(scope=message)
                    for key, value in hdrs.items():
                        if key not in headers:
                            headers[key] = value
            await send(message)

        await self.app(scope, app_receive, send_wrapper)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan context manager reconciling interrupted state on startup and draining cleanly on exit."""
    # ---- STARTUP ----
    logger.info(
        "repomind_starting",
        version=settings.app_version,
        environment=settings.environment,
        model=settings.ollama_model,
    )
    from app.services.agent_service import AgentService, pending_terminal_tasks
    from app.services.comparison_service import ComparisonService, pending_comparison_terminal_tasks

    if is_agent_shutdown_in_progress() and (
        get_tracked_agent_task_count() or pending_terminal_tasks() or pending_comparison_terminal_tasks()
    ):
        raise RuntimeError("Cannot restart this worker while previous agent tasks are still active.")
    # Even a fresh loop must reject reservations until startup recovery succeeds.
    begin_agent_shutdown()
    app.state.shutdown_lock = asyncio.Lock()
    app.state.engine_disposed = False

    if settings.has_weak_development_secret:
        logger.warning(
            "weak_development_secret_key",
            message=(
                "SECRET_KEY is using a development/placeholder value. "
                "Generate a strong random key before non-local or production use."
            ),
        )

    if settings.backend_host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "non_loopback_backend_host",
            host=settings.backend_host,
            message=(
                "Backend is bound to a non-loopback interface; ensure TLS reverse proxy, "
                "strong JWT/Fernet secrets, and RATE_LIMIT_TRUST_PROXY_HEADERS configuration are verified."
            ),
        )

    try:
        db_status = await check_database_connection()
        if db_status["status"] != "connected":
            logger.error("database_not_connected")
            raise RuntimeError("Cannot reconcile interrupted agent runs without a database connection.")

        logger.info("database_connected", pg_version=db_status.get("version", ""))
        from app.database.session import AsyncSessionLocal
        from app.services.repository_service import RepositoryService

        async with AsyncSessionLocal() as session:
            try:
                recovered = await RepositoryService.recover_interrupted_ingestions(session)
                if recovered:
                    logger.info("recovered_interrupted_ingestions", count=recovered)
            except Exception as e:
                logger.warning("recovery_check_failed", error=str(e))
            try:
                recovered_comps = await ComparisonService.recover_interrupted_comparisons(
                    session, commit=False
                )
                recovered_runs = await AgentService.recover_interrupted_runs(session)
                if recovered_comps and not recovered_runs:
                    await session.commit()
                if recovered_runs:
                    logger.info("recovered_interrupted_agent_runs", count=recovered_runs)
                if recovered_comps:
                    logger.info("recovered_interrupted_comparisons", count=recovered_comps)
            except Exception as exc:
                logger.error("agent_run_recovery_check_failed", exc_type=type(exc).__name__)
                raise
            try:
                del_stats = await RepositoryService.recover_pending_deletions(session)
                if del_stats["completed"] or del_stats["failed"]:
                    logger.info("recovered_pending_deletions", **del_stats)
            except Exception as e:
                logger.warning("deletion_recovery_check_failed", error=str(e))

        reset_agent_shutdown()
        logger.info("repomind_ready", host=settings.backend_host, port=settings.backend_port)
        yield
    finally:
        await _shutdown(app)


async def _shutdown(app: FastAPI) -> None:
    """Bound the lifespan drain. Only committed PostgreSQL rows survive process exit."""
    from app.services.agent_service import AGENT_SHUTDOWN_DRAIN_SECONDS, pending_terminal_tasks
    from app.services.comparison_service import pending_comparison_terminal_tasks

    def _all_pending_terminal_writes(*, wake: bool = False):
        return pending_terminal_tasks(wake=wake) | pending_comparison_terminal_tasks(wake=wake)

    begin_agent_shutdown()
    async with app.state.shutdown_lock:
        if app.state.engine_disposed:
            return
        logger.info("repomind_shutting_down")
        try:
            _all_pending_terminal_writes(wake=True)
            remaining = await drain_all_agent_tasks(
                timeout=AGENT_SHUTDOWN_DRAIN_SECONDS,
                pending_writes=_all_pending_terminal_writes,
            )
        except Exception as exc:
            logger.error("agent_task_cleanup_failed", exc_type=type(exc).__name__)
            return
        if remaining:
            logger.error(
                "agent_shutdown_deadline_exceeded",
                remaining_tasks=remaining,
                recovery="Reconcile committed running records at next startup.",
            )
            return
        close_agent_writes()
        try:
            from app.embeddings.embedding_service import reset_embedding_service_cache
            from app.vector_store.chroma_store import reset_vector_store_cache

            reset_vector_store_cache()
            reset_embedding_service_cache()
        except Exception as cleanup_exc:
            logger.warning("ml_resource_cleanup_warning", error=str(cleanup_exc))
        await engine.dispose()
        app.state.engine_disposed = True
        logger.info("database_connections_closed")


def create_app(app_settings: Optional[Settings] = None) -> FastAPI:
    """Build and configure the FastAPI application instance cleanly."""
    cfg = app_settings or settings
    expose_docs = cfg.should_expose_api_docs

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "RepoMind – AI-powered GitHub Repository Intelligence Platform. "
            "Analyze, understand and explore codebases using local LLMs, Tree-sitter, "
            "ChromaDB, and bounded read-only LangGraph workflows."
        ),
        openapi_url="/api/openapi.json" if expose_docs else None,
        docs_url="/api/docs" if expose_docs else None,
        redoc_url="/api/redoc" if expose_docs else None,
        lifespan=lifespan,
    )

    application.state.limiter = limiter

    @application.exception_handler(RateLimitExceeded)
    async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
        headers = dict(getattr(exc, "headers", None) or {"Retry-After": "60"})
        detail = getattr(exc, "detail", None) or "Rate limit exceeded. Please try again later."
        return JSONResponse(
            status_code=429,
            content={
                "detail": str(detail),
                "error_code": "rate_limit_exceeded",
            },
            headers=headers,
        )

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if exc.detail is not None else "Request failed."
        content = detail if isinstance(detail, dict) and "detail" in detail else {
            "detail": detail,
            "error_code": error_code_for_status(exc.status_code),
        }
        return JSONResponse(
            status_code=exc.status_code,
            content=content,
            headers=exc.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Never echo submitted `input` values so passwords, JWTs, or PATs do not leak in 422 JSON.
        return JSONResponse(
            status_code=422,
            content={
                "detail": clean_validation_errors(exc.errors()),
                "error_code": "validation_error",
            },
        )

    @application.exception_handler(500)
    async def internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_server_error", path=request.url.path, exc_type=type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Internal server error.",
                "error_code": "internal_server_error",
            },
        )

    # Pure ASGI header injector (non-buffering; safe with SSE StreamingResponse)
    application.add_middleware(RateLimitHeaderMiddleware)

    # Browser Same-Origin Policy header control ONLY (not authentication/network access control)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
    )

    # Mount all versioned v1 routers
    application.include_router(api_router, prefix="/api/v1")

    @application.get("/", tags=["Root"])
    async def root():
        """API root — confirms the server is running without leaking disabled docs routes."""
        payload = {
            "app": cfg.app_name,
            "version": cfg.app_version,
            "health": "/api/v1/health",
        }
        if cfg.should_expose_api_docs:
            payload["docs"] = "/api/docs"
        return payload

    return application


app = create_app()
