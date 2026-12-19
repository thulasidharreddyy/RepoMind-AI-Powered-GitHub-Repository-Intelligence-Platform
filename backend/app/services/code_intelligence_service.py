"""
RepoMind Services – Code Intelligence Service (Phase 3)
========================================================
Coordinates incremental Tree-sitter parsing, SHA-256 file hash comparison,
filtering of ignored/binary/oversized files, and transactional PostgreSQL
persistence of extracted CodeUnit records.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.code_analysis.file_filter import should_parse_file
from app.code_analysis.hasher import compute_file_hash, has_file_changed
from app.code_analysis.language_detector import detect_language
from app.code_analysis.parser import parse_source_code
from app.core.config import settings
from app.core.logging import get_logger
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.services.concurrency import (
    BUSY_REPOSITORY_STATUSES,
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryNotFoundError,
    acquire_repository_lock,
)

logger = get_logger(__name__)


class CodeIntelligenceService:
    """
    Service for parsing repository source files into structured CodeUnit entities.
    """

    @staticmethod
    async def analyze_repository_files(
        repo_id: UUID,
        db: AsyncSession,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Incrementally parse source files belonging to repo_id and store extracted
        CodeUnit rows in PostgreSQL.

        Incremental behavior:
          - Computes deterministic SHA-256 hash of each file's source content.
          - If a file was previously parsed cleanly and its content_hash matches
            existing parsed units (unless force=True), re-parsing is skipped.
          - If a file changed, stale CodeUnit rows for that file are removed before
            inserting newly extracted units.
          - If a file became ignored, binary, oversized (>500 KB default), unsupported,
            or has no content, any stale CodeUnit rows are cleared and parse_status
            is marked 'skipped'.
        """
        batch_size = max(1, int(settings.ingestion_batch_size))
        offset = 0

        stats = {
            "total_files": 0,
            "parsed_files": 0,
            "reused_unchanged_files": 0,
            "skipped_files": 0,
            "error_files": 0,
            "total_units_extracted": 0,
        }

        max_size_bytes = int(settings.max_file_size_kb) * 1024

        while True:
            result = await db.execute(
                select(RepositoryFile)
                .where(RepositoryFile.repository_id == repo_id)
                .order_by(RepositoryFile.path.asc())
                .limit(batch_size)
                .offset(offset)
            )
            files_batch = list(result.scalars().all())
            if not files_batch:
                break

            offset += len(files_batch)
            stats["total_files"] += len(files_batch)

            for repo_file in files_batch:
                lang = detect_language(repo_file.path)
                repo_file.language = lang

                new_hash = compute_file_hash(repo_file.content)
                eligible, skip_reason = should_parse_file(
                    path=repo_file.path,
                    size_bytes=repo_file.size_bytes,
                    is_binary=repo_file.is_binary,
                    is_ignored=repo_file.is_ignored,
                    content=repo_file.content,
                    max_size_bytes=max_size_bytes,
                )

                if not eligible or lang is None:
                    # Clean up any previously parsed units if file is now excluded/unsupported
                    await db.execute(delete(CodeUnit).where(CodeUnit.file_id == repo_file.id))
                    repo_file.content_hash = new_hash
                    repo_file.parse_status = "skipped"
                    repo_file.parse_error = skip_reason if not eligible else "unsupported_language"
                    repo_file.parsed_at = None
                    stats["skipped_files"] += 1
                    continue

                # Incremental check: skip parsing if unchanged and previously parsed cleanly
                already_parsed_ok = repo_file.parse_status in ("parsed", "parsed_with_errors")
                if not force and already_parsed_ok and not has_file_changed(repo_file.content_hash, new_hash):
                    existing_unit_count_res = await db.execute(
                        select(func.count(CodeUnit.id)).where(
                            CodeUnit.file_id == repo_file.id,
                            CodeUnit.file_hash == new_hash,
                        )
                    )
                    existing_unit_count = existing_unit_count_res.scalar() or 0
                    # Empty valid source file yields 0 units, so also allow reuse when size == 0
                    if existing_unit_count > 0 or (repo_file.content is not None and not repo_file.content.strip()):
                        stats["reused_unchanged_files"] += 1
                        stats["parsed_files"] += 1
                        stats["total_units_extracted"] += existing_unit_count
                        continue

                # Replace any previous units for this file to prevent stale or duplicate rows
                await db.execute(delete(CodeUnit).where(CodeUnit.file_id == repo_file.id))

                try:
                    parse_res = parse_source_code(
                        source_text=repo_file.content or "",
                        language=lang,
                        file_path=repo_file.path,
                    )
                    assert new_hash is not None

                    new_records = [
                        CodeUnit(
                            repository_id=repo_id,
                            file_id=repo_file.id,
                            file_path=repo_file.path,
                            language=parse_res.language,
                            unit_type=unit.unit_type,
                            name=unit.name,
                            qualified_name=unit.qualified_name,
                            start_line=unit.start_line,
                            end_line=unit.end_line,
                            source_text=unit.source_text,
                            docstring=unit.docstring,
                            file_hash=new_hash,
                            metadata_json=unit.metadata or None,
                        )
                        for unit in parse_res.units
                    ]
                    if new_records:
                        db.add_all(new_records)

                    repo_file.content_hash = new_hash
                    repo_file.parse_status = "parsed_with_errors" if parse_res.has_errors else "parsed"
                    repo_file.parse_error = parse_res.error_summary
                    repo_file.parsed_at = datetime.now(timezone.utc)

                    stats["parsed_files"] += 1
                    stats["total_units_extracted"] += len(new_records)
                    if parse_res.has_errors:
                        stats["error_files"] += 1

                except Exception as exc:
                    logger.warning(
                        "file_parse_failed",
                        repo_id=str(repo_id),
                        path=repo_file.path,
                        error=str(exc),
                    )
                    repo_file.content_hash = new_hash
                    repo_file.parse_status = "error"
                    repo_file.parse_error = str(exc)[:500]
                    repo_file.parsed_at = datetime.now(timezone.utc)
                    stats["error_files"] += 1

            await db.commit()

        logger.info("code_intelligence_analysis_complete", repo_id=str(repo_id), **stats)
        return stats

    @staticmethod
    async def get_repository_code_units(
        repo_id: UUID,
        db: AsyncSession,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        file_path: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Query parsed CodeUnit records for a repository with optional filters."""
        query = select(CodeUnit).where(CodeUnit.repository_id == repo_id)
        count_query = select(func.count(CodeUnit.id)).where(CodeUnit.repository_id == repo_id)

        if language:
            query = query.where(CodeUnit.language == language)
            count_query = count_query.where(CodeUnit.language == language)
        if unit_type:
            query = query.where(CodeUnit.unit_type == unit_type)
            count_query = count_query.where(CodeUnit.unit_type == unit_type)
        if file_path:
            query = query.where(CodeUnit.file_path == file_path)
            count_query = count_query.where(CodeUnit.file_path == file_path)

        total_res = await db.execute(count_query)
        total = int(total_res.scalar() or 0)

        items_res = await db.execute(
            query.order_by(CodeUnit.file_path.asc(), CodeUnit.start_line.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list(items_res.scalars().all())
        return {"total": total, "items": items}

    @staticmethod
    async def get_analysis_summary(repo_id: UUID, repo: Repository, db: AsyncSession) -> Dict[str, Any]:
        """Compute aggregate Code Intelligence summary metrics for a repository."""
        status_rows = await db.execute(
            select(RepositoryFile.parse_status, func.count(RepositoryFile.id))
            .where(RepositoryFile.repository_id == repo_id)
            .group_by(RepositoryFile.parse_status)
        )
        status_counts = {row[0]: int(row[1]) for row in status_rows.all()}

        lang_rows = await db.execute(
            select(RepositoryFile.language, func.count(RepositoryFile.id))
            .where(RepositoryFile.repository_id == repo_id, RepositoryFile.language.isnot(None))
            .group_by(RepositoryFile.language)
        )
        languages = {row[0]: int(row[1]) for row in lang_rows.all()}

        unit_rows = await db.execute(
            select(CodeUnit.unit_type, func.count(CodeUnit.id))
            .where(CodeUnit.repository_id == repo_id)
            .group_by(CodeUnit.unit_type)
        )
        unit_types = {row[0]: int(row[1]) for row in unit_rows.all()}
        total_code_units = sum(unit_types.values())

        parsed_count = status_counts.get("parsed", 0) + status_counts.get("parsed_with_errors", 0)
        skipped_count = status_counts.get("skipped", 0)
        error_count = status_counts.get("error", 0) + status_counts.get("parsed_with_errors", 0)
        total_files = sum(status_counts.values())

        return {
            "repository_id": repo.id,
            "full_name": repo.full_name,
            "status": repo.status,
            "total_files": total_files,
            "parsed_files": parsed_count,
            "skipped_files": skipped_count,
            "error_files": error_count,
            "total_code_units": total_code_units,
            "languages": languages,
            "unit_types": unit_types,
        }

    @staticmethod
    async def analyze_repository_locked(
        repo: Repository,
        db: AsyncSession,
        force: bool = False,
        *,
        user_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        """
        Safely coordinate manual /analyze execution against ongoing ingestion,
        embedding sync, deletion, or parallel /analyze calls using atomic
        per-repository lock acquisition.
        """
        repo_id = repo.id
        async with acquire_repository_lock(
            repo_id,
            conflict_message="Repository ingestion, analysis, embedding sync, or deletion is already in progress.",
        ):
            current_repo = await db.get(Repository, repo_id)
            if current_repo is None or (user_id is not None and current_repo.user_id != user_id):
                raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")
            if (
                current_repo.status in BUSY_REPOSITORY_STATUSES
                or current_repo.status in DELETING_REPOSITORY_STATUSES
                or current_repo.embedding_status == "embedding"
            ):
                raise RepositoryBusyError(
                    f"Cannot analyze repository while '{current_repo.status}' / '{current_repo.embedding_status}' is already in progress."
                )

            current_repo.status = "parsing"
            current_repo.status_message = "Running Code Intelligence analysis..."
            await db.commit()

            try:
                stats = await CodeIntelligenceService.analyze_repository_files(
                    repo_id=current_repo.id,
                    db=db,
                    force=force,
                )
                current_repo.status = "ready"
                current_repo.status_message = (
                    f"Analysis complete: {stats['parsed_files']} files parsed into "
                    f"{stats['total_units_extracted']} code units."
                )
                await db.commit()
            except Exception as exc:
                await db.rollback()
                refreshed = await db.get(Repository, repo_id)
                if refreshed is not None and refreshed.status not in DELETING_REPOSITORY_STATUSES:
                    refreshed.status = "error"
                    refreshed.status_message = f"Analysis error: {str(exc)[:500]}"
                    await db.commit()
                raise

            return await CodeIntelligenceService.get_analysis_summary(current_repo.id, current_repo, db)
