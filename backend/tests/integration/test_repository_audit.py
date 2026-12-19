"""
RepoMind Integration Tests – Resilience, Security & Phase 3 Incremental Hashing
=================================================================================
Covers:
  - Duplicate ingestion conflict detection (HTTP 409)
  - Invalid token format rejection (HTTP 400)
  - Startup recovery of interrupted ingestion/parsing jobs
  - Token masking & sanitization in API/error outputs
  - Incremental hash tracking (unchanged skip, changed stale unit cleanup, excluded cleanup)
  - Malformed source file resilience in PostgreSQL pipeline
  - Alembic schema integrity check on repomind_test
"""

import asyncio
import pytest
from sqlalchemy import select, text

from app.code_analysis.hasher import compute_file_hash
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.security.encryption import encrypt_token
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import get_repository_lock
from app.services.repository_service import RepositoryService

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_duplicate_ingestion_rejected_409(client, db_session, test_user):
    """Verify attempting to connect a repo already ingesting/parsing returns HTTP 409."""
    repo = Repository(
        user_id=test_user.id,
        owner="audit-org",
        name="duplicate-test",
        full_name="audit-org/duplicate-test",
        url="https://github.com/audit-org/duplicate-test",
        status="fetching_tree",
        status_message="Indexing in progress...",
    )
    db_session.add(repo)
    await db_session.commit()

    try:
        resp = await client.post(
            "/api/v1/repositories/connect",
            json={"url": "https://github.com/audit-org/duplicate-test"},
        )
        assert resp.status_code == 409
        assert "already in progress" in resp.json()["detail"]
    finally:
        await db_session.delete(repo)
        await db_session.commit()


@pytest.mark.asyncio
async def test_invalid_token_format_rejected_400(client):
    """Verify malformed/injection token format returns HTTP 400."""
    resp = await client.post(
        "/api/v1/repositories/connect",
        json={
            "url": "https://github.com/octocat/Hello-World",
            "token": "invalid token with spaces; rm -rf",
        },
    )
    assert resp.status_code == 400
    assert "Invalid GitHub token format" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_recover_interrupted_ingestions(db_session):
    """Verify server restart recovery marks fetching_tree, fetching_files, and parsing jobs as error."""
    r1 = Repository(
        owner="recover-org", name="stuck-tree", full_name="recover-org/stuck-tree",
        url="https://github.com/recover-org/stuck-tree", status="fetching_tree",
    )
    r2 = Repository(
        owner="recover-org", name="stuck-parsing", full_name="recover-org/stuck-parsing",
        url="https://github.com/recover-org/stuck-parsing", status="parsing",
    )
    r3 = Repository(
        owner="recover-org", name="healthy", full_name="recover-org/healthy",
        url="https://github.com/recover-org/healthy", status="ready",
    )
    db_session.add_all([r1, r2, r3])
    await db_session.commit()

    try:
        count = await RepositoryService.recover_interrupted_ingestions(db_session)
        assert count == 2
        assert (await db_session.get(Repository, r1.id)).status == "error"
        assert (await db_session.get(Repository, r2.id)).status == "error"
        assert (await db_session.get(Repository, r3.id)).status == "ready"
    finally:
        for r in (r1, r2, r3):
            await db_session.delete(r)
        await db_session.commit()


@pytest.mark.asyncio
async def test_token_masking_in_api_response(client, db_session, test_user):
    """Verify stored PATs are encrypted at rest and never exposed in API JSON."""
    raw_token = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    repo = Repository(
        user_id=test_user.id,
        owner="secure-org",
        name="token-mask-test",
        full_name="secure-org/token-mask-test",
        url="https://github.com/secure-org/token-mask-test",
        encrypted_token=encrypt_token(raw_token),
        status="ready",
    )
    db_session.add(repo)
    await db_session.commit()

    try:
        assert repo.encrypted_token != raw_token
        resp = await client.get(f"/api/v1/repositories/{repo.id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_token"] is True
        assert data["masked_token"] == "ghp_****wxyz"
        assert raw_token not in resp.text
    finally:
        await db_session.delete(repo)
        await db_session.commit()


@pytest.mark.asyncio
async def test_incremental_hash_tracking_and_malformed_isolation(db_session):
    """
    Phase 3 Acceptance Tests 13, 14, 15:
      - Unchanged files keep identical CodeUnit IDs & are skipped via hash match.
      - Changed files recompute SHA-256 hash and replace stale CodeUnits cleanly.
      - Files becoming ignored remove all associated stale CodeUnits cleanly.
      - Malformed source files record syntax note without crashing valid siblings.
    """
    repo = Repository(
        owner="hash-org",
        name="incremental-repo",
        full_name="hash-org/incremental-repo",
        url="https://github.com/hash-org/incremental-repo",
        status="parsing",
    )
    db_session.add(repo)
    await db_session.flush()

    f_mod = RepositoryFile(
        repository_id=repo.id,
        path="src/calc.py",
        size_bytes=50,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="def version_one(x):\n    return x + 1\n",
    )
    f_bad = RepositoryFile(
        repository_id=repo.id,
        path="src/broken.py",
        size_bytes=40,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="def invalid_syntax(:\n    pass\n",
    )
    db_session.add_all([f_mod, f_bad])
    await db_session.commit()

    try:
        # Pass 1: Initial parse
        stats1 = await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
        assert stats1["parsed_files"] == 2
        assert stats1["error_files"] == 1  # f_bad recorded syntax warning, did not crash

        units1 = list(
            (await db_session.execute(select(CodeUnit).where(CodeUnit.file_id == f_mod.id))).scalars().all()
        )
        assert len(units1) == 1
        assert units1[0].name == "version_one"
        orig_unit_id = units1[0].id
        assert f_mod.content_hash == compute_file_hash(f_mod.content)

        # Pass 2: Unchanged file must be skipped (reused without re-creating rows)
        stats2 = await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
        assert stats2["reused_unchanged_files"] == 2
        units2 = list(
            (await db_session.execute(select(CodeUnit).where(CodeUnit.file_id == f_mod.id))).scalars().all()
        )
        assert len(units2) == 1 and units2[0].id == orig_unit_id

        # Pass 3: Modify file content -> old stale CodeUnit deleted, new unit persisted with new hash
        f_mod.content = "def version_two(y):\n    return y * 10\n"
        await db_session.commit()

        stats3 = await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
        assert stats3["reused_unchanged_files"] == 1  # f_bad unchanged, f_mod reparsed
        units3 = list(
            (await db_session.execute(select(CodeUnit).where(CodeUnit.file_id == f_mod.id))).scalars().all()
        )
        assert len(units3) == 1
        assert units3[0].name == "version_two"
        assert units3[0].id != orig_unit_id
        assert units3[0].file_hash == compute_file_hash(f_mod.content)
        # Stale version_one must not exist anywhere in repo
        stale = (
            await db_session.execute(
                select(CodeUnit).where(CodeUnit.repository_id == repo.id, CodeUnit.name == "version_one")
            )
        ).scalars().all()
        assert stale == []

        # Pass 4: File becomes ignored -> stale code units removed and parse_status == 'skipped'
        f_mod.is_ignored = True
        await db_session.commit()
        await CodeIntelligenceService.analyze_repository_files(repo.id, db_session)
        await db_session.refresh(f_mod)
        assert f_mod.parse_status == "skipped"
        assert (
            await db_session.execute(select(CodeUnit).where(CodeUnit.file_id == f_mod.id))
        ).scalars().all() == []
    finally:
        await db_session.delete(repo)
        await db_session.commit()


@pytest.mark.migration
@pytest.mark.asyncio
async def test_alembic_schema_and_tables_exist(db_session):
    """Verify Alembic ran migrations on repomind_test and all schema tables & columns through Phase 9 are active."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    expected_head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert expected_head == "0011_phase9_users"
    rev = (await db_session.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    assert rev == expected_head

    tables = (
        await db_session.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
    ).scalars().all()
    assert "users" in tables
    assert "repositories" in tables
    assert "repository_files" in tables
    assert "code_units" in tables
    assert "conversations" in tables
    assert "messages" in tables
    assert "source_references" in tables
    assert "agent_runs" in tables
    assert "agent_step_logs" in tables
    assert "agent_source_references" in tables
    assert "comparisons" in tables
    assert "comparison_source_references" in tables

    repo_cols = set(
        (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'repositories'"
                )
            )
        ).scalars().all()
    )
    assert {"user_id", "embedding_status", "embedded_units_count", "last_embedded_at", "deletion_requested_at"}.issubset(
        repo_cols
    )

    cu_cols = set(
        (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'code_units'"
                )
            )
        ).scalars().all()
    )
    assert {"embedding_status", "embedded_hash", "embedded_model", "embedded_at"}.issubset(cu_cols)

    sr_cols = set(
        (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'source_references'"
                )
            )
        ).scalars().all()
    )
    assert {"cited_in_answer", "included_in_prompt", "similarity_score"}.issubset(sr_cols)


@pytest.mark.asyncio
async def test_analyze_rejected_409_during_ingestion_and_lock(client, db_session, test_user):
    """
    Task 4 Concurrency Regression:
      - POST /analyze returns HTTP 409 when repository status is connected/fetching_tree/fetching_files/parsing.
      - POST /analyze returns HTTP 409 when per-repository lock is held even if DB status is ready.
    """
    repo = Repository(
        user_id=test_user.id,
        owner="conc-org",
        name="busy-repo",
        full_name="conc-org/busy-repo",
        url="https://github.com/conc-org/busy-repo",
        status="fetching_files",
    )
    db_session.add(repo)
    await db_session.commit()

    try:
        for busy_status in ("connected", "fetching_tree", "fetching_files", "parsing"):
            repo.status = busy_status
            await db_session.commit()
            resp = await client.post(f"/api/v1/repositories/{repo.id}/analyze")
            assert resp.status_code == 409
            assert "already in progress" in resp.json()["detail"].lower()

        # When DB status is ready but another coroutine holds the repo lock -> HTTP 409
        repo.status = "ready"
        await db_session.commit()
        async with get_repository_lock(repo.id):
            resp_locked = await client.post(f"/api/v1/repositories/{repo.id}/analyze")
            assert resp_locked.status_code == 409
            assert "already in progress" in resp_locked.json()["detail"].lower()
    finally:
        await db_session.delete(repo)
        await db_session.commit()


@pytest.mark.asyncio
async def test_concurrent_analyze_calls_do_not_duplicate_code_units(client, db_session, test_user):
    """
    Firing concurrent POST /analyze requests on the same repository must serialize/reject
    conflicts cleanly without leaving duplicate CodeUnit records in PostgreSQL.
    """
    repo = Repository(
        user_id=test_user.id,
        owner="conc-org",
        name="parallel-analyze",
        full_name="conc-org/parallel-analyze",
        url="https://github.com/conc-org/parallel-analyze",
        status="ready",
    )
    db_session.add(repo)
    await db_session.flush()

    f = RepositoryFile(
        repository_id=repo.id,
        path="src/mod.py",
        size_bytes=45,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
    )
    db_session.add(f)
    await db_session.commit()

    try:
        r1, r2 = await asyncio.gather(
            client.post(f"/api/v1/repositories/{repo.id}/analyze?force=true"),
            client.post(f"/api/v1/repositories/{repo.id}/analyze?force=true"),
        )
        statuses = {r1.status_code, r2.status_code}
        assert 200 in statuses
        assert statuses.issubset({200, 409})

        units = list(
            (await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo.id))).scalars().all()
        )
        assert sorted(u.name for u in units) == ["alpha", "beta"]
        assert len(units) == 2
    finally:
        await db_session.delete(repo)
        await db_session.commit()


@pytest.mark.migration
@pytest.mark.asyncio
async def test_duplicate_file_paths_constraint_enforced_and_prechecked(db_session, monkeypatch):
    """
    Task 5 #8 Migration Verification:
      1. Verify uq_repository_files_repo_path constraint is active at head.
      2. Downgrade isolated repomind_test DB to 0001, insert duplicate (repository_id, path) rows,
         run Alembic upgrade 0002 and prove it aborts safely with explicit RuntimeError BEFORE
         corrupting schema, then remove duplicates and re-upgrade to head cleanly.
    """
    import uuid
    import psycopg2
    from alembic import command
    from alembic.config import Config
    from tests.integration.conftest import TEST_SYNC_URL, test_engine

    con = await db_session.execute(
        text(
            "SELECT conname FROM pg_constraint "
            "WHERE conname = 'uq_repository_files_repo_path'"
        )
    )
    assert con.scalar() == "uq_repository_files_repo_path"
    await db_session.close()
    await test_engine.dispose()

    monkeypatch.setenv("ALEMBIC_DATABASE_URL", TEST_SYNC_URL)
    cfg = Config("alembic.ini")
    command.downgrade(cfg, "0001_initial_repos")

    repo_id = str(uuid.uuid4())
    conn = psycopg2.connect(TEST_SYNC_URL.replace("postgresql+psycopg2://", "postgresql://"))
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO repositories (
                    id, owner, name, full_name, url, default_branch, is_private,
                    stars_count, forks_count, open_issues_count, size_kb,
                    status, total_files, processed_files
                ) VALUES (%s, 'mig', 'dup', 'mig/dup', 'https://github.com/mig/dup',
                          'main', false, 0, 0, 0, 1, 'connected', 0, 0)
                """,
                (repo_id,),
            )
            for _ in range(2):
                cur.execute(
                    """
                    INSERT INTO repository_files (
                        id, repository_id, path, size_bytes, is_binary, is_ignored
                    ) VALUES (%s, %s, 'dup/file.py', 10, false, false)
                    """,
                    (str(uuid.uuid4()), repo_id),
                )

        with pytest.raises(RuntimeError, match="Migration aborted safely before creating unique constraint"):
            command.upgrade(cfg, "0002_phase3_code_intel")

        with conn.cursor() as cur:
            cur.execute("DELETE FROM repository_files WHERE repository_id = %s", (repo_id,))
            cur.execute("DELETE FROM repositories WHERE id = %s", (repo_id,))
    finally:
        conn.close()
        command.upgrade(cfg, "head")


