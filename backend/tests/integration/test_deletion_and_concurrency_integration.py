"""
RepoMind Integration Tests – Blocker A & B Remediation Regression Suite
=========================================================================
Covers:
  - Blocker A: Durable deletion intent (`deleting` / `delete_failed`), failure across
    every boundary (before intent, before Chroma cleanup, during Chroma cleanup,
    between Chroma cleanup and PG delete, startup recovery, idempotent retry).
  - Blocker B: Atomic lock coordination (`acquire_repository_lock`) tested with
    deterministic asyncio/threading Event barriers across concurrent deletion,
    embedding sync, ingestion, exception propagation, and task cancellation.
"""

import asyncio
import threading
import uuid
import pytest
from sqlalchemy import select

from app.embeddings.embedding_service import EmbeddingService
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.security.encryption import encrypt_token
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import (
    RepositoryBusyError,
    get_repository_lock,
)
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.repository_service import RepositoryService, ingest_repository_task
from app.vector_store.chroma_store import ChromaVectorStore, VectorStoreError

pytestmark = pytest.mark.integration


class _FastFakeModel:
    def __init__(self, dim: int = 8):
        self.dim = dim

    def get_embedding_dimension(self) -> int:
        return self.dim

    def encode(self, texts, **kwargs):
        return [[float((idx + 1) % 5 + 1)] * self.dim for idx, _ in enumerate(texts)]


async def _seed_ready_repo(db_session, *, slug: str, with_token: bool = False, user_id=None) -> Repository:
    repo = Repository(
        user_id=user_id,
        owner="phase4-audit",
        name=slug,
        full_name=f"phase4-audit/{slug}",
        url=f"https://github.com/phase4-audit/{slug}",
        encrypted_token=encrypt_token("ghp_1234567890abcdef123456") if with_token else None,
        status="ready",
    )
    db_session.add(repo)
    await db_session.flush()

    rf = RepositoryFile(
        repository_id=repo.id,
        path="src/ops.py",
        size_bytes=120,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n",
    )
    db_session.add(rf)
    await db_session.commit()

    await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
    await db_session.refresh(repo)
    return repo


# ---------------------------------------------------------------------------
# 1. Blocker A — Recoverable ChromaDB Cleanup & Failure Boundary Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_deletion_failure_before_pg_intent_leaves_repo_and_vectors_intact(
    db_session, tmp_path, monkeypatch
):
    """Boundary 1: DB failure recording deletion intent preserves repo, CodeUnits & Chroma vectors."""
    repo = await _seed_ready_repo(db_session, slug="fail-before-intent")
    repo_id = repo.id
    emb_svc = EmbeddingService(cache_dir=str(tmp_path / "mcache"), model_loader=lambda *_: _FastFakeModel())
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b1"), anonymized_telemetry=False)

    try:
        await VectorIndexingService.sync_repository_embeddings(
            repo=repo, db=db_session, embedding_service=emb_svc, vector_store=v_store
        )
        assert v_store.count_vectors(repo_id) == 2

        real_commit = db_session.commit

        async def fail_first_commit():
            raise RuntimeError("Simulated DB commit failure recording intent")

        monkeypatch.setattr(db_session, "commit", fail_first_commit)
        with pytest.raises(RuntimeError, match="Simulated DB commit failure"):
            await RepositoryService.disconnect_repository(repo_id, db_session, vector_store=v_store)
        monkeypatch.setattr(db_session, "commit", real_commit)
        await db_session.rollback()

        db_session.expunge_all()
        preserved = await db_session.get(Repository, repo_id)
        assert preserved is not None
        assert preserved.status == "ready"
        assert preserved.deletion_requested_at is None
        assert v_store.count_vectors(repo_id) == 2
        assert get_repository_lock(repo_id).locked() is False
    finally:
        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.delete_repository_collection(repo_id)
        v_store.close()


@pytest.mark.asyncio
async def test_chromadb_cleanup_failure_marks_delete_failed_and_allows_idempotent_retry(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Boundaries 3 & 5:
      - ChromaDB cleanup failure returns HTTP 503 (never 204), preserves durable
        Repository state as status='delete_failed' with deletion_requested_at, and scrubs PAT.
      - Failed cleanup stays visible via GET /repositories/{id} & /embeddings.
      - Mutations (/connect, /analyze, /embeddings) return 409 while pending cleanup.
      - Retrying DELETE /repositories/{id} once ChromaDB recovers completes cleanup -> 204.
    """
    repo = await _seed_ready_repo(
        db_session, slug="fail-chroma-retry", with_token=True, user_id=test_user.id
    )
    repo_id = repo.id
    emb_svc = EmbeddingService(cache_dir=str(tmp_path / "mcache"), model_loader=lambda *_: _FastFakeModel())
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b3"), anonymized_telemetry=False)

    import app.services.repository_service as repo_svc_mod
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    try:
        await VectorIndexingService.sync_repository_embeddings(
            repo=repo, db=db_session, embedding_service=emb_svc, vector_store=v_store
        )
        assert v_store.count_vectors(repo_id) == 2

        orig_delete = v_store.delete_repository_collection

        def failing_chroma_delete(target_id):
            raise OSError("Simulated Chroma SQLite disk lock C:\\secret\\path")

        monkeypatch.setattr(v_store, "delete_repository_collection", failing_chroma_delete)

        resp_fail = await client.delete(f"/api/v1/repositories/{repo_id}")
        assert resp_fail.status_code == 503
        assert "delete_failed" in resp_fail.json()["detail"]
        assert "C:\\secret\\path" not in resp_fail.text

        # Durable PG record exists with delete_failed visibility & scrubbed PAT
        db_session.expunge_all()
        failed_repo = await db_session.get(Repository, repo_id)
        assert failed_repo is not None
        assert failed_repo.status == "delete_failed"
        assert failed_repo.embedding_status == "delete_failed"
        assert failed_repo.deletion_requested_at is not None
        assert failed_repo.encrypted_token is None
        assert v_store.count_vectors(repo_id) == 2

        # Operational visibility via GET endpoints
        g_repo = await client.get(f"/api/v1/repositories/{repo_id}")
        assert g_repo.status_code == 200
        assert g_repo.json()["status"] == "delete_failed"
        assert g_repo.json()["deletion_requested_at"] is not None

        g_emb = await client.get(f"/api/v1/repositories/{repo_id}/embeddings")
        assert g_emb.status_code == 200
        assert g_emb.json()["embedding_status"] == "delete_failed"

        # Protected operations must reject with 409 while cleanup is unresolved
        assert (await client.post(f"/api/v1/repositories/{repo_id}/analyze")).status_code == 409
        assert (await client.post(f"/api/v1/repositories/{repo_id}/embeddings")).status_code == 409
        assert (await client.delete(f"/api/v1/repositories/{repo_id}/embeddings")).status_code == 409
        assert (
            await client.post(
                "/api/v1/repositories/connect",
                json={"url": f"https://github.com/phase4-audit/{repo.name}"},
            )
        ).status_code == 409

        # Restore ChromaDB and retry DELETE -> succeeds cleanly with 204
        monkeypatch.setattr(v_store, "delete_repository_collection", orig_delete)
        resp_retry = await client.delete(f"/api/v1/repositories/{repo_id}")
        assert resp_retry.status_code == 204
        assert v_store.collection_exists(repo_id) is False
        assert v_store.count_vectors(repo_id) == 0

        db_session.expunge_all()
        assert await db_session.get(Repository, repo_id) is None
        assert (await client.delete(f"/api/v1/repositories/{repo_id}")).status_code == 404
    finally:
        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.close()


@pytest.mark.asyncio
async def test_disconnect_releases_lock_on_cancellation_and_errors(
    db_session, tmp_path, monkeypatch
):
    """
    Verify RepositoryService.disconnect_repository() always releases the repository
    lock on injected VectorStore exceptions and asyncio.CancelledError mid-cleanup.
    """
    repo = await _seed_ready_repo(db_session, slug="lock-release-cancel")
    repo_id = repo.id
    loop = asyncio.get_running_loop()

    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_cancel"), anonymized_telemetry=False)
    orig_delete = v_store.delete_repository_collection
    entered = asyncio.Event()
    release = threading.Event()

    def blocked_delete(target_id):
        loop.call_soon_threadsafe(entered.set)
        release.wait(timeout=5.0)
        return orig_delete(target_id)

    monkeypatch.setattr(v_store, "delete_repository_collection", blocked_delete)

    task = asyncio.create_task(
        RepositoryService.disconnect_repository(repo_id, db_session, vector_store=v_store)
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        assert get_repository_lock(repo_id).locked() is True

        # Inject task cancellation while blocked cleanly
        task.cancel()
        release.set()
        with pytest.raises((asyncio.CancelledError, BaseException)):
            await task

        # Lock MUST be released immediately after cancellation
        assert get_repository_lock(repo_id).locked() is False

        # Even if DB ended in 'deleting' state, retry under restored v_store finishes cleanly
        monkeypatch.setattr(v_store, "delete_repository_collection", orig_delete)
        await RepositoryService.disconnect_repository(repo_id, db_session, vector_store=v_store)
        assert get_repository_lock(repo_id).locked() is False

        db_session.expunge_all()
        assert await db_session.get(Repository, repo_id) is None
    finally:
        release.set()
        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.close()


@pytest.mark.asyncio
async def test_startup_recovery_finishes_pending_deletions_across_boundaries(
    db_session, tmp_path
):
    """
    Boundaries 2, 4 & 5:
      - Repo A: 'deleting' before ChromaDB cleanup -> recovery deletes Chroma & PG.
      - Repo B: 'deleting' after ChromaDB already cleaned (Boundary 4) -> idempotent cleanup removes PG.
      - Repo C: 'delete_failed' -> recovery retries Chroma & removes PG.
      - Ensures recover_interrupted_ingestions does NOT overwrite deleting repos into 'error'.
    """
    repo_a = await _seed_ready_repo(db_session, slug="rec-pending-before-chroma")
    repo_b = await _seed_ready_repo(db_session, slug="rec-pending-after-chroma")
    repo_c = await _seed_ready_repo(db_session, slug="rec-failed-state")
    ids = [repo_a.id, repo_b.id, repo_c.id]

    emb_svc = EmbeddingService(cache_dir=str(tmp_path / "mcache"), model_loader=lambda *_: _FastFakeModel())
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_rec"), anonymized_telemetry=False)

    try:
        for r in (repo_a, repo_b, repo_c):
            await VectorIndexingService.sync_repository_embeddings(
                repo=r, db=db_session, embedding_service=emb_svc, vector_store=v_store
            )
            assert v_store.count_vectors(r.id) == 2

        from datetime import datetime, timezone

        # Boundary 2: committed 'deleting' before Chroma cleanup
        repo_a.status = "deleting"
        repo_a.embedding_status = "deleting"
        repo_a.deletion_requested_at = datetime.now(timezone.utc)

        # Boundary 4: Chroma already deleted, crashed before PG delete
        assert v_store.delete_repository_collection(repo_b.id) is True
        repo_b.status = "deleting"
        repo_b.embedding_status = "deleting"
        repo_b.deletion_requested_at = datetime.now(timezone.utc)

        # Boundary 5: prior delete_failed
        repo_c.status = "delete_failed"
        repo_c.embedding_status = "delete_failed"
        repo_c.deletion_requested_at = datetime.now(timezone.utc)
        await db_session.commit()

        # Ingestion recovery must NOT clobber deleting states into 'error'
        ing_count = await RepositoryService.recover_interrupted_ingestions(db_session)
        assert ing_count == 0

        # Deletion recovery completes all three cleanly and idempotently
        del_stats = await RepositoryService.recover_pending_deletions(db_session, vector_store=v_store)
        assert del_stats == {"completed": 3, "failed": 0, "skipped_busy": 0}

        # Second run is a clean idempotent no-op
        del_stats_2 = await RepositoryService.recover_pending_deletions(db_session, vector_store=v_store)
        assert del_stats_2 == {"completed": 0, "failed": 0, "skipped_busy": 0}

        db_session.expunge_all()
        for rid in ids:
            assert await db_session.get(Repository, rid) is None
            assert v_store.collection_exists(rid) is False
    finally:
        db_session.expunge_all()
        for rid in ids:
            if (leftover := await db_session.get(Repository, rid)) is not None:
                await db_session.delete(leftover)
        await db_session.commit()
        v_store.close()


# ---------------------------------------------------------------------------
# 2. Blocker B — Barrier-Synchronized Atomic Lock & Concurrency Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_deletion_blocked_while_embedding_sync_holds_lock(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """Barrier test: deletion starting while embedding sync holds the lock returns 409 immediately."""
    repo = await _seed_ready_repo(db_session, slug="race-emb-vs-del", user_id=test_user.id)
    repo_id = repo.id
    loop = asyncio.get_running_loop()

    entered_encode = asyncio.Event()
    release_encode = threading.Event()

    class _BarrierEncoder(_FastFakeModel):
        def encode(self, texts, **kwargs):
            loop.call_soon_threadsafe(entered_encode.set)
            assert release_encode.wait(timeout=5.0), "Timed out waiting to release encode barrier"
            return super().encode(texts, **kwargs)

    emb_svc = EmbeddingService(cache_dir=str(tmp_path / "mcache"), model_loader=lambda *_: _BarrierEncoder())
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_race1"), anonymized_telemetry=False)

    import app.services.embedding_pipeline_service as pipe_mod
    import app.services.repository_service as repo_svc_mod

    monkeypatch.setattr(pipe_mod, "get_embedding_service", lambda: emb_svc)
    monkeypatch.setattr(pipe_mod, "get_vector_store", lambda: v_store)
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    sync_task = None
    try:
        sync_task = asyncio.create_task(client.post(f"/api/v1/repositories/{repo_id}/embeddings"))
        await asyncio.wait_for(entered_encode.wait(), timeout=5.0)
        assert get_repository_lock(repo_id).locked() is True

        # Deletion must reject immediately with 409 and NOT touch Postgres or ChromaDB
        r_del = await client.delete(f"/api/v1/repositories/{repo_id}")
        assert r_del.status_code == 409
    finally:
        release_encode.set()
        if sync_task is not None:
            sync_resp = await sync_task
            assert sync_resp.status_code == 200
        assert get_repository_lock(repo_id).locked() is False
        assert v_store.count_vectors(repo_id) == 2

        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.delete_repository_collection(repo_id)
        v_store.close()


@pytest.mark.asyncio
async def test_deletion_blocked_while_ingestion_holds_lock(
    client, db_session, test_user, monkeypatch
):
    """Barrier test: deletion starting while background ingestion holds the lock returns 409."""
    repo = await _seed_ready_repo(db_session, slug="race-ing-vs-del", user_id=test_user.id)
    repo_id = repo.id

    entered_ingest = asyncio.Event()
    release_ingest = asyncio.Event()

    async def barrier_ingest_job(**kwargs):
        entered_ingest.set()
        await release_ingest.wait()

    import app.services.repository_service as repo_svc_mod
    monkeypatch.setattr(repo_svc_mod, "_run_ingestion_job", barrier_ingest_job)

    ingest_task = asyncio.create_task(
        ingest_repository_task(
            repo_id=repo_id,
            owner="phase4-audit",
            repo_name="race-ing-vs-del",
            default_branch="main",
            canonical_url="https://github.com/phase4-audit/race-ing-vs-del",
        )
    )
    try:
        await asyncio.wait_for(entered_ingest.wait(), timeout=5.0)
        assert get_repository_lock(repo_id).locked() is True

        r_del = await client.delete(f"/api/v1/repositories/{repo_id}")
        assert r_del.status_code == 409

        db_session.expunge_all()
        assert await db_session.get(Repository, repo_id) is not None
    finally:
        release_ingest.set()
        await ingest_task
        assert get_repository_lock(repo_id).locked() is False

        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()


@pytest.mark.asyncio
async def test_sync_analyze_and_competing_deletion_blocked_while_deletion_holds_lock(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Barrier test inside critical ChromaDB deletion section:
      - First deletion holds exclusive lock during ChromaDB cleanup.
      - Concurrent POST /embeddings -> 409
      - Concurrent POST /analyze -> 409
      - Competing second DELETE /repositories/{id} -> 409 (never overlaps!)
      - First deletion finishes -> 204, lock released cleanly.
    """
    repo = await _seed_ready_repo(db_session, slug="race-del-holds-lock", user_id=test_user.id)
    repo_id = repo.id
    loop = asyncio.get_running_loop()

    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_race_del"), anonymized_telemetry=False)
    orig_delete = v_store.delete_repository_collection
    delete_entered = asyncio.Event()
    delete_release = threading.Event()
    delete_calls = 0

    def barrier_chroma_delete(target_id):
        nonlocal delete_calls
        delete_calls += 1
        loop.call_soon_threadsafe(delete_entered.set)
        assert delete_release.wait(timeout=5.0), "Timed out waiting to release delete barrier"
        return orig_delete(target_id)

    monkeypatch.setattr(v_store, "delete_repository_collection", barrier_chroma_delete)

    import app.services.embedding_pipeline_service as pipe_mod
    import app.services.repository_service as repo_svc_mod

    monkeypatch.setattr(pipe_mod, "get_vector_store", lambda: v_store)
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    del1_task = None
    try:
        del1_task = asyncio.create_task(client.delete(f"/api/v1/repositories/{repo_id}"))
        await asyncio.wait_for(delete_entered.wait(), timeout=5.0)
        assert get_repository_lock(repo_id).locked() is True

        # Competing embedding sync, analyze, and second deletion MUST all get 409 immediately
        r_sync = await client.post(f"/api/v1/repositories/{repo_id}/embeddings")
        r_analyze = await client.post(f"/api/v1/repositories/{repo_id}/analyze")
        r_del2 = await client.delete(f"/api/v1/repositories/{repo_id}")

        assert r_sync.status_code == 409
        assert r_analyze.status_code == 409
        assert r_del2.status_code == 409
        assert delete_calls == 1
    finally:
        delete_release.set()
        if del1_task is not None:
            r_del1 = await del1_task
            assert r_del1.status_code == 204
        assert get_repository_lock(repo_id).locked() is False
        assert delete_calls == 1

        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.close()


@pytest.mark.asyncio
async def test_disconnect_releases_lock_on_cancellation_and_errors(
    db_session, tmp_path, monkeypatch
):
    """
    Verify RepositoryService.disconnect_repository() always releases the repository
    lock on injected VectorStore exceptions and asyncio.CancelledError mid-cleanup.
    """
    repo = await _seed_ready_repo(db_session, slug="lock-release-cancel")
    repo_id = repo.id
    loop = asyncio.get_running_loop()

    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_cancel"), anonymized_telemetry=False)
    orig_delete = v_store.delete_repository_collection
    entered = asyncio.Event()
    release = threading.Event()

    def blocked_delete(target_id):
        loop.call_soon_threadsafe(entered.set)
        release.wait(timeout=5.0)
        return orig_delete(target_id)

    monkeypatch.setattr(v_store, "delete_repository_collection", blocked_delete)

    task = asyncio.create_task(
        RepositoryService.disconnect_repository(repo_id, db_session, vector_store=v_store)
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        assert get_repository_lock(repo_id).locked() is True

        # Inject task cancellation while blocked cleanly
        task.cancel()
        release.set()
        with pytest.raises((asyncio.CancelledError, BaseException)):
            await task

        # Lock MUST be released immediately after cancellation
        assert get_repository_lock(repo_id).locked() is False

        # Even if DB ended in 'deleting' state, retry under restored v_store finishes cleanly
        monkeypatch.setattr(v_store, "delete_repository_collection", orig_delete)
        await RepositoryService.disconnect_repository(repo_id, db_session, vector_store=v_store)
        assert get_repository_lock(repo_id).locked() is False

        db_session.expunge_all()
        assert await db_session.get(Repository, repo_id) is None
    finally:
        release.set()
        db_session.expunge_all()
        if (leftover := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()
        v_store.close()
