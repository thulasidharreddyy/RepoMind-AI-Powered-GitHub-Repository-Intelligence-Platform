"""
RepoMind Backend – FastAPI Application Entry Point
===================================================
This is where the FastAPI application is created and configured.

What happens here:
  1. Settings are loaded from .env
  2. Logging is initialized
  3. The FastAPI app is created with metadata for OpenAPI docs
  4. CORS middleware is configured (controls which frontends can call the API)
  5. All API routers are mounted
  6. Startup and shutdown events manage database connections

Why is startup/shutdown important?
  Creating database connections is expensive. We create the connection pool
  once when the server starts (not on every request) and close it cleanly
  when the server stops. This is called "lifespan management".
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging import setup_logging, get_logger
from app.database.session import check_database_connection, engine
from app.api.v1.router import api_router

# Initialize logging before anything else
setup_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context manager — runs startup code before 'yield'
    and shutdown code after 'yield'.

    This replaces the deprecated @app.on_event("startup") pattern.
    """
    # ---- STARTUP ----
    logger.info("repomind_starting", version=settings.app_version, environment=settings.environment, model=settings.ollama_model)
    try:
        from app.services.concurrency import reset_agent_shutdown
        reset_agent_shutdown()
    except Exception:
        pass

    if settings.has_weak_development_secret:
        logger.warning(
            "weak_development_secret_key",
            message=(
                "SECRET_KEY is using a development/placeholder value. "
                "Keep RepoMind bound to localhost for trusted local use until Phase 9 authentication and production keys are configured."
            ),
        )

    if settings.backend_host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "non_loopback_backend_host",
            host=settings.backend_host,
            message=(
                "Backend is configured to listen on a non-loopback interface while Phase 9 "
                "authentication is not yet implemented. Set BACKEND_HOST=127.0.0.1 for local-only access."
            ),
        )

    # Verify database connection on startup
    db_status = await check_database_connection()
    if db_status["status"] == "connected":
        logger.info("database_connected", pg_version=db_status.get("version", ""))
        # Recover interrupted tasks from previous runs/crashes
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
                from app.services.agent_service import AgentService
                recovered_runs = await AgentService.recover_interrupted_runs(session)
                if recovered_runs:
                    logger.info("recovered_interrupted_agent_runs", count=recovered_runs)
            except Exception as e:
                logger.warning("agent_run_recovery_check_failed", error=str(e))
            try:
                del_stats = await RepositoryService.recover_pending_deletions(session)
                if del_stats["completed"] or del_stats["failed"]:
                    logger.info("recovered_pending_deletions", **del_stats)
            except Exception as e:
                logger.warning("deletion_recovery_check_failed", error=str(e))
    else:
        logger.warning("database_not_connected", error=db_status.get("error", ""))
        # Note: We warn but don't crash — allows the app to start
        # even if the DB isn't ready yet (useful during Docker startup)

    logger.info("repomind_ready", host=settings.backend_host, port=settings.backend_port)

    yield  # <-- Application runs here

    # ---- SHUTDOWN ----
    logger.info("repomind_shutting_down")
    remaining_agent_tasks = 0
    remaining_recoveries = 0
    try:
        from app.services.agent_service import (
            AGENT_SHUTDOWN_DRAIN_SECONDS,
            drain_terminal_recovery_tasks,
        )
        from app.services.concurrency import begin_agent_shutdown, drain_all_agent_tasks

        begin_agent_shutdown()
        remaining_agent_tasks = await drain_all_agent_tasks(timeout=AGENT_SHUTDOWN_DRAIN_SECONDS)
        remaining_recoveries = await drain_terminal_recovery_tasks(
            timeout=AGENT_SHUTDOWN_DRAIN_SECONDS
        )
    except Exception as task_cleanup_exc:
        logger.warning("agent_task_cleanup_warning", error=str(task_cleanup_exc))

    try:
        from app.embeddings.embedding_service import reset_embedding_service_cache
        from app.vector_store.chroma_store import reset_vector_store_cache
        reset_vector_store_cache()
        reset_embedding_service_cache()
    except Exception as cleanup_exc:
        logger.warning("ml_resource_cleanup_warning", error=str(cleanup_exc))

    unresolved_total = remaining_agent_tasks + remaining_recoveries
    if unresolved_total > 0:
        logger.error(
            "shutdown_deferred_engine_disposal_unresolved_tasks",
            remaining_agent_tasks=remaining_agent_tasks,
            remaining_recovery_tasks=remaining_recoveries,
            policy=(
                "Operational policy: SQLAlchemy engine disposal is deferred when unresolved tasks "
                "exceed the shutdown deadline so live tasks do not hit a disposed pool; residual "
                "running records are reconciled on next startup by recover_interrupted_runs()."
            ),
        )
        app.state.engine_disposed = False
    else:
        await engine.dispose()
        app.state.engine_disposed = True
        logger.info("database_connections_closed")


# ---- Application Instance ----
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "RepoMind – AI-powered GitHub Repository Intelligence Platform. "
        "Analyze, understand and explore codebases using local LLMs and RAG."
    ),
    openapi_url="/api/openapi.json",
    docs_url="/api/docs",        # Swagger UI
    redoc_url="/api/redoc",      # ReDoc UI
    lifespan=lifespan,
)

# ---- CORS Middleware ----
# Controls which browser origins are allowed to read responses (Same-Origin Policy relaxation).
# SECURITY NOTE: CORS is NOT authentication and NOT network access control — non-browser
# clients (curl, scripts, LAN peers) bypass CORS headers completely. Keep BACKEND_HOST=127.0.0.1
# until Phase 9 JWT authentication is implemented.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,     # Required for JWT cookie auth
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---- API Routes ----
# All routes live under /api/v1/ for clean versioning
app.include_router(api_router, prefix="/api/v1")


# ---- Root Endpoints (outside versioning) ----
@app.get("/", tags=["Root"])
async def root():
    """API root — confirms the server is running."""
    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "docs": "/api/docs",
        "health": "/api/v1/health",
    }
