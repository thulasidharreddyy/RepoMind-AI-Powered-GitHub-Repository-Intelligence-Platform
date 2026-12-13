"""
RepoMind API – Repositories & Code Intelligence Endpoints
=========================================================
REST endpoints for connecting, inspecting, syncing, analyzing, and disconnecting GitHub repositories.
"""

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.embeddings.embedding_service import EmbeddingError
from app.schemas.code_unit import (
    CodeUnitListResponse,
    RepositoryAnalysisSummaryResponse,
)
from app.schemas.embedding import (
    RepositoryEmbeddingDeleteResponse,
    RepositoryEmbeddingStatusResponse,
    RepositoryEmbeddingSyncResponse,
)
from app.schemas.repository import (
    RepositoryConnectRequest,
    RepositoryFileContentResponse,
    RepositoryResponse,
    RepositoryStatusResponse,
    RepositoryTreeResponse,
)
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import (
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
)
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.repository_service import (
    RepositoryService,
    to_repository_response,
)
from app.vector_store.chroma_store import VectorStoreError

router = APIRouter()


@router.post(
    "/connect",
    response_model=RepositoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Connect a GitHub repository",
    description=(
        "Validates the GitHub URL with SSRF checks, queries GitHub metadata, "
        "and triggers background asynchronous ingestion and Phase 3 Code Intelligence parsing."
    ),
)
async def connect_repository(
    payload: RepositoryConnectRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.connect_repository(
        url=payload.url,
        token=payload.token,
        background_tasks=background_tasks,
        db=db,
    )
    return to_repository_response(repo)


@router.get(
    "",
    response_model=List[RepositoryResponse],
    summary="List all connected repositories",
)
async def list_repositories(db: AsyncSession = Depends(get_db)):
    repos = await RepositoryService.list_repositories(db)
    return [to_repository_response(r) for r in repos]


@router.get(
    "/{repo_id}",
    response_model=RepositoryResponse,
    summary="Get repository details",
)
async def get_repository(repo_id: UUID, db: AsyncSession = Depends(get_db)):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    return to_repository_response(repo)


@router.get(
    "/{repo_id}/status",
    response_model=RepositoryStatusResponse,
    summary="Poll repository ingestion progress",
    description="Provides real-time ingestion state and file progress counts.",
)
async def get_repository_status(repo_id: UUID, db: AsyncSession = Depends(get_db)):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    pct = 0.0
    if repo.total_files > 0:
        pct = round((repo.processed_files / repo.total_files) * 100.0, 1)

    return RepositoryStatusResponse(
        id=repo.id,
        full_name=repo.full_name,
        status=repo.status,
        status_message=repo.status_message,
        total_files=repo.total_files,
        processed_files=repo.processed_files,
        progress_percent=pct,
    )


@router.get(
    "/{repo_id}/tree",
    response_model=RepositoryTreeResponse,
    summary="Get repository file tree",
    description="Returns the ingested file hierarchy for the repository.",
)
async def get_repository_tree(repo_id: UUID, db: AsyncSession = Depends(get_db)):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    files = await RepositoryService.get_repository_tree(repo_id, db)
    return RepositoryTreeResponse(
        repository_id=repo.id,
        full_name=repo.full_name,
        default_branch=repo.default_branch,
        total_files=len(files),
        files=files,
    )


@router.get(
    "/{repo_id}/files/{file_path:path}",
    response_model=RepositoryFileContentResponse,
    summary="Get repository file content",
    description="Returns file details and source content for code exploration.",
)
async def get_file_content(
    repo_id: UUID,
    file_path: str,
    db: AsyncSession = Depends(get_db),
):
    repo_file = await RepositoryService.get_file_content(repo_id, file_path, db)
    return repo_file


@router.get(
    "/{repo_id}/analysis",
    response_model=RepositoryAnalysisSummaryResponse,
    summary="Get repository code intelligence summary",
    description="Returns parsed file counts, language distribution, and extracted code unit statistics.",
)
async def get_repository_analysis(repo_id: UUID, db: AsyncSession = Depends(get_db)):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    return await CodeIntelligenceService.get_analysis_summary(repo_id, repo, db)


@router.get(
    "/{repo_id}/code-units",
    response_model=CodeUnitListResponse,
    summary="List extracted code units",
    description="Returns AST code units (functions, classes, methods, imports, docstrings) stored for the repository.",
)
async def list_repository_code_units(
    repo_id: UUID,
    language: Optional[str] = Query(None, description="Filter by language (python, javascript, typescript, java, go, c, cpp)"),
    unit_type: Optional[str] = Query(None, description="Filter by unit type (function, class, method, import, docstring)"),
    file_path: Optional[str] = Query(None, description="Filter by exact repository-relative file path"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    result = await CodeIntelligenceService.get_repository_code_units(
        repo_id=repo_id,
        db=db,
        language=language,
        unit_type=unit_type,
        file_path=file_path,
        limit=limit,
        offset=offset,
    )
    return CodeUnitListResponse(
        repository_id=repo.id,
        full_name=repo.full_name,
        total=result["total"],
        items=result["items"],
    )


@router.post(
    "/{repo_id}/analyze",
    response_model=RepositoryAnalysisSummaryResponse,
    summary="Re-run incremental code intelligence analysis",
    description="Re-runs incremental Tree-sitter parsing (skipping unchanged file hashes unless force=true). Returns 409 if ingestion, analysis, embedding, or deletion is active.",
)
async def analyze_repository(
    repo_id: UUID,
    force: bool = Query(False, description="Force re-parsing even if SHA-256 file hash matches"),
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    try:
        return await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db, force=force)
    except RepositoryNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except RepositoryBusyError as busy_err:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))


@router.get(
    "/{repo_id}/embeddings",
    response_model=RepositoryEmbeddingStatusResponse,
    summary="Get repository embedding & vector store status",
    description="Returns PostgreSQL embedding progress counts and persisted ChromaDB vector count without loading ML weights.",
)
async def get_repository_embeddings_status(
    repo_id: UUID,
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    try:
        return await VectorIndexingService.get_embedding_status(repo=repo, db=db)
    except VectorStoreError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector database is temporarily unavailable.",
        )


@router.post(
    "/{repo_id}/embeddings",
    response_model=RepositoryEmbeddingSyncResponse,
    summary="Synchronize code-unit embeddings into ChromaDB",
    description=(
        "Explicitly generates/updates vector embeddings for eligible parsed CodeUnits using incremental "
        "SHA-256 hash tracking, batched CPU inference, and persistent ChromaDB storage. Returns 409 if busy "
        "or 400 if repository ingestion/parsing is incomplete."
    ),
)
async def sync_repository_embeddings(
    repo_id: UUID,
    force: bool = Query(False, description="Force re-embedding even when file_hash and model match"),
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    try:
        return await VectorIndexingService.sync_repository_embeddings(
            repo=repo,
            db=db,
            force=force,
        )
    except RepositoryNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except RepositoryBusyError as busy_err:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))
    except RepositoryInvalidStateError as state_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(state_err))
    except (EmbeddingError, VectorStoreError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Embedding service or vector database failed while processing repository vectors.",
        )


@router.delete(
    "/{repo_id}/embeddings",
    response_model=RepositoryEmbeddingDeleteResponse,
    summary="Clear persisted ChromaDB vectors for a repository",
    description="Deletes the repository vector collection in ChromaDB and resets CodeUnit embedding state without deleting parsed CodeUnits.",
)
async def delete_repository_embeddings(
    repo_id: UUID,
    db: AsyncSession = Depends(get_db),
):
    repo = await RepositoryService.get_repository_by_id(repo_id, db)
    try:
        return await VectorIndexingService.clear_repository_embeddings(repo=repo, db=db)
    except RepositoryNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except RepositoryBusyError as busy_err:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))
    except VectorStoreError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector database failed while deleting repository vectors.",
        )


@router.delete(
    "/{repo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect a repository",
    description=(
        "Atomically acquires the repository lock, records durable deletion intent, removes persisted ChromaDB vectors, "
        "and deletes PostgreSQL records on success. If ChromaDB cleanup fails, preserves 'delete_failed' state for safe retry."
    ),
)
async def disconnect_repository(repo_id: UUID, db: AsyncSession = Depends(get_db)):
    try:
        await RepositoryService.disconnect_repository(repo_id, db)
        return None
    except RepositoryNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except RepositoryBusyError as busy_err:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))
    except VectorStoreError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to remove persisted vector collection; repository remains marked 'delete_failed' for safe retry.",
        )
