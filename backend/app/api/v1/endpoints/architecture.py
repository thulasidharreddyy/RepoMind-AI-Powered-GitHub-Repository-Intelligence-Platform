"""
RepoMind API – Architecture & Dependency Visualization Endpoint (Phase 8)
==========================================================================
Exposes the repository-scoped dependency graph and Mermaid diagram endpoint
under `/api/v1/repositories/{repo_id}/dependency-graph`.
"""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.architecture.graph_builder import (
    DEFAULT_MAX_GRAPH_EDGES,
    DEFAULT_MAX_GRAPH_NODES,
)
from app.database.session import get_db
from app.models.user import User
from app.schemas.architecture import RepositoryDependencyGraphResponse
from app.schemas.error import error_responses
from app.security.rate_limit import rate_limit_authenticated
from app.services.concurrency import (
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
)
from app.services.dependency_graph_service import DependencyGraphService

router = APIRouter()


@router.get(
    "/{repo_id}/dependency-graph",
    response_model=RepositoryDependencyGraphResponse,
    dependencies=[Depends(rate_limit_authenticated("repo_read", mode="read"))],
    responses=error_responses(400, 401, 403, 404, 409, 429, 500, include_validation=True),
    summary="Get repository import & dependency graph",
    description=(
        "Builds a repository-scoped directed dependency graph (nodes, deduplicated edges, "
        "cycle metadata) and sanitized Mermaid diagram from indexed repository files and "
        "Phase 3 Tree-sitter import CodeUnits without executing repository code."
    ),
)
async def get_repository_dependency_graph(
    repo_id: UUID,
    include_external: bool = Query(
        True,
        description="Include external/stdlib module nodes in addition to internal file dependencies.",
    ),
    language: Optional[str] = Query(
        None,
        max_length=32,
        description="Optional filter by supported language (python, javascript, typescript, java, go, c, cpp).",
    ),
    path_prefix: Optional[str] = Query(
        None,
        max_length=1024,
        description="Optional repository-relative directory prefix filter (must stay inside repo root).",
    ),
    max_nodes: int = Query(
        DEFAULT_MAX_GRAPH_NODES,
        ge=10,
        le=500,
        description="Maximum number of nodes returned in the graph response.",
    ),
    max_edges: int = Query(
        DEFAULT_MAX_GRAPH_EDGES,
        ge=10,
        le=2000,
        description="Maximum number of edges returned in the graph response.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await DependencyGraphService.get_repository_dependency_graph(
            repo_id=repo_id,
            db=db,
            user_id=current_user.id,
            include_external=include_external,
            language=language,
            path_prefix=path_prefix,
            max_nodes=max_nodes,
            max_edges=max_edges,
        )
    except RepositoryNotFoundError as nf_err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(nf_err))
    except RepositoryBusyError as busy_err:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))
    except RepositoryInvalidStateError as inv_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(inv_err))
