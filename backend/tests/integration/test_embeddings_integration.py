"""
RepoMind Integration Tests – Phase 4 Embeddings, ChromaDB & Incremental Sync
===========================================================================
Tests Phase 3 CodeUnit -> Phase 4 Embedding & Vector DB integration end-to-end
against isolated PostgreSQL (`repomind_test`), persistent local ChromaDB, and
real CPU inference via `BAAI/bge-small-en-v1.5`.
"""

import asyncio
from pathlib import Path
import uuid
import numpy as np
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.embeddings.embedding_service import EmbeddingModelError, EmbeddingService
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import get_repository_lock
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.repository_service import RepositoryService
from app.vector_store.chroma_store import ChromaVectorStore

pytestmark = pytest.mark.integration


class _CountingSemanticModel:
    """
    Lightweight deterministic semantic-keyword encoder used to test incremental sync,
    multi-batch execution, and partial-failure retries while tracking exact encode calls.
    """

    KEYWORDS = ("password", "hash", "database", "connect", "health", "route", "encrypt", "token")

    def __init__(self, dim: int = 16, fail_on_call_number: int | None = None):
        self.dim = dim
        self.fail_on_call_number = fail_on_call_number
        self.call_count = 0
        self.encoded_texts: list[str] = []

    def get_sentence_embedding_dimension(self) -> int:
        return self.dim

    def encode(
        self,
        texts,
        batch_size=32,
        normalize_embeddings=True,
        show_progress_bar=False,
        convert_to_numpy=True,
    ):
        self.call_count += 1
        if self.fail_on_call_number is not None and self.call_count == self.fail_on_call_number:
            raise RuntimeError("Simulated interruption during embedding batch")

        self.encoded_texts.extend(texts)
        rows = []
        for txt in texts:
            lower = txt.lower()
            vec = np.zeros(self.dim, dtype=np.float32)
            for idx, kw in enumerate(self.KEYWORDS):
                if kw in lower:
                    vec[idx] += 3.0
            for ch_i, ch in enumerate(txt.encode("utf-8")):
                vec[len(self.KEYWORDS) + (ch + ch_i) % (self.dim - len(self.KEYWORDS))] += 0.25
            norm = np.linalg.norm(vec)
            if norm > 0 and normalize_embeddings:
                vec = vec / norm
            rows.append(vec)
        return np.array(rows, dtype=np.float32)


async def _create_sample_repo(db_session, *, slug: str, user_id=None) -> tuple[Repository, RepositoryFile, RepositoryFile]:
    repo = Repository(
        user_id=user_id,
        owner="phase4-org",
        name=slug,
        full_name=f"phase4-org/{slug}",
        url=f"https://github.com/phase4-org/{slug}",
        status="ready",
    )
    db_session.add(repo)
    await db_session.flush()

    f_auth = RepositoryFile(
        repository_id=repo.id,
        path="app/auth_utils.py",
        size_bytes=240,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content=(
            "def hash_user_password(raw_password: str) -> str:\n"
            '    """Create salted bcrypt digest for account password storage."""\n'
            "    return f'bcrypt:{raw_password}'\n\n"
            "def verify_user_password(raw_password: str, stored_digest: str) -> bool:\n"
            '    """Verify candidate user password against stored hash."""\n'
            "    return stored_digest == f'bcrypt:{raw_password}'\n"
        ),
    )
    f_db = RepositoryFile(
        repository_id=repo.id,
        path="app/db_pool.py",
        size_bytes=210,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content=(
            "def open_postgres_connection(dsn: str):\n"
            '    """Initialize PostgreSQL asyncpg pool on port 5432."""\n'
            "    return {'dsn': dsn, 'connected': True}\n\n"
            "def check_health_ping() -> dict:\n"
            '    """Simple database readiness ping check."""\n'
            "    return {'status': 'ok'}\n"
        ),
    )
    db_session.add_all([f_auth, f_db])
    await db_session.commit()

    await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
    return repo, f_auth, f_db


# ---------------------------------------------------------------------------
# 1. REAL Local SentenceTransformer (BAAI/bge-small-en-v1.5) End-to-End Test
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_real_bge_small_model_repository_indexing_and_retrieval(db_session, tmp_path):
    """
    Phase 4 Gate Integration Test (NO mocked ML model):
      - Parses Python source files via Phase 3 Tree-sitter into PostgreSQL `code_units`.
      - Loads real `BAAI/bge-small-en-v1.5` locally on CPU into persistent cache.
      - Persists 384-dimensional normalized vectors in persistent ChromaDB.
      - Queries a natural-language phrase and verifies top hit points to exact matching function/file.
    """
    repo, _, _ = await _create_sample_repo(db_session, slug="real-bge-gate")
    chroma_dir = tmp_path / "real_chroma"
    cache_dir = Path(settings.embedding_cache_dir)

    emb_svc = EmbeddingService(
        model_name=settings.embedding_model,
        cache_dir=str(cache_dir),
        device="cpu",
        batch_size=4,
        normalize=True,
    )
    v_store = ChromaVectorStore(persist_dir=str(chroma_dir), anonymized_telemetry=False)

    try:
        sync_res = await VectorIndexingService.sync_repository_embeddings(
            repo=repo,
            db=db_session,
            embedding_service=emb_svc,
            vector_store=v_store,
        )

        assert sync_res["embedding_status"] == "ready"
        assert sync_res["embedding_model"] == "BAAI/bge-small-en-v1.5"
        assert sync_res["eligible_code_units"] == 8  # 4 functions + 4 docstrings
        assert sync_res["newly_embedded_units"] == 8
        assert sync_res["vector_count"] == 8
        assert emb_svc.embedding_dimension == 384

        # Natural-language retrieval verification against ChromaDB
        query_vec = await emb_svc.aembed_query("how do I verify a user password against stored hash?")
        assert len(query_vec) == 384
        hits = v_store.query_similar(repo.id, query_vec, top_k=4)
        assert len(hits) == 4
        top_hit = hits[0]
        assert top_hit["metadata"]["file_path"] == "app/auth_utils.py"
        assert "password" in top_hit["document"].lower()
        assert top_hit["metadata"]["repository_id"] == str(repo.id)
        assert len(top_hit["metadata"]["content_hash"]) == 64

        # Persistence reload check from disk
        v_store.close()
        reloaded = ChromaVectorStore(persist_dir=str(chroma_dir), anonymized_telemetry=False)
        try:
            assert reloaded.count_vectors(repo.id) == 8
            reloaded_hits = reloaded.query_similar(repo.id, query_vec, top_k=2)
            assert reloaded_hits[0]["id"] == top_hit["id"]
        finally:
            reloaded.close()
    finally:
        v_store.delete_repository_collection(repo.id)
        v_store.close()
        emb_svc.unload()
        await db_session.delete(repo)
        await db_session.commit()


# ---------------------------------------------------------------------------
# 2. Incremental Hash Sync: Unchanged / Changed / Deleted / Ignored Units
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_incremental_embedding_unchanged_changed_and_stale_cleanup(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Verifies through live API endpoints (`POST/GET /embeddings`) + PostgreSQL + ChromaDB:
      1. First run embeds all 4 extracted CodeUnits in bounded batches (`batch_size=2`).
      2. Re-running without changes skips model inference completely (`0` encode calls).
      3. Modifying one file & ignoring/removing another updates changed vectors cleanly
         while preserving unchanged units and removing stale ChromaDB vectors.
    """
    repo, f_auth, f_db = await _create_sample_repo(
        db_session, slug="incremental-sync", user_id=test_user.id
    )
    fake_model = _CountingSemanticModel(dim=16)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=str(tmp_path / "mcache"),
        device="cpu",
        batch_size=2,
        model_loader=lambda *_: fake_model,
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_inc"), anonymized_telemetry=False)

    import app.api.v1.endpoints.repositories as repos_ep
    import app.services.embedding_pipeline_service as pipe_mod

    monkeypatch.setattr(pipe_mod, "get_embedding_service", lambda: emb_svc)
    monkeypatch.setattr(pipe_mod, "get_vector_store", lambda: v_store)
    monkeypatch.setattr(repos_ep, "get_vector_store", lambda: v_store, raising=False)

    try:
        # Pass 1: First-time embedding via REST API (8 CodeUnits: 4 functions + 4 docstrings)
        resp1 = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert resp1.status_code == 200
        d1 = resp1.json()
        assert d1["newly_embedded_units"] == 8
        assert d1["reused_unchanged_units"] == 0
        assert d1["vector_count"] == 8
        assert fake_model.call_count == 4  # 8 units / batch_size 2 -> 4 batches

        # Check GET /embeddings status endpoint
        st1 = await client.get(f"/api/v1/repositories/{repo.id}/embeddings")
        assert st1.status_code == 200
        assert st1.json()["embedded_units"] == 8
        assert st1.json()["pending_units"] == 0
        assert st1.json()["vector_count"] == 8

        # Pass 2: Unchanged codebase -> ZERO encode calls!
        fake_model.call_count = 0
        fake_model.encoded_texts.clear()
        resp2 = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert resp2.status_code == 200
        d2 = resp2.json()
        assert d2["newly_embedded_units"] == 0
        assert d2["reused_unchanged_units"] == 8
        assert fake_model.call_count == 0

        # Snapshot original f_db CodeUnit IDs to ensure unchanged units stay untouched
        f_db_units_before = list(
            (await db_session.execute(select(CodeUnit.id).where(CodeUnit.file_id == f_db.id))).scalars().all()
        )
        assert len(f_db_units_before) == 4

        # Modify f_auth (1 function + 1 docstring instead of 2+2 -> tests update & deleted stale vector pruning!)
        f_auth.content = (
            "def rotate_signing_token(secret: str) -> str:\n"
            '    """Rotate API token signing key safely."""\n'
            "    return secret[::-1]\n"
        )
        await db_session.commit()
        analyze_resp = await client.post(f"/api/v1/repositories/{repo.id}/analyze")
        assert analyze_resp.status_code == 200

        fake_model.call_count = 0
        fake_model.encoded_texts.clear()
        resp3 = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert resp3.status_code == 200
        d3 = resp3.json()
        assert d3["total_code_units"] == 6  # 2 new units in auth + 4 unchanged units in db
        assert d3["newly_embedded_units"] == 2
        assert d3["reused_unchanged_units"] == 4
        assert d3["removed_stale_vectors"] == 4  # Old 4 units from f_auth pruned!
        assert d3["vector_count"] == 6
        assert fake_model.call_count == 1
        assert len(fake_model.encoded_texts) == 2
        assert any("rotate_signing_token" in txt for txt in fake_model.encoded_texts)

        # Now mark f_db ignored & re-analyze -> Phase 4 cleans up its 4 vectors too
        f_db.is_ignored = True
        await db_session.commit()
        await client.post(f"/api/v1/repositories/{repo.id}/analyze")

        resp4 = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert resp4.status_code == 200
        d4 = resp4.json()
        assert d4["vector_count"] == 2
        assert d4["removed_stale_vectors"] == 4
    finally:
        v_store.delete_repository_collection(repo.id)
        v_store.close()
        await db_session.delete(repo)
        await db_session.commit()


# ---------------------------------------------------------------------------
# 3. Interrupted Processing, Partial Failure & Restart Recovery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_interrupted_embedding_and_partial_failure_recovery(db_session, tmp_path):
    """
    Tests:
      A. Crash mid-repo on batch 2 after batch 1 succeeded -> batch 1 preserved, retry embeds only batch 2/3.
      B. Crash after ChromaDB upsert before PostgreSQL commit -> retry reconciles PG from ChromaDB cleanly with 0 encode calls.
      C. Startup recovery marks orphaned 'embedding' repositories cleanly as 'error'.
    """
    repo, _, _ = await _create_sample_repo(db_session, slug="interrupted-sync")
    failing_model = _CountingSemanticModel(dim=16, fail_on_call_number=2)
    emb_fail_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=str(tmp_path / "mcache"),
        device="cpu",
        batch_size=2,
        model_loader=lambda *_: failing_model,
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_recover"), anonymized_telemetry=False)

    try:
        # Failure A: 4 units, batch_size=2 -> Batch 1 succeeds, Batch 2 fails!
        with pytest.raises(EmbeddingModelError, match="Simulated interruption"):
            await VectorIndexingService.sync_repository_embeddings(
                repo=repo,
                db=db_session,
                embedding_service=emb_fail_svc,
                vector_store=v_store,
            )

        await db_session.refresh(repo)
        assert repo.embedding_status == "error"
        assert repo.embedded_units_count == 2  # Batch 1 persisted safely!
        assert v_store.count_vectors(repo.id) == 2

        # Retry with healthy model -> only remaining 2 units embedded (Batch 1 reused cleanly!)
        healthy_model = _CountingSemanticModel(dim=16)
        emb_ok_svc = EmbeddingService(
            model_name="BAAI/bge-small-en-v1.5",
            cache_dir=str(tmp_path / "mcache"),
            device="cpu",
            batch_size=2,
            model_loader=lambda *_: healthy_model,
        )
        res_retry = await VectorIndexingService.sync_repository_embeddings(
            repo=repo,
            db=db_session,
            embedding_service=emb_ok_svc,
            vector_store=v_store,
        )
        assert res_retry["embedding_status"] == "ready"
        assert res_retry["newly_embedded_units"] == 6
        assert res_retry["reused_unchanged_units"] == 2
        assert res_retry["vector_count"] == 8
        assert healthy_model.call_count == 3  # 6 units / batch_size 2 -> 3 batches

        # Failure B: Simulate ChromaDB committed while PostgreSQL rolled back to 'pending'
        units = list(
            (await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo.id))).scalars().all()
        )
        for u in units:
            u.embedding_status = "pending"
            u.embedded_hash = None
            u.embedded_model = None
        await db_session.commit()

        healthy_model.call_count = 0
        res_reconcile = await VectorIndexingService.sync_repository_embeddings(
            repo=repo,
            db=db_session,
            embedding_service=emb_ok_svc,
            vector_store=v_store,
        )
        assert res_reconcile["recovered_units"] == 8
        assert res_reconcile["newly_embedded_units"] == 0
        assert healthy_model.call_count == 0

        # Failure C: Startup crash recovery on orphaned 'embedding' status
        repo.embedding_status = "embedding"
        await db_session.commit()
        recovered = await RepositoryService.recover_interrupted_ingestions(db_session)
        assert recovered == 1
        await db_session.refresh(repo)
        assert repo.embedding_status == "error"
    finally:
        v_store.delete_repository_collection(repo.id)
        v_store.close()
        await db_session.delete(repo)
        await db_session.commit()


# ---------------------------------------------------------------------------
# 4. API Guardrails, Concurrency, Collection Deletion & Disconnect Cascade
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_embeddings_api_validation_concurrency_reset_and_disconnect(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Tests:
      - 404 on unknown repo
      - 400 when repository is in invalid 'error' state
      - 409 when lock is held or repo is busy
      - DELETE /embeddings resets PG tracking + deletes Chroma vectors while preserving CodeUnits
      - DELETE /{repo_id} clears Chroma vectors on repository disconnect
    """
    missing_id = uuid.uuid4()
    assert (await client.get(f"/api/v1/repositories/{missing_id}/embeddings")).status_code == 404
    assert (await client.post(f"/api/v1/repositories/{missing_id}/embeddings")).status_code == 404
    assert (await client.delete(f"/api/v1/repositories/{missing_id}/embeddings")).status_code == 404

    repo, _, _ = await _create_sample_repo(db_session, slug="api-guards", user_id=test_user.id)
    repo_id = repo.id
    fake_model = _CountingSemanticModel(dim=16)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=str(tmp_path / "mcache"),
        device="cpu",
        batch_size=8,
        model_loader=lambda *_: fake_model,
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_api"), anonymized_telemetry=False)

    import app.services.embedding_pipeline_service as pipe_mod
    import app.services.repository_service as repo_svc_mod

    monkeypatch.setattr(pipe_mod, "get_embedding_service", lambda: emb_svc)
    monkeypatch.setattr(pipe_mod, "get_vector_store", lambda: v_store)
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    try:
        # Invalid state guard (repo.status == 'error')
        repo.status = "error"
        await db_session.commit()
        r_bad = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert r_bad.status_code == 400

        # Concurrency guard (held repo lock -> 409)
        repo.status = "ready"
        await db_session.commit()
        async with get_repository_lock(repo.id):
            assert (await client.post(f"/api/v1/repositories/{repo.id}/embeddings")).status_code == 409
            assert (await client.delete(f"/api/v1/repositories/{repo.id}/embeddings")).status_code == 409
            assert (await client.delete(f"/api/v1/repositories/{repo.id}")).status_code == 409

        # Successful embedding sync
        r_ok = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert r_ok.status_code == 200
        assert v_store.count_vectors(repo.id) == 8

        # Clear embeddings via DELETE /embeddings -> vectors deleted, CodeUnits preserved!
        r_del_emb = await client.delete(f"/api/v1/repositories/{repo.id}/embeddings")
        assert r_del_emb.status_code == 200
        assert r_del_emb.json()["collection_deleted"] is True
        assert r_del_emb.json()["reset_code_units"] == 8
        assert v_store.count_vectors(repo.id) == 0

        remaining_units = (
            await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo.id))
        ).scalars().all()
        assert len(remaining_units) == 8
        assert all(u.embedding_status == "pending" and u.embedded_hash is None for u in remaining_units)

        # Re-embed then verify concurrent POST /embeddings calls reject/serialize safely without duplicates
        assert (await client.post(f"/api/v1/repositories/{repo.id}/embeddings")).status_code == 200
        assert v_store.count_vectors(repo.id) == 8

        c1, c2 = await asyncio.gather(
            client.post(f"/api/v1/repositories/{repo.id}/embeddings?force=true"),
            client.post(f"/api/v1/repositories/{repo.id}/embeddings?force=true"),
        )
        assert 200 in {c1.status_code, c2.status_code}
        assert {c1.status_code, c2.status_code}.issubset({200, 409})
        assert v_store.count_vectors(repo.id) == 8

        # Switching active EMBEDDING_MODEL (different vector dim) cleanly recreates collection without dim crash
        alt_model = _CountingSemanticModel(dim=24)
        alt_emb_svc = EmbeddingService(
            model_name="alt-model-24d",
            cache_dir=str(tmp_path / "mcache"),
            device="cpu",
            batch_size=8,
            model_loader=lambda *_: alt_model,
        )
        monkeypatch.setattr(pipe_mod, "get_embedding_service", lambda: alt_emb_svc)
        r_switch = await client.post(f"/api/v1/repositories/{repo.id}/embeddings")
        assert r_switch.status_code == 200
        assert r_switch.json()["embedding_model"] == "alt-model-24d"
        assert r_switch.json()["newly_embedded_units"] == 8
        assert v_store.count_vectors(repo.id) == 8

        r_disc = await client.delete(f"/api/v1/repositories/{repo.id}")
        assert r_disc.status_code == 204
        assert v_store.collection_exists(repo.id) is False
        assert v_store.count_vectors(repo.id) == 0
    finally:
        db_session.expunge_all()
        if (existing_repo := await db_session.get(Repository, repo_id)) is not None:
            await db_session.delete(existing_repo)
            await db_session.commit()
        v_store.close()
