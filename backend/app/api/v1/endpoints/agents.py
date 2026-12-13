"""
RepoMind API – Phase 6 LangGraph Multi-Agent Orchestration Endpoints
====================================================================
Exposes synchronous run execution, real-time SSE node/token streaming with
disconnect cancellation propagation, and PostgreSQL-persisted run history CRUD
under `/api/v1/agents`.
"""

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.agents.sanitizer import sanitize_public_error
from app.core.logging import get_logger
from app.database.session import get_db
from app.embeddings.embedding_service import EmbeddingError
from app.rag.types import LlmServiceError, RagInputError
from app.schemas.agent import (
    AgentRunDetailResponse,
    AgentRunRequest,
    AgentRunResponse,
    AgentRunSummaryResponse,
)
from app.services.agent_service import (
    AgentRunNotFoundError,
    AgentService,
    TerminalTransitionConflictError,
)
from app.services.concurrency import (
    AgentRunBusyError,
    ApplicationShuttingDownError,
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
)
from app.vector_store.chroma_store import VectorStoreError

logger = get_logger(__name__)
router = APIRouter()


def get_agent_service() -> AgentService:
    """FastAPI dependency returning a configured AgentService instance."""
    return AgentService()


def _raise_http_for_agent_error(exc: Exception) -> None:
    safe_detail = sanitize_public_error(exc)
    if isinstance(exc, (RepositoryNotFoundError, AgentRunNotFoundError)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=safe_detail) from exc
    if isinstance(exc, ApplicationShuttingDownError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=safe_detail) from exc
    if isinstance(exc, (RepositoryBusyError, AgentRunBusyError, TerminalTransitionConflictError)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=safe_detail) from exc
    if isinstance(exc, (RepositoryInvalidStateError, RagInputError)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=safe_detail) from exc
    if isinstance(exc, LlmServiceError):
        code = (
            status.HTTP_504_GATEWAY_TIMEOUT
            if exc.is_timeout
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(status_code=code, detail=safe_detail) from exc
    if isinstance(exc, (EmbeddingError, VectorStoreError)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=safe_detail,
        ) from exc
    logger.error("unhandled_agent_endpoint_error", exc_type=type(exc).__name__, error=str(exc))
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Internal agent execution error.",
    ) from exc


@router.post(
    "/run",
    response_model=AgentRunResponse,
    summary="Execute Phase 6 LangGraph router and specialist agent(s)",
    description=(
        "Routes general codebase questions directly to Phase 5 RAG (`used_rag_bypass=true`) or "
        "dispatches bounded read-only LangGraph specialist agents (repo analysis, architecture, "
        "documentation, bug analysis, security) and persists full execution history."
    ),
)
async def run_agent_workflow(
    payload: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    agent_service: AgentService = Depends(get_agent_service),
):
    try:
        return await agent_service.run_agent(
            repo_id=payload.repository_id,
            query=payload.query,
            db=db,
            requested_agent=payload.requested_agent,
            conversation_id=payload.conversation_id,
            max_steps=payload.max_steps,
            max_tool_calls=payload.max_tool_calls,
            enable_multi_agent=payload.enable_multi_agent,
        )
    except Exception as exc:
        _raise_http_for_agent_error(exc)


@router.post(
    "/stream",
    summary="Execute Phase 6 LangGraph agent workflow with SSE step and token streaming",
    description=(
        "Pre-validates repository state and inputs, then streams Server-Sent Events "
        "(`metadata`, real-time `step` transitions, `token`, terminal `done` or `error`) "
        "with clean client-disconnect cancellation propagation."
    ),
)
async def stream_agent_workflow(
    payload: AgentRunRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent_service: AgentService = Depends(get_agent_service),
):
    try:
        prepared = await agent_service.prepare_stream(
            repo_id=payload.repository_id,
            query=payload.query,
            db=db,
            requested_agent=payload.requested_agent,
            conversation_id=payload.conversation_id,
            max_steps=payload.max_steps,
            max_tool_calls=payload.max_tool_calls,
            enable_multi_agent=payload.enable_multi_agent,
        )
    except Exception as exc:
        _raise_http_for_agent_error(exc)

    return StreamingResponse(
        agent_service.iter_sse_events(prepared, is_disconnected=request.is_disconnected),
        media_type="text/event-stream",
        background=BackgroundTask(prepared.release_unconsumed),
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/runs",
    response_model=List[AgentRunSummaryResponse],
    summary="List persisted Phase 6 agent execution history",
)
async def list_agent_runs(
    repository_id: Optional[UUID] = Query(None, description="Optional repository filter"),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    return await AgentService.list_runs(db=db, repository_id=repository_id, limit=limit)


@router.get(
    "/runs/{run_id}",
    response_model=AgentRunDetailResponse,
    summary="Get full agent run detail with step trace, structured findings, and validated citations",
)
async def get_agent_run(
    run_id: UUID,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await AgentService.get_run_detail(run_id, db)
    except Exception as exc:
        _raise_http_for_agent_error(exc)


@router.delete(
    "/runs/{run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a completed/terminal agent execution run (rejects active running runs with 409)",
)
async def delete_agent_run(
    run_id: UUID,
    db: AsyncSession = Depends(get_db),
):
    try:
        await AgentService.delete_run(run_id, db)
        return None
    except Exception as exc:
        _raise_http_for_agent_error(exc)
