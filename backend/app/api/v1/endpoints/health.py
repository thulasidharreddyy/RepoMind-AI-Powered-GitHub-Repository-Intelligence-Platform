"""
RepoMind API – Health Check Endpoints
=======================================
The /health endpoint is the simplest but most important endpoint in any service.

Why do we need it?
  - Docker uses it to know if the container is healthy
  - Load balancers use it to route traffic away from broken instances
  - Developers use it to quickly verify: "is the server running?"

What we check:
  - Application status (always "ok" if the server is running)
  - Database connectivity (is PostgreSQL reachable?)
  - Ollama connectivity (is the LLM server running?)
  - Configuration (what model/embedding are configured?)
"""

import httpx
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone

from app.core.config import settings
from app.core.logging import get_logger
from app.database.session import check_database_connection

router = APIRouter()
logger = get_logger(__name__)


class ServiceStatus(BaseModel):
    """Status of a single dependency."""
    status: str                    # "connected" | "disconnected" | "unknown"
    detail: Optional[str] = None   # Version string or error message


class HealthResponse(BaseModel):
    """Full health check response."""
    status: str                    # "ok" | "degraded" | "error"
    version: str
    environment: str
    timestamp: str
    database: ServiceStatus
    ollama: ServiceStatus
    configuration: dict


async def check_ollama_connection() -> ServiceStatus:
    """
    Test if Ollama is running and the configured model is available.
    Uses a lightweight HTTP GET to Ollama's /api/tags endpoint.
    Times out quickly so the health check doesn't hang.
    """
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{settings.ollama_base_url}/api/tags")
            if response.status_code == 200:
                data = response.json()
                models = [m["name"] for m in data.get("models", [])]
                configured_model = settings.ollama_model
                model_available = any(
                    configured_model in m for m in models
                )
                return ServiceStatus(
                    status="connected",
                    detail=(
                        f"Model '{configured_model}' available"
                        if model_available
                        else f"Model '{configured_model}' NOT pulled yet. Run: ollama pull {configured_model}"
                    ),
                )
            return ServiceStatus(
                status="disconnected",
                detail=f"Ollama returned HTTP {response.status_code}",
            )
    except httpx.ConnectError:
        return ServiceStatus(
            status="disconnected",
            detail="Ollama not running. Start with: ollama serve",
        )
    except Exception as e:
        return ServiceStatus(status="unknown", detail=str(e))


@router.get(
    "",
    response_model=HealthResponse,
    summary="Application health check",
    description=(
        "Returns the health status of RepoMind and all its dependencies. "
        "Returns HTTP 200 regardless of dependency status so Docker considers "
        "the application itself healthy. Check the 'status' field for 'ok' or 'degraded'."
    ),
)
async def health_check() -> HealthResponse:
    """
    Comprehensive health check.
    Checks: application, database, Ollama.
    """
    logger.debug("health_check_requested")

    # Run checks
    db_raw = await check_database_connection()
    ollama_status = await check_ollama_connection()

    db_status = ServiceStatus(
        status=db_raw["status"],
        detail=db_raw.get("version") or db_raw.get("error"),
    )

    # Overall status: "ok" if all connected, "degraded" if any disconnected
    all_ok = db_status.status == "connected"
    # Ollama being offline is "degraded" not "error" — app still serves API
    overall = "ok" if all_ok else "degraded"

    return HealthResponse(
        status=overall,
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(timezone.utc).isoformat(),
        database=db_status,
        ollama=ollama_status,
        configuration={
            "llm_model": settings.ollama_model,
            "embedding_model": settings.embedding_model,
            "max_file_size_kb": settings.max_file_size_kb,
            "max_repo_files": settings.max_repo_files,
            "rag_top_k": settings.rag_top_k,
        },
    )


@router.get(
    "/ping",
    summary="Minimal liveness check",
    description="Returns immediately with pong. No DB check. Use for liveness probes.",
)
async def ping():
    """
    Ultra-lightweight liveness probe.
    Returns instantly — no I/O operations.
    """
    return {"ping": "pong", "version": settings.app_version}
