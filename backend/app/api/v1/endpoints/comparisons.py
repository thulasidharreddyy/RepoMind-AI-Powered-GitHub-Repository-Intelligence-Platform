"""
RepoMind API – Phase 7 Multi-Repository Comparison Endpoints
=============================================================
Exposes synchronous comparison, SSE streaming comparison with dependency-teardown
handoff and disconnect cancellation, and PostgreSQL-persisted comparison CRUD under
`/api/v1/comparisons`.
"""

import asyncio
from contextlib import ExitStack
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from app.api.deps import get_current_user
from app.core.logging import get_logger
from app.database.session import get_db
from app.embeddings.embedding_service import EmbeddingError
from app.models.user import User
from app.rag.types import LlmServiceError, RagInputError
from app.schemas.comparison import (
    ComparisonDetailResponse,
    ComparisonRequest,
    ComparisonSummaryResponse,
)
from app.schemas.error import error_responses, sse_stream_responses
from app.security.rate_limit import rate_limit_authenticated
from app.services.comparison_service import (
    ComparisonBusyError,
    ComparisonNotFoundError,
    ComparisonService,
    ComparisonTerminalConflictError,
    _sanitize_comparison_error,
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


def get_comparison_service() -> ComparisonService:
    """FastAPI dependency returning a configured ComparisonService instance."""
    return ComparisonService()


def _raise_http_for_comparison_error(exc: Exception) -> None:
    safe_detail = _sanitize_comparison_error(exc)
    if isinstance(exc, (RepositoryNotFoundError, ComparisonNotFoundError)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=safe_detail) from exc
    if isinstance(exc, ApplicationShuttingDownError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=safe_detail
        ) from exc
    if isinstance(
        exc,
        (
            RepositoryBusyError,
            AgentRunBusyError,
            ComparisonBusyError,
            ComparisonTerminalConflictError,
        ),
    ):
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
    logger.error("unhandled_comparison_endpoint_error", exc_type=type(exc).__name__, error=str(exc))
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Internal comparison execution error.",
    ) from exc


@router.post(
    "/run",
    response_model=ComparisonDetailResponse,
    dependencies=[Depends(rate_limit_authenticated("comparison_write", mode="write"))],
    responses=error_responses(400, 401, 403, 404, 409, 429, 500, 503, 504, include_validation=True),
    summary="Execute Phase 7 multi-repository comparison synchronously",
)
async def run_comparison(
    payload: ComparisonRequest,
    db: AsyncSession = Depends(get_db),
    comparison_service: ComparisonService = Depends(get_comparison_service),
    current_user: User = Depends(get_current_user),
):
    try:
        return await comparison_service.run_comparison(
            repo_a_id=payload.repository_a_id,
            repo_b_id=payload.repository_b_id,
            db=db,
            user_id=current_user.id,
            query=payload.query,
            focus_areas=payload.focus_areas,
            top_k_per_repo=payload.top_k_per_repo,
        )
    except Exception as exc:
        _raise_http_for_comparison_error(exc)


class _ComparisonStreamingResponse(StreamingResponse):
    """Own managed comparison SSE iterator across send failures and client disconnects."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except BaseException:
            try:
                await self.body_iterator.aclose()
            except (Exception, asyncio.CancelledError) as exc:
                logger.error("comparison_stream_close_failed", exc_type=type(exc).__name__)
            raise
        else:
            await self.body_iterator.aclose()


async def _guard_comparison_stream_handoff(request: Request):
    with ExitStack() as on_abort:
        request.state.comparison_stream_handoff = on_abort
        yield
        on_abort.pop_all()


@router.post(
    "/stream",
    dependencies=[
        Depends(_guard_comparison_stream_handoff),
        Depends(rate_limit_authenticated("comparison_write", mode="write")),
    ],
    responses=sse_stream_responses(
        400,
        401,
        403,
        404,
        409,
        429,
        500,
        503,
        504,
        description="Server-Sent Events (`metadata`, `stage`, `token`, `done`, `error`) carrying repository comparison progress.",
    ),
    summary="Execute Phase 7 multi-repository comparison with real-time SSE streaming",
)
async def stream_comparison(
    payload: ComparisonRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    comparison_service: ComparisonService = Depends(get_comparison_service),
    current_user: User = Depends(get_current_user),
):
    try:
        prepared = await comparison_service.prepare_stream(
            repo_a_id=payload.repository_a_id,
            repo_b_id=payload.repository_b_id,
            db=db,
            user_id=current_user.id,
            query=payload.query,
            focus_areas=payload.focus_areas,
            top_k_per_repo=payload.top_k_per_repo,
        )
    except Exception as exc:
        _raise_http_for_comparison_error(exc)

    try:
        response = _ComparisonStreamingResponse(
            comparison_service.iter_sse_events(
                prepared, is_disconnected=request.is_disconnected
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        handoff = getattr(request.state, "comparison_stream_handoff", None)
        if handoff is not None:
            handoff.callback(prepared.close)
        return response
    except BaseException:
        prepared.close()
        raise


@router.get(
    "",
    response_model=List[ComparisonSummaryResponse],
    dependencies=[Depends(rate_limit_authenticated("comparison_read", mode="read"))],
    responses=error_responses(401, 403, 429, include_validation=True),
    summary="List persisted Phase 7 multi-repository comparisons",
)
async def list_comparisons(
    repository_id: Optional[UUID] = Query(
        None, description="Optional repository UUID filter matching either Repository A or B"
    ),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await ComparisonService.list_comparisons(
        db=db, repository_id=repository_id, user_id=current_user.id, limit=limit
    )


@router.get(
    "/{comparison_id}",
    response_model=ComparisonDetailResponse,
    dependencies=[Depends(rate_limit_authenticated("comparison_read", mode="read"))],
    responses=error_responses(401, 403, 404, 429, include_validation=True),
    summary="Get full persisted multi-repository comparison detail with metrics and side citations",
)
async def get_comparison(
    comparison_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await ComparisonService.get_comparison_detail(
            comparison_id, db, user_id=current_user.id
        )
    except Exception as exc:
        _raise_http_for_comparison_error(exc)


@router.delete(
    "/{comparison_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit_authenticated("comparison_write", mode="write"))],
    responses=error_responses(401, 403, 404, 409, 429, include_validation=True),
    summary="Delete a terminal multi-repository comparison (rejects active running comparisons with 409)",
)
async def delete_comparison(
    comparison_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        await ComparisonService.delete_comparison(
            comparison_id, db, user_id=current_user.id
        )
        return None
    except Exception as exc:
        _raise_http_for_comparison_error(exc)
