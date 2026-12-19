"""
RepoMind Integration Tests – Phase 9 Database, Authentication & Cross-User Isolation (PG 16)
===========================================================================================
Verifies end-to-end against isolated PostgreSQL 16 (`repomind_test`):
  1. Reversible Alembic migration 0011 upgrade/downgrade preserving existing NULL user_id rows.
  2. Real registration (bcrypt), login, duplicate conflict (409), invalid/inactive checks, refresh, /me.
  3. Independent connections of the exact same GitHub repository URL by User A vs User B.
  4. Strict IDOR & UUID-substitution isolation across Repositories, CodeUnits, Embeddings,
     Dependency Graphs, RAG Chat/Conversations, Agent Runs, and Comparisons (including 404 before 409).
"""

import os
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import create_engine, text

from app.core.config import settings
from app.models.agent_run import AgentRun
from app.models.comparison import Comparison
from app.models.conversation import Conversation
from app.models.repository import Repository, RepositoryFile
from app.models.user import User
import app.services.repository_service as repo_svc_mod
from app.services.repository_service import RepositoryService
from app.vector_store.chroma_store import ChromaVectorStore
from tests.integration.conftest import TEST_SYNC_URL, test_engine

pytestmark = pytest.mark.integration


@pytest.mark.migration
@pytest.mark.asyncio
async def test_migration_0011_upgrade_downgrade_preserves_legacy_data(db_session):
    """
    Verify 0011 -> downgrade(0010) -> seed legacy NULL-owner rows -> upgrade(0011)
    preserves existing Repository, Conversation, AgentRun, and Comparison records cleanly.
    """
    await db_session.rollback()
    await test_engine.dispose()

    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    alembic_exe = os.path.join(os.path.dirname(sys.executable), "alembic.exe")
    cmd_base = [alembic_exe if os.path.exists(alembic_exe) else "alembic"]
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = TEST_SYNC_URL
    env["DATABASE_URL_SYNC"] = TEST_SYNC_URL

    repo_a_id = str(uuid.uuid4())
    repo_b_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    cmp_id = str(uuid.uuid4())

    sync_eng = create_engine(TEST_SYNC_URL)
    try:
        dn = subprocess.run(
            [*cmd_base, "downgrade", "0010_phase7_comparison"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert dn.returncode == 0, dn.stderr + dn.stdout

        with sync_eng.begin() as conn:
            tables_mid = set(
                conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).scalars().all()
            )
            assert "users" not in tables_mid

            for rid, suffix in ((repo_a_id, "a"), (repo_b_id, "b")):
                conn.execute(
                    text(
                        "INSERT INTO repositories "
                        "(id, owner, name, full_name, url, default_branch, is_private, stars_count, forks_count, "
                        "open_issues_count, size_kb, status, total_files, processed_files, embedding_status, embedded_units_count) "
                        "VALUES (:id, 'legacy', :name, :fn, :url, 'main', false, 0, 0, 0, 0, 'ready', 0, 0, 'ready', 0)"
                    ),
                    {
                        "id": rid,
                        "name": f"repo-{suffix}",
                        "fn": f"legacy/repo-{suffix}-{rid[:6]}",
                        "url": f"https://github.com/legacy/repo-{suffix}-{rid[:6]}",
                    },
                )

            conn.execute(
                text(
                    "INSERT INTO conversations (id, repository_id, title, model_name) "
                    "VALUES (:cid, :rid, 'Legacy Conv', 'qwen2.5:3b')"
                ),
                {"cid": conv_id, "rid": repo_a_id},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, "
                    "grounded, grounding_status, abstained, status, steps_executed, tool_calls_count) "
                    "VALUES (:id, :rid, 'Legacy Q', 'auto', 'security', false, false, false, 'ungrounded', false, 'completed', 2, 0)"
                ),
                {"id": run_id, "rid": repo_a_id},
            )
            conn.execute(
                text(
                    "INSERT INTO comparisons "
                    "(id, repository_a_id, repository_b_id, repository_a_full_name, repository_b_full_name, query, status, "
                    "evidence_available, grounded, grounding_status, abstained) "
                    "VALUES (:id, :ra, :rb, 'legacy/a', 'legacy/b', 'Legacy compare', 'completed', false, false, 'ungrounded', false)"
                ),
                {"id": cmp_id, "ra": repo_a_id, "rb": repo_b_id},
            )

        up = subprocess.run(
            [*cmd_base, "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up.returncode == 0, up.stderr + up.stdout

        with sync_eng.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            assert rev == "0011_phase9_users"
            tables_after = set(
                conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).scalars().all()
            )
            assert "users" in tables_after

            assert conn.execute(
                text("SELECT user_id FROM repositories WHERE id = :id"), {"id": repo_a_id}
            ).scalar() is None
            assert conn.execute(
                text("SELECT user_id FROM conversations WHERE id = :id"), {"id": conv_id}
            ).scalar() is None
            assert conn.execute(
                text("SELECT user_id FROM agent_runs WHERE id = :id"), {"id": run_id}
            ).scalar() is None
            assert conn.execute(
                text("SELECT user_id FROM comparisons WHERE id = :id"), {"id": cmp_id}
            ).scalar() is None
    finally:
        with sync_eng.begin() as conn:
            conn.execute(text("DELETE FROM comparisons WHERE id = :id"), {"id": cmp_id})
            conn.execute(text("DELETE FROM agent_runs WHERE id = :id"), {"id": run_id})
            conn.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conv_id})
            conn.execute(
                text("DELETE FROM repositories WHERE id IN (:a, :b)"),
                {"a": repo_a_id, "b": repo_b_id},
            )
        subprocess.run(
            [*cmd_base, "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        sync_eng.dispose()


@pytest.mark.asyncio
async def test_phase9_auth_lifecycle_and_token_validation_pg(anon_client, db_session):
    """Exercise full register -> 409 duplicate -> login -> /me -> refresh -> invalid checks against PG 16."""
    email = f"Alice.Phase9-{uuid.uuid4().hex[:8]}@Example.COM"
    created_email = email.lower()
    password = "StrongPassword123!"

    try:
        # 1. Public /health accessible unauthenticated
        h = await anon_client.get("/api/v1/health")
        assert h.status_code == 200

        # 2. Protected routes blocked unauthenticated
        assert (await anon_client.get("/api/v1/repositories")).status_code == 401
        assert (await anon_client.get("/api/v1/auth/me")).status_code == 401

        # 3. Register succeeds -> 201 with bcrypt storage and JWT pair
        reg = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Alice Phase9"},
        )
        assert reg.status_code == 201, reg.text
        reg_body = reg.json()
        assert reg_body["token_type"] == "bearer"
        assert reg_body["expires_in"] == settings.access_token_expire_minutes * 60
        assert reg_body["user"]["email"] == created_email
        assert "password" not in reg.text.lower() or "password" not in reg_body["user"]

        # DB row must store bcrypt hash, never plaintext
        db_user = await db_session.get(User, uuid.UUID(reg_body["user"]["id"]))
        assert db_user is not None
        assert db_user.password_hash != password
        assert db_user.password_hash.startswith("$2")

        # 4. Duplicate registration (case-insensitive) -> 409 Conflict
        dup = await anon_client.post(
            "/api/v1/auth/register",
            json={"email": created_email.upper(), "password": password},
        )
        assert dup.status_code == 409

        # 5. Wrong password & unknown email produce identical generic 401 message
        bad_pw = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": created_email, "password": "WrongPassword999!"},
        )
        bad_email = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": f"nobody-{uuid.uuid4().hex[:6]}@example.com", "password": "WrongPassword999!"},
        )
        assert bad_pw.status_code == 401
        assert bad_email.status_code == 401
        assert bad_pw.json()["detail"] == bad_email.json()["detail"]

        # 6. Login succeeds and /auth/me resolves real PG User
        login = await anon_client.post(
            "/api/v1/auth/login",
            json={"email": created_email, "password": password},
        )
        assert login.status_code == 200
        tok = login.json()

        me = await anon_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
        )
        assert me.status_code == 200
        assert me.json()["email"] == created_email

        # 7. Refresh issues fresh access+refresh pair; passing access_token as refresh fails 401
        ref_bad = await anon_client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tok["access_token"]},
        )
        assert ref_bad.status_code == 401

        ref_ok = await anon_client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tok["refresh_token"]},
        )
        assert ref_ok.status_code == 200
        new_tok = ref_ok.json()
        me2 = await anon_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {new_tok['access_token']}"},
        )
        assert me2.status_code == 200

        # 8. Deactivated user denied across login, refresh, and Bearer /me -> 403
        db_user.is_active = False
        await db_session.commit()
        assert (
            await anon_client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {new_tok['access_token']}"},
            )
        ).status_code == 403
        assert (
            await anon_client.post(
                "/api/v1/auth/login",
                json={"email": created_email, "password": password},
            )
        ).status_code == 403
        assert (
            await anon_client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": new_tok["refresh_token"]},
            )
        ).status_code == 403
    finally:
        await db_session.execute(
            text("DELETE FROM users WHERE email = :email"), {"email": created_email}
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_phase9_same_repo_independence_and_full_idor_isolation_pg(
    client, second_user_client, test_user, second_user, db_session, tmp_path, monkeypatch
):
    """
    Verify:
      1. User A and User B can independently connect the exact same GitHub repository URL
         without colliding or sharing tokens.
      2. Cross-user access / UUID substitution across EVERY protected resource returns 404
         (and NEVER leaks 409 busy/deleting/running state or resource listings).
    """
    monkeypatch.setattr(
        repo_svc_mod,
        "ingest_repository_task",
        lambda *args, **kwargs: None,
    )
    from unittest.mock import AsyncMock

    class _MockGH:
        def __init__(self, token=None):
            self.token = token

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get_repository_metadata(self, owner, name):
            return {
                "name": name,
                "owner": owner,
                "full_name": f"{owner}/{name}",
                "description": "Shared upstream repo",
                "default_branch": "main",
                "is_private": False,
                "language": "Python",
                "stars_count": 10,
                "forks_count": 2,
                "open_issues_count": 1,
                "size_kb": 100,
            }

    monkeypatch.setattr(repo_svc_mod, "GitHubClient", _MockGH)
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_p9"), anonymized_telemetry=False)
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    same_slug = f"shared-repo-{uuid.uuid4().hex[:6]}"
    shared_url = f"https://github.com/shared-org/{same_slug}"

    # 1. Both users connect the SAME GitHub URL independently with distinct PATs
    conn_a = await client.post(
        "/api/v1/repositories/connect",
        json={"url": shared_url, "token": "ghp_111111111111111111111111111111111111"},
    )
    conn_b = await second_user_client.post(
        "/api/v1/repositories/connect",
        json={"url": shared_url, "token": "ghp_222222222222222222222222222222222222"},
    )
    assert conn_a.status_code == 201, conn_a.text
    assert conn_b.status_code == 201, conn_b.text
    repo_a_id = uuid.UUID(conn_a.json()["id"])
    repo_b_id = uuid.UUID(conn_b.json()["id"])
    assert repo_a_id != repo_b_id
    assert conn_a.json()["masked_token"] != conn_b.json()["masked_token"]

    # Mark both ready & seed child records owned by User A vs User B
    repo_a = await db_session.get(Repository, repo_a_id)
    repo_b = await db_session.get(Repository, repo_b_id)
    repo_a.status = "deleting"  # Deliberate deleting state to verify 404 precedes 409 for attacker B!
    repo_a.embedding_status = "ready"
    repo_b.status = "ready"
    repo_b.embedding_status = "ready"
    await db_session.flush()

    file_a = RepositoryFile(
        repository_id=repo_a.id,
        path="secret_a.py",
        size_bytes=20,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="SECRET_A = 1\n",
    )
    conv_a = Conversation(
        user_id=test_user.id,
        repository_id=repo_a.id,
        title="User A Confidential Chat",
        model_name="qwen2.5:3b",
    )
    run_a = AgentRun(
        user_id=test_user.id,
        repository_id=repo_a.id,
        query="User A active agent run",
        requested_agent="auto",
        routed_agent="security",
        status="running",  # Active running state -> non-owner B must still see 404, never 409!
    )
    repo_a2 = Repository(
        user_id=test_user.id,
        owner="shared-org",
        name=f"second-{same_slug}",
        full_name=f"shared-org/second-{same_slug}",
        url=f"https://github.com/shared-org/second-{same_slug}",
        status="ready",
        embedding_status="ready",
    )
    db_session.add_all([file_a, conv_a, run_a, repo_a2])
    await db_session.flush()

    cmp_a = Comparison(
        user_id=test_user.id,
        repository_a_id=repo_a.id,
        repository_b_id=repo_a2.id,
        repository_a_full_name=repo_a.full_name,
        repository_b_full_name=repo_a2.full_name,
        query="User A active comparison",
        status="running",  # Active running state -> non-owner B must still see 404, never 409!
    )
    db_session.add(cmp_a)
    await db_session.commit()

    try:
        # Listing is strictly scoped
        list_a = (await client.get("/api/v1/repositories")).json()
        list_b = (await second_user_client.get("/api/v1/repositories")).json()
        assert {r["id"] for r in list_a} == {str(repo_a.id), str(repo_a2.id)}
        assert {r["id"] for r in list_b} == {str(repo_b.id)}

        # User B attempting ANY operation on User A's repo/conversation/run/comparison -> 404 (never 409/200)
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/status")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/tree")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/files/secret_a.py")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/analysis")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/code-units")).status_code == 404
        assert (await second_user_client.post(f"/api/v1/repositories/{repo_a.id}/analyze")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/embeddings")).status_code == 404
        assert (await second_user_client.post(f"/api/v1/repositories/{repo_a.id}/embeddings")).status_code == 404
        assert (await second_user_client.delete(f"/api/v1/repositories/{repo_a.id}/embeddings")).status_code == 404
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_a.id}/dependency-graph")).status_code == 404
        assert (await second_user_client.delete(f"/api/v1/repositories/{repo_a.id}")).status_code == 404

        assert (
            await second_user_client.post(
                "/api/v1/chat/retrieve", json={"repository_id": str(repo_a.id), "query": "test"}
            )
        ).status_code == 404
        assert (
            await second_user_client.post(
                "/api/v1/chat/ask", json={"repository_id": str(repo_a.id), "query": "test"}
            )
        ).status_code == 404
        assert (
            await second_user_client.post(
                "/api/v1/chat/stream", json={"repository_id": str(repo_a.id), "query": "test"}
            )
        ).status_code == 404
        # Cross-user conversation_id inside owned repo B must also fail 404
        assert (
            await second_user_client.post(
                "/api/v1/chat/ask",
                json={"repository_id": str(repo_b.id), "conversation_id": str(conv_a.id), "query": "test"},
            )
        ).status_code == 404
        assert (
            await second_user_client.get(f"/api/v1/chat/conversations?repository_id={repo_a.id}")
        ).json() == []
        assert (await second_user_client.get(f"/api/v1/chat/conversations/{conv_a.id}")).status_code == 404
        assert (await second_user_client.delete(f"/api/v1/chat/conversations/{conv_a.id}")).status_code == 404

        assert (
            await second_user_client.post(
                "/api/v1/agents/run", json={"repository_id": str(repo_a.id), "query": "explain"}
            )
        ).status_code == 404
        assert (
            await second_user_client.post(
                "/api/v1/agents/stream", json={"repository_id": str(repo_a.id), "query": "explain"}
            )
        ).status_code == 404
        # Cross-user conversation_id passed with owned repo B in AgentRun -> 404
        assert (
            await second_user_client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo_b.id), "conversation_id": str(conv_a.id), "query": "explain"},
            )
        ).status_code == 404
        assert (
            await second_user_client.get(f"/api/v1/agents/runs?repository_id={repo_a.id}")
        ).json() == []
        assert (await second_user_client.get(f"/api/v1/agents/runs/{run_a.id}")).status_code == 404
        assert (await second_user_client.delete(f"/api/v1/agents/runs/{run_a.id}")).status_code == 404

        # Cross-user repo in comparison -> 404
        assert (
            await second_user_client.post(
                "/api/v1/comparisons/run",
                json={"repository_a_id": str(repo_b.id), "repository_b_id": str(repo_a.id)},
            )
        ).status_code == 404
        assert (
            await second_user_client.post(
                "/api/v1/comparisons/stream",
                json={"repository_a_id": str(repo_a.id), "repository_b_id": str(repo_b.id)},
            )
        ).status_code == 404
        assert (
            await second_user_client.get(f"/api/v1/comparisons?repository_id={repo_a.id}")
        ).json() == []
        assert (await second_user_client.get(f"/api/v1/comparisons/{cmp_a.id}")).status_code == 404
        assert (await second_user_client.delete(f"/api/v1/comparisons/{cmp_a.id}")).status_code == 404

        # Disconnecting User A's repo succeeds cleanly without affecting User B's copy
        repo_a.status = "ready"
        run_a.status = "completed"
        cmp_a.status = "completed"
        await db_session.commit()

        assert (await client.delete(f"/api/v1/repositories/{repo_a.id}")).status_code == 204
        assert (await second_user_client.get(f"/api/v1/repositories/{repo_b.id}")).status_code == 200
    finally:
        db_session.expunge_all()
        await db_session.execute(
            text("DELETE FROM comparisons WHERE id = :id"), {"id": str(cmp_a.id)}
        )
        await db_session.execute(
            text("DELETE FROM agent_runs WHERE id = :id"), {"id": str(run_a.id)}
        )
        await db_session.execute(
            text("DELETE FROM conversations WHERE id = :id"), {"id": str(conv_a.id)}
        )
        await db_session.commit()
        for rid in (repo_a_id, repo_a2.id, repo_b_id):
            row = await db_session.get(Repository, rid)
            if row is not None:
                await RepositoryService.disconnect_repository(rid, db_session, vector_store=v_store)
        v_store.close()
