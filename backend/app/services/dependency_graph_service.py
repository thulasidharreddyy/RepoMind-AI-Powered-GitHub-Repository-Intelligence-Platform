"""
RepoMind Services – Dependency Graph & Architecture Service (Phase 8)
======================================================================
Loads repository-scoped files, Phase 3 `CodeUnit` import records, and per-file
unit counts from PostgreSQL under a repository read lease (`acquire_repository_read`),
then delegates graph construction and Mermaid diagram generation to pure modules.
"""

from collections import defaultdict
from dataclasses import asdict
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.architecture.graph_builder import (
    DEFAULT_MAX_GRAPH_EDGES,
    DEFAULT_MAX_GRAPH_NODES,
    build_dependency_graph,
)
from app.architecture.import_extractor import (
    SUPPORTED_GRAPH_LANGUAGES,
    ImportUnitSnapshot,
    RepoFileSnapshot,
    normalize_repo_relative_path,
)
from app.architecture.mermaid_generator import generate_mermaid_diagram
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.services.concurrency import (
    BUSY_REPOSITORY_STATUSES,
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
    acquire_repository_read,
)


class DependencyGraphService:
    """Service layer for building repository-scoped dependency graphs."""

    @staticmethod
    async def get_repository_dependency_graph(
        *,
        repo_id: UUID,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        include_external: bool = True,
        language: Optional[str] = None,
        path_prefix: Optional[str] = None,
        max_nodes: int = DEFAULT_MAX_GRAPH_NODES,
        max_edges: int = DEFAULT_MAX_GRAPH_EDGES,
    ) -> Dict[str, Any]:
        """
        Retrieve indexed repository metadata and construct the directed dependency
        graph + Mermaid diagram strictly scoped to `repo_id`.
        """
        clean_lang: Optional[str] = None
        if language is not None and language.strip():
            clean_lang = language.strip().lower()
            if clean_lang not in SUPPORTED_GRAPH_LANGUAGES:
                raise RepositoryInvalidStateError(
                    f"Unsupported language filter '{language}'. Supported: {', '.join(SUPPORTED_GRAPH_LANGUAGES)}."
                )

        if path_prefix is not None and path_prefix.strip():
            if normalize_repo_relative_path(path_prefix.rstrip("/")) is None:
                raise RepositoryInvalidStateError("Invalid repository path_prefix filter.")

        async with acquire_repository_read(
            repo_id,
            conflict_message="Repository is currently locked for ingestion, analysis, embedding sync, or deletion.",
        ):
            repo_res = await db.execute(
                select(
                    Repository.id,
                    Repository.user_id,
                    Repository.full_name,
                    Repository.status,
                    Repository.default_branch,
                ).where(Repository.id == repo_id)
            )
            repo_row = repo_res.one_or_none()
            if repo_row is None or (user_id is not None and repo_row[1] != user_id):
                raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")
            resolved_repo_id, _repo_owner_id, repo_full_name, repo_status, repo_default_branch = repo_row
            if repo_status in DELETING_REPOSITORY_STATUSES or repo_status in BUSY_REPOSITORY_STATUSES:
                raise RepositoryBusyError(
                    f"Repository '{repo_full_name}' is currently '{repo_status}' and cannot build a dependency graph."
                )

            files_res = await db.execute(
                select(
                    RepositoryFile.path,
                    RepositoryFile.language,
                    RepositoryFile.parse_status,
                    RepositoryFile.is_ignored,
                    RepositoryFile.is_binary,
                    RepositoryFile.size_bytes,
                )
                .where(
                    RepositoryFile.repository_id == repo_id,
                    RepositoryFile.is_ignored.is_(False),
                    RepositoryFile.is_binary.is_(False),
                )
                .order_by(RepositoryFile.path.asc())
            )
            metadata_rows = list(files_res.all())
            manifest_paths = [
                row[0]
                for row in metadata_rows
                if row[0] and (row[0] == "go.mod" or row[0].endswith("/go.mod"))
            ]
            manifest_contents_by_path: Dict[str, Optional[str]] = {}
            if manifest_paths:
                manifest_res = await db.execute(
                    select(RepositoryFile.path, RepositoryFile.content).where(
                        RepositoryFile.repository_id == repo_id,
                        RepositoryFile.path.in_(manifest_paths),
                    )
                )
                manifest_contents_by_path = {row[0]: row[1] for row in manifest_res.all()}

            file_snapshots: List[RepoFileSnapshot] = [
                RepoFileSnapshot(
                    path=p,
                    language=lang,
                    parse_status=parse_status,
                    is_ignored=bool(is_ignored),
                    is_binary=bool(is_binary),
                    size_bytes=int(size_bytes or 0),
                    content=manifest_contents_by_path.get(p),
                )
                for p, lang, parse_status, is_ignored, is_binary, size_bytes in metadata_rows
            ]

            counts_res = await db.execute(
                select(CodeUnit.file_path, CodeUnit.unit_type, func.count(CodeUnit.id))
                .where(CodeUnit.repository_id == repo_id)
                .group_by(CodeUnit.file_path, CodeUnit.unit_type)
            )
            unit_counts_by_file: Dict[str, Dict[str, int]] = defaultdict(dict)
            for fpath, utype, cnt in counts_res.all():
                unit_counts_by_file[fpath][utype] = int(cnt)

            imports_res = await db.execute(
                select(
                    CodeUnit.file_path,
                    CodeUnit.language,
                    CodeUnit.name,
                    CodeUnit.source_text,
                    CodeUnit.start_line,
                    CodeUnit.end_line,
                )
                .where(
                    CodeUnit.repository_id == repo_id,
                    CodeUnit.unit_type == "import",
                )
                .order_by(CodeUnit.file_path.asc(), CodeUnit.start_line.asc())
            )
            import_snapshots: List[ImportUnitSnapshot] = [
                ImportUnitSnapshot(
                    file_path=row[0],
                    language=row[1],
                    name=row[2],
                    source_text=row[3],
                    start_line=int(row[4]),
                    end_line=int(row[5]),
                )
                for row in imports_res.all()
            ]

            try:
                graph_data = build_dependency_graph(
                    files=file_snapshots,
                    import_units=import_snapshots,
                    unit_counts_by_file=unit_counts_by_file,
                    include_external=include_external,
                    language_filter=clean_lang,
                    path_prefix=path_prefix,
                    max_nodes=max_nodes,
                    max_edges=max_edges,
                )
            except ValueError as val_err:
                raise RepositoryInvalidStateError(str(val_err)) from val_err

            mermaid_res = generate_mermaid_diagram(graph_data)

            empty_reason: Optional[str] = None
            if not graph_data.nodes:
                if repo_status != "ready":
                    empty_reason = (
                        f"Repository status is '{repo_status}'. Complete ingestion/analysis to populate graph data."
                    )
                elif clean_lang or path_prefix:
                    empty_reason = "No indexed source files match the selected language or path prefix filter."
                else:
                    empty_reason = "No parsed source files or import relationships found for this repository."
            elif not graph_data.edges:
                empty_reason = "Source files are indexed, but no import relationships were detected under the current filter."

            return {
                "repository_id": resolved_repo_id,
                "full_name": repo_full_name,
                "status": repo_status,
                "default_branch": repo_default_branch,
                "supported_languages": list(graph_data.supported_languages),
                "limitations": list(graph_data.limitations),
                "nodes": [asdict(n) for n in graph_data.nodes],
                "edges": [asdict(e) for e in graph_data.edges],
                "stats": asdict(graph_data.stats),
                "mermaid_diagram": mermaid_res.diagram,
                "mermaid_truncated": mermaid_res.truncated,
                "mermaid_warning": mermaid_res.warning,
                "empty_reason": empty_reason,
            }
