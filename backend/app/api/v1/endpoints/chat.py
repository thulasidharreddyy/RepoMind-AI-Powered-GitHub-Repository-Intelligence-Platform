"""
RepoMind API – Phase 5 RAG Q&A, Semantic Retrieval & Conversation Endpoints
============================================================================
Provides semantic retrieval inspection, non-streaming and SSE-streaming codebase
Q&A powered by local Ollama + ChromaDB, and PostgreSQL conversation history CRUD.
"""

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.sanitizer import sanitize_public_error
from app.api.deps import get_current_user
from app.database.session import get_db
from app.embeddings.embedding_service import EmbeddingError
from app.models.user import User
from app.rag.types import (
    ConversationNotFoundError,
    LlmServiceError,
    RagInputError,
)
from app.schemas.error import error_responses, sse_stream_responses
from app.schemas.rag import (
    ConversationDetailResponse,
    ConversationSummaryResponse,
    RagAskRequest,
    RagAskResponse,
    RagRetrieveRequest,
    RagRetrieveResponse,
)
from app.security.rate_limit import rate_limit_authenticated
from app.services.concurrency import (
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
)
from app.services.rag_service import RagService
from app.vector_store.chroma_store import VectorStoreError

router = APIRouter()


def get_rag_service() -> RagService:
    """FastAPI dependency returning a clean RagService instance."""
    return RagService()


def _raise_http_for_rag_error(exc: Exception) -> None:
    """Map domain/infrastructure exceptions cleanly to HTTP status codes without leaking internals."""
    safe_detail = sanitize_public_error(exc)
    if isinstance(exc, (RepositoryNotFoundError, ConversationNotFoundError)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=safe_detail) from exc
    if isinstance(exc, RepositoryBusyError):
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
            detail="Embedding service or vector database is unavailable.",
        ) from exc
    raise exc


@router.post(
    "/retrieve",
    response_model=RagRetrieveResponse,
    dependencies=[Depends(rate_limit_authenticated("chat_write", mode="write"))],
    responses=error_responses(400, 401, 403, 404, 409, 429, 503, include_validation=True),
    summary="Retrieve relevant code chunks for a query",
    description=(
        "Embeds a natural-language query locally, performs top-k similarity search in ChromaDB "
        "scoped to the repository, and reconciles citations against PostgreSQL CodeUnits."
    ),
)
async def retrieve_code_chunks(
    payload: RagRetrieveRequest,
    db: AsyncSession = Depends(get_db),
    rag_service: RagService = Depends(get_rag_service),
    current_user: User = Depends(get_current_user),
):
    try:
        return await rag_service.retrieve_only(
            repo_id=payload.repository_id,
            query=payload.query,
            db=db,
            user_id=current_user.id,
            top_k=payload.top_k,
            language=payload.language,
            unit_type=payload.unit_type,
            min_similarity=payload.min_similarity,
        )
    except Exception as exc:
        _raise_http_for_rag_error(exc)


@router.post(
    "/ask",
    response_model=RagAskResponse,
    dependencies=[Depends(rate_limit_authenticated("chat_write", mode="write"))],
    responses=error_responses(400, 401, 403, 404, 409, 429, 503, 504, include_validation=True),
    summary="Ask a natural-language question about a repository",
    description=(
        "Retrieves top-k relevant code chunks, constructs a grounded prompt with recent "
        "conversation history, runs local Ollama inference, and persists messages & citations."
    ),
)
async def ask_codebase_question(
    payload: RagAskRequest,
    db: AsyncSession = Depends(get_db),
    rag_service: RagService = Depends(get_rag_service),
    current_user: User = Depends(get_current_user),
):
    try:
        return await rag_service.ask_question(
            repo_id=payload.repository_id,
            query=payload.query,
            db=db,
            user_id=current_user.id,
            conversation_id=payload.conversation_id,
            top_k=payload.top_k,
            language=payload.language,
            unit_type=payload.unit_type,
            min_similarity=payload.min_similarity,
        )
    except Exception as exc:
        _raise_http_for_rag_error(exc)


@router.post(
    "/stream",
    dependencies=[Depends(rate_limit_authenticated("chat_write", mode="write"))],
    responses=sse_stream_responses(
        400,
        401,
        403,
        404,
        409,
        429,
        503,
        504,
        description="Server-Sent Events (`metadata`, `token`, `done`, `error`) carrying streamed RAG Q&A tokens.",
    ),
    summary="Ask a repository question with SSE token streaming",
    description=(
        "Validates inputs and retrieves relevant code context up front, then streams Server-Sent "
        "Events (`metadata`, incremental `token`, terminal `done` or `error`) from Ollama."
    ),
)
async def stream_codebase_question(
    payload: RagAskRequest,
    db: AsyncSession = Depends(get_db),
    rag_service: RagService = Depends(get_rag_service),
    current_user: User = Depends(get_current_user),
):
    try:
        prepared = await rag_service.prepare_stream(
            repo_id=payload.repository_id,
            query=payload.query,
            db=db,
            user_id=current_user.id,
            conversation_id=payload.conversation_id,
            top_k=payload.top_k,
            language=payload.language,
            unit_type=payload.unit_type,
            min_similarity=payload.min_similarity,
        )
    except Exception as exc:
        _raise_http_for_rag_error(exc)

    return StreamingResponse(
        rag_service.iter_sse_events(prepared),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/conversations",
    response_model=List[ConversationSummaryResponse],
    dependencies=[Depends(rate_limit_authenticated("chat_read", mode="read"))],
    responses=error_responses(401, 403, 429, include_validation=True),
    summary="List RAG Q&A conversations",
)
async def list_conversations(
    repository_id: Optional[UUID] = Query(None, description="Optional repository filter"),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await RagService.list_conversations(
        db=db,
        repository_id=repository_id,
        user_id=current_user.id,
        limit=limit,
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailResponse,
    dependencies=[Depends(rate_limit_authenticated("chat_read", mode="read"))],
    responses=error_responses(401, 403, 404, 429, include_validation=True),
    summary="Get full conversation history with verified source citations",
)
async def get_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await RagService.get_conversation_detail(
            conversation_id, db, user_id=current_user.id
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit_authenticated("chat_write", mode="write"))],
    responses=error_responses(401, 403, 404, 429, include_validation=True),
    summary="Delete a RAG conversation",
)
async def delete_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        await RagService.delete_conversation(
            conversation_id, db, user_id=current_user.id
        )
        return None
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
