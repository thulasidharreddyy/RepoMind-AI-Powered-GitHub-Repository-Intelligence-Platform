"""
RepoMind API – Health Check Endpoints
=======================================
Provides:
  - `GET /api/v1/health/ping`   – Fast, unauthenticated liveness probe (zero I/O)
  - `GET /api/v1/health`        – Public readiness summary with operational details redacted
                                  outside trusted opt-in (`EXPOSE_DETAILED_HEALTH=true`)
  - `GET /api/v1/health/details` – Authenticated diagnostic health summary (`get_current_user`)
"""

from datetime import datetime, timezone
import re
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.logging import get_logger
from app.database.session import check_database_connection
from app.models.user import User
from app.schemas.error import error_responses
from app.security.rate_limit import rate_limit_authenticated, rate_limit_public_ip

router = APIRouter()
logger = get_logger(__name__)

_PG_MAJOR_VERSION_RE = re.compile(r"PostgreSQL\s+(\d+(?:\.\d+)?)", re.IGNORECASE)


class ServiceStatus(BaseModel):
    """Status of a single dependency."""

    status: str  # "connected" | "disconnected" | "unknown"
    detail: Optional[str] = None


class HealthResponse(BaseModel):
    """Health check response matching public readiness and authenticated diagnostics contracts."""

    status: str  # "ok" | "degraded"
    version: str
    environment: str
    timestamp: str
    database: ServiceStatus
    ollama: ServiceStatus
    configuration: Dict[str, Any]


def _sanitize_db_detail(db_raw: Dict[str, Any], *, include_detail: bool) -> Optional[str]:
    if not include_detail:
        return None
    if db_raw.get("status") == "connected":
        version_text = str(db_raw.get("version") or "")
        match = _PG_MAJOR_VERSION_RE.search(version_text)
        return f"PostgreSQL {match.group(1)} reachable" if match else "PostgreSQL reachable"
    return "Database unavailable"


async def check_ollama_connection(*, include_detail: bool = False) -> ServiceStatus:
    """
    Test if Ollama is running and the configured model is available.
    Uses a lightweight HTTP GET to `/api/tags`. Logs raw errors server-side
    and returns only sanitized detail strings when `include_detail=True`.
    """
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{settings.ollama_base_url}/api/tags")
            if response.status_code == 200:
                data = response.json()
                models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
                configured_model = settings.ollama_model
                model_available = any(configured_model in m for m in models)
                return ServiceStatus(
                    status="connected",
                    detail=(
                        (
                            f"Configured model '{configured_model}' available"
                            if model_available
                            else f"Configured model '{configured_model}' not pulled yet"
                        )
                        if include_detail
                        else None
                    ),
                )
            logger.warning("ollama_health_non_200", status_code=response.status_code)
            return ServiceStatus(
                status="disconnected",
                detail=f"Ollama returned HTTP {response.status_code}" if include_detail else None,
            )
    except httpx.ConnectError:
        logger.debug("ollama_health_connect_error")
        return ServiceStatus(
            status="disconnected",
            detail="Ollama service unreachable" if include_detail else None,
        )
    except Exception as exc:
        logger.warning("ollama_health_check_error", exc_type=type(exc).__name__)
        return ServiceStatus(
            status="unknown",
            detail="Ollama health probe failed" if include_detail else None,
        )


def _safe_configuration_summary() -> Dict[str, Any]:
    return {
        "llm_model": settings.ollama_model,
        "embedding_model": settings.embedding_model,
        "max_file_size_kb": settings.max_file_size_kb,
        "max_repo_files": settings.max_repo_files,
        "rag_top_k": settings.rag_top_k,
    }


async def _build_health_payload(*, include_details: bool) -> HealthResponse:
    db_raw = await check_database_connection()
    ollama_status = await check_ollama_connection(include_detail=include_details)
    db_status = ServiceStatus(
        status=db_raw["status"],
        detail=_sanitize_db_detail(db_raw, include_detail=include_details),
    )
    overall = "ok" if db_status.status == "connected" else "degraded"

    return HealthResponse(
        status=overall,
        version=settings.app_version,
        environment=settings.environment if include_details else "restricted",
        timestamp=datetime.now(timezone.utc).isoformat(),
        database=db_status,
        ollama=ollama_status,
        configuration=_safe_configuration_summary() if include_details else {},
    )


@router.get(
    "",
    response_model=HealthResponse,
    dependencies=[Depends(rate_limit_public_ip("public_health", "rate_limit_public_health"))],
    responses=error_responses(429, 500),
    summary="Application health readiness check",
    description=(
        "Returns public readiness status of RepoMind and dependency connectivity without "
        "exposing internal driver errors, host banners, or detailed configuration unless "
        "explicitly enabled via `EXPOSE_DETAILED_HEALTH=true`."
    ),
)
async def health_check() -> HealthResponse:
    """Public readiness check compatible with health probes and public landing page status."""
    logger.debug("health_check_requested")
    return await _build_health_payload(include_details=bool(settings.expose_detailed_health))


@router.get(
    "/details",
    response_model=HealthResponse,
    dependencies=[Depends(rate_limit_authenticated("health_details", mode="read"))],
    responses=error_responses(401, 403, 429, 500),
    summary="Authenticated diagnostic health details",
    description=(
        "Returns sanitized environment, dependency diagnostics, and runtime model/limit "
        "configuration exclusively for authenticated users."
    ),
)
async def health_check_details(
    current_user: User = Depends(get_current_user),
) -> HealthResponse:
    """Authenticated operational diagnostics view (excludes raw driver tracebacks)."""
    logger.debug("health_details_requested", user_id=str(current_user.id))
    return await _build_health_payload(include_details=True)


@router.get(
    "/ping",
    summary="Minimal liveness check",
    description="Returns immediately with pong. No DB check. Use for container liveness probes.",
)
async def ping():
    """Ultra-lightweight liveness probe with zero external I/O."""
    return {"ping": "pong", "version": settings.app_version}
