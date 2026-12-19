"""
RepoMind Services – Vector Indexing & Incremental Embedding Orchestrator (Phase 4)
===================================================================================
Integrates PostgreSQL Phase 3 CodeUnit records with local SentenceTransformer
inference and persistent ChromaDB storage using deterministic SHA-256 hash tracking.

Partial-Failure & Crash Recovery Guarantees:
  1. Per-batch commits: Every embedding batch writes vectors to ChromaDB using
     deterministic CodeUnit UUIDs (`upsert_vectors`) and immediately commits the
     matching `embedded_hash` + `embedded_model` state in PostgreSQL.
  2. Crash after ChromaDB upsert / before PostgreSQL commit: On retry, vectors
     already stored in ChromaDB with matching `(content_hash, embedding_model)` are
     detected from ChromaDB metadata and reconciled in PostgreSQL without re-running
     CPU model inference.
  3. Crash after Phase 3 CodeUnit replacement/deletion / before ChromaDB cleanup:
     Stale or orphaned ChromaDB IDs absent from the eligible PostgreSQL CodeUnit ID set
     are detected and deleted cleanly during sync.
  4. Collection reset on model switch: Changing `EMBEDDING_MODEL` in configuration
     recreates the repository collection safely instead of colliding on vector dimensions.
"""

import asyncio
from datetime import datetime, timezone
import gc
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.embeddings.code_unit_formatter import (
    build_code_unit_metadata,
    format_orm_code_unit,
    is_code_unit_eligible,
    stable_vector_id,
)
from app.embeddings.embedding_service import (
    EmbeddingService,
    get_embedding_service,
)
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.services.concurrency import (
    BUSY_REPOSITORY_STATUSES,
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
    acquire_repository_lock,
)
from app.vector_store.chroma_store import (
    ChromaVectorStore,
    get_vector_store,
)

logger = get_logger(__name__)


def _sanitize_status_error(exc: Exception) -> str:
    """Keep error messages concise and free of internal secrets/tracebacks."""
    return str(exc or "Embedding synchronization failed.")[:500]


class VectorIndexingService:
    """Orchestrates incremental hash-based embedding generation and vector synchronization."""

    @staticmethod
    async def get_embedding_status(
        repo: Repository,
        db: AsyncSession,
        *,
        vector_store: Optional[ChromaVectorStore] = None,
        embedding_service: Optional[EmbeddingService] = None,
    ) -> Dict[str, Any]:
        """Compute non-mutating PostgreSQL + ChromaDB embedding metrics for a repository."""
        v_store = vector_store or get_vector_store()
        emb_svc = embedding_service or get_embedding_service()

        status_rows = await db.execute(
            select(CodeUnit.embedding_status, func.count(CodeUnit.id))
            .where(CodeUnit.repository_id == repo.id)
            .group_by(CodeUnit.embedding_status)
        )
        counts = {row[0]: int(row[1]) for row in status_rows.all()}
        total_code_units = sum(counts.values())
        embedded_units = counts.get("embedded", 0)
        pending_units = counts.get("pending", 0)
        skipped_units = counts.get("skipped", 0)
        error_units = counts.get("error", 0)
        eligible_code_units = total_code_units - skipped_units

        vector_count = await asyncio.to_thread(v_store.count_vectors, repo.id)

        return {
            "repository_id": repo.id,
            "full_name": repo.full_name,
            "repository_status": repo.status,
            "embedding_status": repo.embedding_status,
            "embedding_status_message": repo.embedding_status_message,
            "embedding_model": emb_svc.model_name,
            "total_code_units": total_code_units,
            "eligible_code_units": eligible_code_units,
            "embedded_units": embedded_units,
            "pending_units": pending_units,
            "skipped_units": skipped_units,
            "error_units": error_units,
            "vector_count": vector_count,
            "last_embedded_at": repo.last_embedded_at,
        }

    @staticmethod
    async def clear_repository_embeddings(
        repo: Repository,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
        vector_store: Optional[ChromaVectorStore] = None,
    ) -> Dict[str, Any]:
        """
        Delete ChromaDB vectors for a repository and reset PostgreSQL embedding tracking
        columns while preserving Phase 3 CodeUnit and RepositoryFile records.
        """
        repo_id = repo.id
        v_store = vector_store or get_vector_store()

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
                    f"Cannot clear embeddings while '{current_repo.status}' / '{current_repo.embedding_status}' is active."
                )

            deleted = await asyncio.to_thread(v_store.delete_repository_collection, repo_id)

            res = await db.execute(
                update(CodeUnit)
                .where(CodeUnit.repository_id == repo_id)
                .values(
                    embedding_status="pending",
                    embedded_hash=None,
                    embedded_model=None,
                    embedded_at=None,
                    embedding_error=None,
                )
            )
            reset_count = int(res.rowcount or 0)

            current_repo.embedding_status = "pending"
            current_repo.embedding_status_message = "Embeddings cleared."
            current_repo.embedded_units_count = 0
            current_repo.last_embedded_at = None
            await db.commit()

            return {
                "repository_id": current_repo.id,
                "full_name": current_repo.full_name,
                "collection_deleted": deleted,
                "reset_code_units": reset_count,
                "embedding_status": current_repo.embedding_status,
            }

    @staticmethod
    async def sync_repository_embeddings(
        repo: Repository,
        db: AsyncSession,
        *,
        force: bool = False,
        user_id: Optional[UUID] = None,
        embedding_service: Optional[EmbeddingService] = None,
        vector_store: Optional[ChromaVectorStore] = None,
    ) -> Dict[str, Any]:
        """
        Synchronize ChromaDB vectors incrementally with PostgreSQL Phase 3 CodeUnit rows.
        Atomically acquires the per-repository lock, batches CPU inference, reconciles
        interrupted runs, and prunes orphaned/stale vectors.
        """
        repo_id = repo.id
        emb_svc = embedding_service or get_embedding_service()
        v_store = vector_store or get_vector_store()
        active_model = emb_svc.model_name
        embed_batch_size = max(1, int(emb_svc.batch_size))
        db_page_size = max(embed_batch_size * 4, int(settings.ingestion_batch_size))
        max_text_chars = int(settings.embedding_max_text_chars)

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
                    f"Repository is busy or pending deletion ('{current_repo.status}' / '{current_repo.embedding_status}')."
                )
            if current_repo.status != "ready":
                raise RepositoryInvalidStateError(
                    f"Repository is in state '{current_repo.status}'; complete ingestion and code analysis before generating embeddings."
                )

            current_repo.embedding_status = "embedding"
            current_repo.embedding_status_message = "Synchronizing code-unit embeddings..."
            await db.commit()
            repo = current_repo

            stats = {
                "total_code_units": 0,
                "eligible_code_units": 0,
                "newly_embedded_units": 0,
                "reused_unchanged_units": 0,
                "recovered_units": 0,
                "skipped_ineligible_units": 0,
                "removed_stale_vectors": 0,
                "error_units": 0,
            }

            try:
                coll_meta = await asyncio.to_thread(v_store.get_collection_metadata, repo.id)
                stored_coll_model = (coll_meta or {}).get("embedding_model")
                model_switched = bool(
                    stored_coll_model is not None and stored_coll_model != active_model
                )

                if model_switched:
                    logger.info(
                        "embedding_model_changed_resetting_collection",
                        repo_id=str(repo.id),
                        old_model=stored_coll_model,
                        new_model=active_model,
                    )
                    await asyncio.to_thread(v_store.delete_repository_collection, repo.id)
                    await db.execute(
                        update(CodeUnit)
                        .where(CodeUnit.repository_id == repo.id)
                        .values(
                            embedding_status="pending",
                            embedded_hash=None,
                            embedded_model=None,
                            embedded_at=None,
                            embedding_error=None,
                        )
                    )
                    await db.commit()

                # Read existing vector IDs & lightweight scalar metadata only (no vectors/documents loaded)
                existing_chroma_map = await asyncio.to_thread(
                    v_store.get_all_vector_metadata,
                    repo.id,
                )

                eligible_pg_ids: Set[str] = set()
                pending_batch: List[Tuple[CodeUnit, str, Dict[str, Any]]] = []

                async def _flush_batch() -> None:
                    if not pending_batch:
                        return
                    units_list = [item[0] for item in pending_batch]
                    texts_list = [item[1] for item in pending_batch]
                    metas_list = [item[2] for item in pending_batch]
                    ids_list = [stable_vector_id(u.id) for u in units_list]

                    try:
                        vectors = await emb_svc.aembed_texts(texts_list, batch_size=embed_batch_size)
                        await asyncio.to_thread(
                            v_store.upsert_vectors,
                            repo.id,
                            ids_list,
                            vectors,
                            texts_list,
                            metas_list,
                            active_model,
                            embed_batch_size,
                        )
                    except Exception as batch_exc:
                        err_text = _sanitize_status_error(batch_exc)
                        for u in units_list:
                            u.embedding_status = "error"
                            u.embedding_error = err_text
                        await db.commit()
                        raise

                    now = datetime.now(timezone.utc)
                    for u in units_list:
                        u.embedding_status = "embedded"
                        u.embedded_hash = u.file_hash
                        u.embedded_model = active_model
                        u.embedded_at = now
                        u.embedding_error = None
                    await db.commit()

                    stats["newly_embedded_units"] += len(units_list)
                    pending_batch.clear()
                    del vectors, texts_list, metas_list, ids_list
                    gc.collect()

                offset = 0
                while True:
                    rows_res = await db.execute(
                        select(CodeUnit, RepositoryFile.is_ignored, RepositoryFile.is_binary)
                        .join(RepositoryFile, CodeUnit.file_id == RepositoryFile.id)
                        .where(CodeUnit.repository_id == repo.id)
                        .order_by(
                            CodeUnit.file_path.asc(),
                            CodeUnit.start_line.asc(),
                            CodeUnit.id.asc(),
                        )
                        .limit(db_page_size)
                        .offset(offset)
                    )
                    page_rows = list(rows_res.all())
                    if not page_rows:
                        break
                    offset += len(page_rows)

                    pg_dirty_on_page = False

                    for unit, file_is_ignored, file_is_binary in page_rows:
                        stats["total_code_units"] += 1
                        eligible, skip_reason = is_code_unit_eligible(
                            unit_type=unit.unit_type,
                            source_text=unit.source_text,
                            file_is_ignored=bool(file_is_ignored),
                            file_is_binary=bool(file_is_binary),
                        )

                        if not eligible:
                            stats["skipped_ineligible_units"] += 1
                            if (
                                unit.embedding_status != "skipped"
                                or unit.embedded_hash is not None
                                or unit.embedding_error != skip_reason
                            ):
                                unit.embedding_status = "skipped"
                                unit.embedded_hash = None
                                unit.embedded_model = None
                                unit.embedded_at = None
                                unit.embedding_error = skip_reason
                                pg_dirty_on_page = True
                            continue

                        unit_id_str = stable_vector_id(unit.id)
                        eligible_pg_ids.add(unit_id_str)
                        stats["eligible_code_units"] += 1

                        chroma_meta = existing_chroma_map.get(unit_id_str)
                        chroma_fresh = (
                            not force
                            and chroma_meta is not None
                            and chroma_meta.get("content_hash") == unit.file_hash
                            and chroma_meta.get("embedding_model") == active_model
                        )
                        pg_fresh = (
                            not force
                            and unit.embedding_status == "embedded"
                            and unit.embedded_hash == unit.file_hash
                            and unit.embedded_model == active_model
                        )

                        if chroma_fresh and pg_fresh:
                            stats["reused_unchanged_units"] += 1
                            continue

                        if chroma_fresh and not pg_fresh:
                            # Partial failure recovery: ChromaDB vector exists cleanly, reconcile PG without re-embedding
                            unit.embedding_status = "embedded"
                            unit.embedded_hash = unit.file_hash
                            unit.embedded_model = active_model
                            unit.embedded_at = datetime.now(timezone.utc)
                            unit.embedding_error = None
                            pg_dirty_on_page = True
                            stats["recovered_units"] += 1
                            stats["reused_unchanged_units"] += 1
                            continue

                        formatted_text = format_orm_code_unit(unit, max_chars=max_text_chars)
                        metadata = build_code_unit_metadata(unit, embedding_model=active_model)
                        pending_batch.append((unit, formatted_text, metadata))

                        if len(pending_batch) >= embed_batch_size:
                            await _flush_batch()
                            pg_dirty_on_page = False

                    if pg_dirty_on_page:
                        await db.commit()

                # Flush any final partial batch
                await _flush_batch()

                # Prune vectors belonging to deleted, modified, or newly-ineligible CodeUnits
                orphan_ids = sorted(set(existing_chroma_map.keys()) - eligible_pg_ids)
                if orphan_ids:
                    removed = await asyncio.to_thread(v_store.delete_vectors, repo.id, orphan_ids)
                    stats["removed_stale_vectors"] = removed

                vector_count = await asyncio.to_thread(v_store.count_vectors, repo.id)
                embedded_count_res = await db.execute(
                    select(func.count(CodeUnit.id)).where(
                        CodeUnit.repository_id == repo.id,
                        CodeUnit.embedding_status == "embedded",
                    )
                )
                embedded_total = int(embedded_count_res.scalar() or 0)

                now_done = datetime.now(timezone.utc)
                repo.embedding_status = "ready"
                repo.embedded_units_count = embedded_total
                repo.last_embedded_at = now_done
                repo.embedding_status_message = (
                    f"Embeddings ready: {embedded_total} unit(s) indexed "
                    f"({stats['newly_embedded_units']} embedded, "
                    f"{stats['reused_unchanged_units']} reused, "
                    f"{stats['removed_stale_vectors']} stale removed)."
                )
                await db.commit()

                logger.info(
                    "repository_embeddings_synced",
                    repo_id=str(repo.id),
                    model=active_model,
                    vector_count=vector_count,
                    **stats,
                )

                return {
                    "repository_id": repo.id,
                    "full_name": repo.full_name,
                    "embedding_status": repo.embedding_status,
                    "embedding_status_message": repo.embedding_status_message,
                    "embedding_model": active_model,
                    "total_code_units": stats["total_code_units"],
                    "eligible_code_units": stats["eligible_code_units"],
                    "newly_embedded_units": stats["newly_embedded_units"],
                    "reused_unchanged_units": stats["reused_unchanged_units"],
                    "recovered_units": stats["recovered_units"],
                    "skipped_ineligible_units": stats["skipped_ineligible_units"],
                    "removed_stale_vectors": stats["removed_stale_vectors"],
                    "error_units": stats["error_units"],
                    "vector_count": vector_count,
                    "last_embedded_at": repo.last_embedded_at,
                }

            except Exception as exc:
                await db.rollback()
                clean_msg = _sanitize_status_error(exc)
                logger.error("repository_embedding_sync_failed", repo_id=str(repo.id), error=clean_msg)
                refreshed = await db.get(Repository, repo_id)
                if refreshed is not None and refreshed.status not in DELETING_REPOSITORY_STATUSES:
                    embedded_count_res = await db.execute(
                        select(func.count(CodeUnit.id)).where(
                            CodeUnit.repository_id == repo_id,
                            CodeUnit.embedding_status == "embedded",
                        )
                    )
                    refreshed.embedding_status = "error"
                    refreshed.embedded_units_count = int(embedded_count_res.scalar() or 0)
                    refreshed.embedding_status_message = f"Embedding error: {clean_msg}"
                    await db.commit()
                raise
