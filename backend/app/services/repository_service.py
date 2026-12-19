"""
RepoMind Services – Repository Management & Ingestion Service
==============================================================
Orchestrates repository URL validation, metadata synchronization, batched
source-content retrieval (REST API + locked-down Git Smart Protocol fallback),
incremental file hash upsert, and Phase 3 Code Intelligence extraction.
"""

import asyncio
from datetime import datetime, timezone
import os
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.code_analysis.file_filter import (
    is_binary_extension,
    is_file_ignored,
    is_file_oversized,
)
from app.code_analysis.hasher import compute_file_hash
from app.code_analysis.language_detector import detect_language
from app.core.config import settings
from app.core.logging import get_logger
from app.database.session import AsyncSessionLocal
from app.github.client import (
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubClient,
    GitHubRateLimitError,
    GitHubResourceNotFoundError,
    GitHubSSRFError,
    GitHubTreeIncompleteError,
)
from app.github.git_service import GitCloneError, GitService
from app.models.agent_run import AgentRun
from app.models.code_unit import CodeUnit
from app.models.comparison import Comparison
from app.models.repository import Repository, RepositoryFile
from app.security.encryption import decrypt_token, encrypt_token, mask_token
from app.security.url_validator import (
    URLValidationError,
    validate_github_token,
    validate_github_url,
)
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import (
    BUSY_REPOSITORY_STATUSES,
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryNotFoundError,
    acquire_repository_lock,
    get_repository_lock,
    has_active_agent_runs_for_repo,
)
from app.vector_store.chroma_store import ChromaVectorStore, VectorStoreError, get_vector_store

logger = get_logger(__name__)

IN_PROGRESS_STATUSES = BUSY_REPOSITORY_STATUSES


def _sanitize_error_message(error: Any, raw_token: Optional[str] = None) -> str:
    """Ensure credentials and Bearer/GitHub tokens are stripped before persisting or logging error details."""
    import re

    msg = str(error) if error is not None else "Unknown error"
    if raw_token:
        msg = msg.replace(raw_token, "******")
    msg = re.sub(r"https://[^/\s:@]+:[^/\s@]+@", "https://***:***@", msg)
    msg = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer ******", msg)
    msg = re.sub(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+", "******", msg)
    return msg[:1000]


async def _upsert_file_batch(
    session: AsyncSession,
    repo_id: UUID,
    existing_by_path: Dict[str, RepositoryFile],
    batch_items: List[Dict[str, Any]],
) -> int:
    """
    Upsert a bounded batch of file records into PostgreSQL while preserving existing
    RepositoryFile IDs when path exists (enabling incremental CodeUnit hash reuse).
    """
    processed = 0
    for item in batch_items:
        path = item["path"]
        content = item.get("content")
        new_hash = compute_file_hash(content)
        lang = detect_language(path)

        existing = existing_by_path.get(path)
        if existing is not None:
            old_hash = existing.content_hash
            existing.size_bytes = item["size_bytes"]
            existing.sha = item.get("sha")
            existing.extension = item.get("extension")
            existing.is_binary = item["is_binary"]
            existing.is_ignored = item["is_ignored"]
            existing.content = content
            existing.language = lang
            # Mark pending only when content actually changed or became ineligible
            if existing.is_binary or existing.is_ignored or content is None or old_hash != new_hash:
                existing.parse_status = "pending"
                existing.parse_error = None
        else:
            record = RepositoryFile(
                repository_id=repo_id,
                path=path,
                size_bytes=item["size_bytes"],
                sha=item.get("sha"),
                extension=item.get("extension"),
                is_binary=item["is_binary"],
                is_ignored=item["is_ignored"],
                content=content,
                language=lang,
                parse_status="pending",
            )
            session.add(record)
            existing_by_path[path] = record

        processed += 1

    await session.flush()
    return processed


async def ingest_repository_task(
    repo_id: UUID,
    owner: str,
    repo_name: str,
    default_branch: str,
    canonical_url: str,
    raw_token: Optional[str] = None,
) -> None:
    """
    Coordinate background repository ingestion and Code Intelligence parsing
    under atomic per-repository lock acquisition so parallel mutations or deletion
    cannot interleave with repository_files or code_units.
    """
    logger.info("starting_ingestion_task", repo_id=str(repo_id), repo=f"{owner}/{repo_name}")
    try:
        async with acquire_repository_lock(
            repo_id,
            conflict_message="Cannot start ingestion while another repository operation holds the lock.",
        ):
            await _run_ingestion_job(
                repo_id=repo_id,
                owner=owner,
                repo_name=repo_name,
                default_branch=default_branch,
                canonical_url=canonical_url,
                raw_token=raw_token,
            )
    except RepositoryBusyError:
        logger.warning("ingestion_task_skipped_lock_busy", repo_id=str(repo_id), repo=f"{owner}/{repo_name}")


async def _cleanup_failed_git_fallback_state(
    session: AsyncSession,
    repo_id: UUID,
    status_message: str,
    default_branch: Optional[str] = None,
) -> None:
    """
    Roll back uncommitted transaction state after a Git fallback failure, remove partial
    RepositoryFile records for `repo_id` only (preserving other repositories), reset
    ingestion counters and commit metadata, and record the error status.
    """
    await session.rollback()
    await session.execute(
        delete(RepositoryFile).where(RepositoryFile.repository_id == repo_id)
    )
    result = await session.execute(select(Repository).where(Repository.id == repo_id))
    repo = result.scalar_one_or_none()
    if repo and repo.status not in DELETING_REPOSITORY_STATUSES:
        repo.total_files = 0
        repo.processed_files = 0
        repo.last_commit_sha = None
        repo.last_commit_message = None
        if default_branch is not None:
            repo.default_branch = default_branch
        repo.status = "error"
        repo.status_message = status_message
    await session.commit()


async def _run_ingestion_job(
    repo_id: UUID,
    owner: str,
    repo_name: str,
    default_branch: str,
    canonical_url: str,
    raw_token: Optional[str] = None,
) -> None:
    """Execute ingestion, batched DB persistence, and Phase 3 Tree-sitter parsing."""
    initial_default_branch: Optional[str] = None
    git_fallback_started = False
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(select(Repository).where(Repository.id == repo_id))
            repo = result.scalar_one_or_none()
            if not repo or repo.status in DELETING_REPOSITORY_STATUSES:
                logger.info(
                    "repo_missing_or_deleting_for_ingestion",
                    repo_id=str(repo_id),
                    status=repo.status if repo else None,
                )
                return

            initial_default_branch = repo.default_branch
            repo.status = "fetching_tree"
            repo.status_message = "Retrieving repository commit and file tree..."
            repo.processed_files = 0
            await session.commit()

            # Load existing files keyed by path so unchanged files keep IDs & parsed CodeUnits
            existing_res = await session.execute(
                select(RepositoryFile).where(RepositoryFile.repository_id == repo_id)
            )
            existing_by_path: Dict[str, RepositoryFile] = {
                rf.path: rf for rf in existing_res.scalars().all()
            }

            seen_paths = set()
            max_files = int(settings.max_repo_files)
            max_size_bytes = int(settings.max_file_size_kb) * 1024
            batch_size = max(1, int(settings.ingestion_batch_size))

            commit_sha: Optional[str] = None
            commit_msg: Optional[str] = None
            total_selected_files = 0
            processed_count = 0
            truncated_by_limit = False
            failed_blobs: List[str] = []

            # Strategy 1: GitHub REST API (with blob content retrieval)
            rest_api_success = False
            fallback_eligible = False
            git_fallback_started = False

            try:
                async with GitHubClient(token=raw_token) as gh:
                    commit_info = await gh.get_latest_commit(owner, repo_name, default_branch)
                    commit_sha = commit_info.get("sha")
                    commit_msg = commit_info.get("message")

                    if not commit_sha:
                        raise GitHubAPIError("Could not determine latest commit SHA from GitHub.")

                    tree_result = await gh.get_git_tree(owner, repo_name, commit_sha)
                    all_tree_items = tree_result.files

                    if len(all_tree_items) > max_files:
                        truncated_by_limit = True
                        selected_items = all_tree_items[:max_files]
                        logger.warning(
                            "max_repo_files_reached",
                            limit=max_files,
                            discovered=len(all_tree_items),
                            repo=f"{owner}/{repo_name}",
                        )
                    else:
                        selected_items = all_tree_items

                    # Deduplicate paths while keeping order
                    deduped_items: List[Dict[str, Any]] = []
                    for item in selected_items:
                        p = item.get("path", "").replace("\\", "/")
                        if not p or p in seen_paths:
                            continue
                        seen_paths.add(p)
                        item_copy = dict(item)
                        item_copy["path"] = p
                        deduped_items.append(item_copy)

                    total_selected_files = len(deduped_items)
                    repo.status = "fetching_files"
                    repo.total_files = total_selected_files
                    repo.status_message = f"Retrieving source content for {total_selected_files} file(s)..."
                    await session.commit()

                    # Process tree items in bounded batches to control memory and DB transactions
                    for idx in range(0, len(deduped_items), batch_size):
                        chunk = deduped_items[idx:idx + batch_size]
                        prepared_batch: List[Dict[str, Any]] = []

                        for item in chunk:
                            path = item["path"]
                            size = int(item.get("size") or 0)
                            sha = item.get("sha")
                            _, ext = os.path.splitext(path.lower())
                            is_bin = is_binary_extension(path)
                            is_ign = is_file_ignored(path, is_dir=False)
                            oversized = is_file_oversized(size, max_size_bytes=max_size_bytes)

                            content: Optional[str] = None
                            if not is_bin and not is_ign and not oversized:
                                if not sha:
                                    failed_blobs.append(path)
                                    logger.warning("missing_blob_sha", path=path, repo_id=str(repo_id))
                                else:
                                    try:
                                        content, detected_bin = await gh.get_blob_content(owner, repo_name, sha)
                                        if detected_bin:
                                            is_bin = True
                                            content = None
                                    except (GitHubRateLimitError, GitHubAuthenticationError, GitHubSSRFError):
                                        # Propagate auth/SSRF/rate-limit upward without continuing unbounded requests
                                        raise
                                    except GitHubAPIError as blob_err:
                                        failed_blobs.append(path)
                                        logger.warning(
                                            "blob_fetch_failed",
                                            path=path,
                                            error=_sanitize_error_message(blob_err, raw_token),
                                        )

                            prepared_batch.append({
                                "path": path,
                                "size_bytes": size,
                                "sha": sha,
                                "extension": ext,
                                "is_binary": is_bin,
                                "is_ignored": is_ign,
                                "content": content,
                            })

                        processed_count += await _upsert_file_batch(
                            session, repo_id, existing_by_path, prepared_batch
                        )
                        repo.processed_files = processed_count
                        await session.commit()

                    rest_api_success = True
                    logger.info(
                        "ingestion_via_rest_api_complete",
                        files=processed_count,
                        failed_blobs=len(failed_blobs),
                        tree_mode=tree_result.mode,
                    )

            except (GitHubAuthenticationError, GitHubSSRFError) as fatal_err:
                # Permanent auth failure or SSRF violation -> abort immediately, never bypass via Git clone
                clean_msg = _sanitize_error_message(fatal_err, raw_token)
                logger.error("ingestion_security_or_auth_failed", repo_id=str(repo_id), error=clean_msg)
                repo.status = "error"
                repo.status_message = clean_msg
                await session.commit()
                return

            except (GitHubRateLimitError, GitHubTreeIncompleteError) as rl_or_tree_err:
                clean_msg = _sanitize_error_message(rl_or_tree_err, raw_token)
                logger.warning(
                    "rest_ingestion_rate_limited_or_incomplete",
                    repo_id=str(repo_id),
                    error=clean_msg,
                    has_token=bool(raw_token),
                )
                # Only allow single-shot public Git shallow fallback when unauthenticated rate-limit
                # or incomplete recursive tree occurs (never bypass valid authenticated rate limits repeatedly)
                if raw_token and isinstance(rl_or_tree_err, GitHubRateLimitError):
                    repo.status = "error"
                    repo.status_message = f"GitHub API rate limit exceeded: {clean_msg}"
                    await session.commit()
                    return
                fallback_eligible = True
                seen_paths.clear()
                failed_blobs.clear()
                processed_count = 0

            except GitHubAPIError as api_err:
                clean_msg = _sanitize_error_message(api_err, raw_token)
                logger.error("rest_ingestion_api_failed", repo_id=str(repo_id), error=clean_msg)
                repo.status = "error"
                repo.status_message = clean_msg
                await session.commit()
                return

            # Strategy 2: Controlled Git Smart Protocol shallow clone fallback (streamed in batches)
            if not rest_api_success:
                if not fallback_eligible:
                    return

                git_fallback_started = True
                repo.status = "fetching_files"
                repo.status_message = "Fetching repository via locked-down Git Smart Protocol fallback..."
                await session.commit()

                try:
                    for event in GitService.clone_and_iter_batches(
                        canonical_url=canonical_url,
                        owner=owner,
                        repo_name=repo_name,
                        token=raw_token,
                        batch_size=batch_size,
                    ):
                        if event["type"] == "metadata":
                            commit_sha = event["commit_sha"]
                            commit_msg = event["commit_message"]
                            repo.default_branch = event.get("default_branch", repo.default_branch)
                        elif event["type"] == "batch":
                            batch_items = []
                            for item in event["files"]:
                                p = item["path"]
                                if p in seen_paths:
                                    continue
                                seen_paths.add(p)
                                item["sha"] = None
                                batch_items.append(item)
                            if batch_items:
                                processed_count += await _upsert_file_batch(
                                    session, repo_id, existing_by_path, batch_items
                                )
                            if event.get("truncated"):
                                truncated_by_limit = True
                            repo.total_files = max(repo.total_files, processed_count)
                            repo.processed_files = processed_count
                            await session.commit()
                    total_selected_files = processed_count
                    logger.info("ingestion_via_git_smart_protocol_success", files=processed_count)
                except GitCloneError as git_err:
                    clean_msg = _sanitize_error_message(git_err, raw_token)
                    await _cleanup_failed_git_fallback_state(
                        session,
                        repo_id,
                        clean_msg,
                        default_branch=initial_default_branch,
                    )
                    return
                except Exception as fallback_err:
                    clean_msg = _sanitize_error_message(fallback_err, raw_token)
                    logger.error(
                        "git_fallback_unexpected_error",
                        repo_id=str(repo_id),
                        error=clean_msg,
                    )
                    await _cleanup_failed_git_fallback_state(
                        session,
                        repo_id,
                        f"Ingestion error: {clean_msg}",
                        default_branch=initial_default_branch,
                    )
                    return

            # Delete files that no longer exist in the repository tree (cascades CodeUnits)
            removed_paths = [p for p in existing_by_path.keys() if p not in seen_paths]
            if removed_paths:
                await session.execute(
                    delete(RepositoryFile).where(
                        RepositoryFile.repository_id == repo_id,
                        RepositoryFile.path.in_(removed_paths),
                    )
                )
                await session.commit()

            # Check for failed source-content retrievals BEFORE claiming ready
            if failed_blobs:
                sample = ", ".join(failed_blobs[:5])
                suffix = "..." if len(failed_blobs) > 5 else ""
                repo.last_commit_sha = commit_sha
                repo.last_commit_message = commit_msg
                repo.total_files = total_selected_files
                repo.processed_files = processed_count
                repo.status = "error"
                repo.status_message = (
                    f"Ingestion incomplete: failed to retrieve source content for "
                    f"{len(failed_blobs)} file(s) ({sample}{suffix})."
                )
                await session.commit()
                return

            # Phase 3: Run Tree-sitter Code Intelligence extraction & hash tracking
            repo.last_commit_sha = commit_sha
            repo.last_commit_message = commit_msg
            repo.total_files = total_selected_files
            repo.processed_files = processed_count
            repo.status = "parsing"
            repo.status_message = "Analyzing source code with Tree-sitter..."
            await session.commit()

            analysis_stats = await CodeIntelligenceService.analyze_repository_files(
                repo_id=repo_id,
                db=session,
                force=False,
            )

            repo.status = "ready"
            trunc_note = f" (capped at {max_files} files limit)" if truncated_by_limit else ""
            repo.status_message = (
                f"Repository ready: {processed_count} files indexed{trunc_note}, "
                f"{analysis_stats['parsed_files']} parsed into {analysis_stats['total_units_extracted']} code units."
            )
            await session.commit()
            logger.info(
                "ingestion_and_analysis_completed",
                repo_id=str(repo_id),
                files=processed_count,
                units=analysis_stats["total_units_extracted"],
            )

        except Exception as e:
            clean_err = _sanitize_error_message(e, raw_token)
            logger.error("ingestion_unexpected_error", repo_id=str(repo_id), error=clean_err)
            if git_fallback_started:
                await _cleanup_failed_git_fallback_state(
                    session,
                    repo_id,
                    f"Ingestion error: {clean_err}",
                    default_branch=initial_default_branch,
                )
            else:
                await session.rollback()
                result = await session.execute(select(Repository).where(Repository.id == repo_id))
                repo = result.scalar_one_or_none()
                if repo:
                    repo.status = "error"
                    repo.status_message = f"Ingestion error: {clean_err}"
                    await session.commit()


class RepositoryService:
    """
    High-level business service for repository operations.
    """

    @staticmethod
    async def connect_repository(
        url: str,
        token: Optional[str],
        background_tasks: BackgroundTasks,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Repository:
        """
        Validate URL & token, query metadata, persist repository, and dispatch ingestion.
        """
        try:
            owner, repo_name, canonical_url = validate_github_url(url)
            token = validate_github_token(token)
        except URLValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Security validation failed: {str(e)}",
            )

        full_name = f"{owner}/{repo_name}"

        # Fast-fail before GitHub API call if the caller's existing repository is busy or pending deletion
        if user_id is not None:
            existing_stmt = select(Repository).where(
                Repository.user_id == user_id,
                Repository.full_name == full_name,
            )
        else:
            existing_stmt = select(Repository).where(
                Repository.user_id.is_(None),
                Repository.full_name == full_name,
            )
        existing_result = await db.execute(existing_stmt)
        existing_repo = existing_result.scalar_one_or_none()
        if existing_repo and (
            existing_repo.status in IN_PROGRESS_STATUSES
            or existing_repo.status in DELETING_REPOSITORY_STATUSES
            or existing_repo.embedding_status == "embedding"
            or get_repository_lock(existing_repo.id).locked()
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Repository ingestion, analysis, embedding sync, or deletion cleanup is already in progress for this repository.",
            )

        meta: Dict[str, Any] = {
            "name": repo_name,
            "owner": owner,
            "full_name": full_name,
            "description": None,
            "url": canonical_url,
            "default_branch": "main",
            "is_private": bool(token),
            "language": None,
            "stars_count": 0,
            "forks_count": 0,
            "open_issues_count": 0,
            "size_kb": 0,
        }

        try:
            async with GitHubClient(token=token) as gh:
                api_meta = await gh.get_repository_metadata(owner, repo_name)
                meta.update(api_meta)
        except GitHubAuthenticationError as auth_err:
            code = auth_err.status_code or status.HTTP_401_UNAUTHORIZED
            raise HTTPException(
                status_code=code,
                detail=_sanitize_error_message(auth_err, token),
            )
        except GitHubSSRFError as ssrf_err:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_sanitize_error_message(ssrf_err, token),
            )
        except GitHubResourceNotFoundError as not_found_err:
            if not token:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Repository not found or private. For private repositories, please provide an authorized token.",
                )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=_sanitize_error_message(not_found_err, token),
            )
        except GitHubRateLimitError as rl_err:
            if token:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=_sanitize_error_message(rl_err, token),
                )
            logger.warning("metadata_fetch_rate_limited", error=_sanitize_error_message(rl_err, token))
            meta["description"] = f"Repository {full_name}"
        except GitHubAPIError as api_err:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=_sanitize_error_message(api_err, token),
            )

        encrypted_token = encrypt_token(token) if token else None
        existing_repo_id = existing_repo.id if existing_repo is not None else None

        def _build_new_repo() -> Repository:
            new_repo = Repository(
                user_id=user_id,
                owner=owner,
                name=repo_name,
                full_name=full_name,
                url=canonical_url,
                description=meta["description"],
                default_branch=meta["default_branch"],
                is_private=meta["is_private"],
                language=meta["language"],
                stars_count=meta["stars_count"],
                forks_count=meta["forks_count"],
                open_issues_count=meta["open_issues_count"],
                size_kb=meta["size_kb"],
                encrypted_token=encrypted_token,
                status="connected",
                status_message="Repository verified. Ingesting files...",
            )
            db.add(new_repo)
            return new_repo

        if existing_repo_id is not None:
            try:
                async with acquire_repository_lock(
                    existing_repo_id,
                    conflict_message="Repository ingestion, analysis, embedding sync, or deletion is already in progress.",
                ):
                    repo = await db.get(Repository, existing_repo_id)
                    if repo is None:
                        repo = _build_new_repo()
                    else:
                        if (
                            repo.status in IN_PROGRESS_STATUSES
                            or repo.status in DELETING_REPOSITORY_STATUSES
                            or repo.embedding_status == "embedding"
                        ):
                            raise HTTPException(
                                status_code=status.HTTP_409_CONFLICT,
                                detail="Repository ingestion, analysis, embedding sync, or deletion cleanup is already in progress for this repository.",
                            )
                        repo.url = canonical_url
                        repo.description = meta["description"]
                        repo.default_branch = meta["default_branch"]
                        repo.is_private = meta["is_private"]
                        repo.language = meta["language"]
                        repo.stars_count = meta["stars_count"]
                        repo.forks_count = meta["forks_count"]
                        repo.open_issues_count = meta["open_issues_count"]
                        repo.size_kb = meta["size_kb"]
                        if encrypted_token is not None:
                            repo.encrypted_token = encrypted_token
                        repo.status = "connected"
                        repo.status_message = "Repository verified. Ingesting files..."

                    await db.commit()
                    await db.refresh(repo)
            except RepositoryBusyError as busy_err:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(busy_err))
        else:
            repo = _build_new_repo()
            await db.commit()
            await db.refresh(repo)

        background_tasks.add_task(
            ingest_repository_task,
            repo.id,
            owner,
            repo_name,
            repo.default_branch,
            canonical_url,
            token,
        )

        return repo

    @staticmethod
    async def list_repositories(
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> List[Repository]:
        """List connected repositories ordered by creation date, scoped to owner when provided."""
        stmt = select(Repository)
        if user_id is not None:
            stmt = stmt.where(Repository.user_id == user_id)
        result = await db.execute(stmt.order_by(Repository.created_at.desc()))
        return list(result.scalars().all())

    @staticmethod
    async def get_repository_by_id(
        repo_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Repository:
        """Get repository by ID (scoped to owner when provided) or raise 404."""
        stmt = select(Repository).where(Repository.id == repo_id)
        if user_id is not None:
            stmt = stmt.where(Repository.user_id == user_id)
        result = await db.execute(stmt)
        repo = result.scalar_one_or_none()
        if not repo:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Repository '{repo_id}' not found.",
            )
        return repo

    @staticmethod
    async def get_repository_tree(
        repo_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> List[RepositoryFile]:
        """Fetch the full file tree of a connected repository."""
        await RepositoryService.get_repository_by_id(repo_id, db, user_id=user_id)
        result = await db.execute(
            select(RepositoryFile)
            .where(RepositoryFile.repository_id == repo_id)
            .order_by(RepositoryFile.path.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_file_content(
        repo_id: UUID,
        file_path: str,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> RepositoryFile:
        """Retrieve file details and content with strict repo-relative path validation."""
        await RepositoryService.get_repository_by_id(repo_id, db, user_id=user_id)
        normalized_path = (file_path or "").lstrip("/")
        if (
            not normalized_path
            or len(normalized_path) > 1024
            or "\\" in normalized_path
            or any(ord(ch) < 32 for ch in normalized_path)
            or any(part in ("", ".", "..") for part in normalized_path.split("/"))
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid repository-relative file path.",
            )

        result = await db.execute(
            select(RepositoryFile).where(
                RepositoryFile.repository_id == repo_id,
                RepositoryFile.path == normalized_path,
            )
        )
        repo_file = result.scalar_one_or_none()
        if not repo_file:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"File '{normalized_path}' not found in repository.",
            )

        return repo_file

    @staticmethod
    async def disconnect_repository(
        repo_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
        vector_store: Optional[ChromaVectorStore] = None,
    ) -> None:
        """
        Safely disconnect a repository using atomic lock acquisition and two-phase
        durable cleanup recovery:
          1. Acquire exclusive per-repository lock atomically (zero awaited gap).
          2. Verify repository existence and ownership BEFORE busy/conflict checks.
          3. Record durable deletion intent (`status='deleting'`, scrub PAT) and commit
             to PostgreSQL BEFORE attempting ChromaDB cleanup.
          4. Delete ChromaDB vector collection idempotently. If ChromaDB fails,
             preserve PostgreSQL record in `'delete_failed'` state and raise
             VectorStoreError so operators/startup recovery can safely retry.
          5. Delete the PostgreSQL Repository row ONLY after ChromaDB cleanup succeeds.
        """
        v_store = vector_store or get_vector_store()

        async with acquire_repository_lock(
            repo_id,
            conflict_message=(
                "Cannot disconnect repository while ingestion, analysis, embedding sync, "
                "deletion, or an active agent run is in progress."
            ),
        ):
            repo_res = await db.execute(
                select(Repository).where(Repository.id == repo_id).with_for_update()
            )
            repo = repo_res.scalar_one_or_none()
            if not repo or (user_id is not None and repo.user_id != user_id):
                await db.rollback()
                raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")

            if has_active_agent_runs_for_repo(repo_id):
                await db.rollback()
                raise RepositoryBusyError(
                    "Cannot disconnect repository while an active agent run is executing."
                )

            active_run_res = await db.execute(
                select(AgentRun.id)
                .where(
                    AgentRun.repository_id == repo_id,
                    AgentRun.status == "running",
                )
                .limit(1)
            )
            if active_run_res.scalar_one_or_none() is not None:
                await db.rollback()
                raise RepositoryBusyError(
                    "Cannot disconnect repository while an active agent run is executing."
                )

            active_comp_res = await db.execute(
                select(Comparison.id)
                .where(
                    ((Comparison.repository_a_id == repo_id) | (Comparison.repository_b_id == repo_id)),
                    Comparison.status == "running",
                )
                .limit(1)
            )
            if active_comp_res.scalar_one_or_none() is not None:
                await db.rollback()
                raise RepositoryBusyError(
                    "Cannot disconnect repository while an active multi-repository comparison is executing."
                )

            if repo.status in IN_PROGRESS_STATUSES or repo.embedding_status == "embedding":
                await db.rollback()
                raise RepositoryBusyError(
                    "Cannot disconnect repository while ingestion, analysis, or embedding sync is in progress."
                )

            full_name = repo.full_name

            # Step 1: Record durable deletion intent before mutating external ChromaDB state
            repo.encrypted_token = None
            if repo.deletion_requested_at is None:
                repo.deletion_requested_at = datetime.now(timezone.utc)
            repo.status = "deleting"
            repo.status_message = "Deletion pending: removing persisted vector collection..."
            repo.embedding_status = "deleting"
            repo.embedding_status_message = "ChromaDB vector collection cleanup pending."
            await db.commit()

            # Step 2: Delete persisted ChromaDB vector collection idempotently
            try:
                await asyncio.to_thread(v_store.delete_repository_collection, repo_id)
            except Exception as vec_exc:
                err_summary = _sanitize_error_message(vec_exc)
                await db.rollback()
                failed_repo = await db.get(Repository, repo_id)
                if failed_repo is not None:
                    failed_repo.status = "delete_failed"
                    failed_repo.status_message = (
                        "Deletion failed while cleaning vector storage. Retry DELETE /repositories/{id} or restart service."
                    )
                    failed_repo.embedding_status = "delete_failed"
                    failed_repo.embedding_status_message = f"Vector cleanup failed: {err_summary[:300]}"
                    await db.commit()
                logger.error(
                    "chromadb_cleanup_on_disconnect_failed",
                    repo_id=str(repo_id),
                    full_name=full_name,
                    error=err_summary,
                )
                raise VectorStoreError(
                    "Failed to delete ChromaDB vector collection; repository preserved for retry."
                ) from vec_exc

            # Step 3: Remove PostgreSQL repository row only after ChromaDB cleanup succeeds
            await db.delete(repo)
            await db.commit()
            logger.info("repository_disconnected", repo_id=str(repo_id), full_name=full_name)

    @staticmethod
    async def recover_interrupted_ingestions(session: AsyncSession) -> int:
        """
        Recover from server restarts or crashes.
        Finds repositories stuck in ingestion/parsing OR 'embedding' states (never overwriting
        pending deletion states) and transitions them safely to 'error' for retry.
        """
        result = await session.execute(
            select(Repository).where(
                Repository.status.notin_(DELETING_REPOSITORY_STATUSES),
                (Repository.status.in_(IN_PROGRESS_STATUSES))
                | (Repository.embedding_status == "embedding"),
            )
        )
        stuck_repos = list(result.scalars().all())
        for repo in stuck_repos:
            if repo.status in IN_PROGRESS_STATUSES:
                repo.status = "error"
                repo.status_message = "Ingestion interrupted by server restart. Please re-trigger ingestion."
            if repo.embedding_status == "embedding":
                repo.embedding_status = "error"
                repo.embedding_status_message = (
                    "Embedding sync interrupted by server restart. Re-trigger embedding sync to resume safely."
                )
            logger.warning(
                "recovered_interrupted_repository_task",
                repo_id=str(repo.id),
                full_name=repo.full_name,
                status=repo.status,
                embedding_status=repo.embedding_status,
            )
        if stuck_repos:
            await session.commit()
        return len(stuck_repos)

    @staticmethod
    async def recover_pending_deletions(
        session: AsyncSession,
        *,
        vector_store: Optional[ChromaVectorStore] = None,
    ) -> Dict[str, int]:
        """
        Recover repositories left in durable 'deleting' or 'delete_failed' state after
        a ChromaDB cleanup failure or application restart. Safely acquires each
        repository lock, deletes its ChromaDB collection idempotently, and completes
        PostgreSQL row deletion only once ChromaDB succeeds.
        """
        v_store = vector_store or get_vector_store()
        res = await session.execute(
            select(Repository.id)
            .where(Repository.status.in_(DELETING_REPOSITORY_STATUSES))
            .order_by(Repository.deletion_requested_at.asc())
        )
        pending_ids = list(res.scalars().all())
        stats = {"completed": 0, "failed": 0, "skipped_busy": 0}

        for repo_id in pending_ids:
            try:
                async with acquire_repository_lock(
                    repo_id,
                    conflict_message="Repository lock held during deletion recovery.",
                ):
                    repo_res = await session.execute(
                        select(Repository).where(Repository.id == repo_id).with_for_update()
                    )
                    repo = repo_res.scalar_one_or_none()
                    if repo is None or repo.status not in DELETING_REPOSITORY_STATUSES:
                        await session.rollback()
                        continue
                    active_run_res = await session.execute(
                        select(AgentRun.id)
                        .where(
                            AgentRun.repository_id == repo_id,
                            AgentRun.status == "running",
                        )
                        .limit(1)
                    )
                    if (
                        has_active_agent_runs_for_repo(repo_id)
                        or active_run_res.scalar_one_or_none() is not None
                    ):
                        await session.rollback()
                        stats["skipped_busy"] += 1
                        continue
                    try:
                        await asyncio.to_thread(v_store.delete_repository_collection, repo_id)
                    except Exception as vec_exc:
                        err_summary = _sanitize_error_message(vec_exc)
                        await session.rollback()
                        refreshed = await session.get(Repository, repo_id)
                        if refreshed is not None:
                            refreshed.status = "delete_failed"
                            refreshed.status_message = (
                                "Deletion cleanup failed during recovery. Retry DELETE /repositories/{id}."
                            )
                            refreshed.embedding_status = "delete_failed"
                            refreshed.embedding_status_message = f"Vector cleanup failed: {err_summary[:300]}"
                            await session.commit()
                        logger.warning(
                            "deletion_recovery_chromadb_failed",
                            repo_id=str(repo_id),
                            error=err_summary,
                        )
                        stats["failed"] += 1
                        continue

                    full_name = repo.full_name
                    await session.delete(repo)
                    await session.commit()
                    stats["completed"] += 1
                    logger.info(
                        "deletion_recovery_completed",
                        repo_id=str(repo_id),
                        full_name=full_name,
                    )
            except RepositoryBusyError:
                stats["skipped_busy"] += 1

        return stats


def to_repository_response(repo: Repository) -> dict:
    """Format a Repository ORM instance into response dict with masked token."""
    raw_token = decrypt_token(repo.encrypted_token) if repo.encrypted_token else None
    return {
        "id": repo.id,
        "owner": repo.owner,
        "name": repo.name,
        "full_name": repo.full_name,
        "url": repo.url,
        "description": repo.description,
        "default_branch": repo.default_branch,
        "is_private": repo.is_private,
        "language": repo.language,
        "stars_count": repo.stars_count,
        "forks_count": repo.forks_count,
        "open_issues_count": repo.open_issues_count,
        "size_kb": repo.size_kb,
        "has_token": bool(repo.encrypted_token),
        "masked_token": mask_token(raw_token) if raw_token else None,
        "status": repo.status,
        "status_message": repo.status_message,
        "embedding_status": repo.embedding_status,
        "embedding_status_message": repo.embedding_status_message,
        "embedded_units_count": repo.embedded_units_count,
        "last_embedded_at": repo.last_embedded_at,
        "deletion_requested_at": repo.deletion_requested_at,
        "last_commit_sha": repo.last_commit_sha,
        "last_commit_message": repo.last_commit_message,
        "total_files": repo.total_files,
        "processed_files": repo.processed_files,
        "created_at": repo.created_at,
        "updated_at": repo.updated_at,
    }
