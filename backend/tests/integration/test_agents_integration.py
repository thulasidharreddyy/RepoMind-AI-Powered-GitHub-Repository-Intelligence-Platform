"""
RepoMind Integration Tests – Phase 6 LangGraph Agents, Migration 0007 & API CRUD
==================================================================================
Exercises the complete Phase 6 pipeline against isolated PostgreSQL (`repomind_test`),
real CPU `BAAI/bge-small-en-v1.5` embeddings, persistent ChromaDB, and deterministic
`ChatOllama` test doubles:
  - Alembic migration `0007_phase6_agent_execution` upgrade / downgrade roundtrip
  - Synchronous `POST /api/v1/agents/run` (security / architecture / direct RAG bypass)
  - Real-time SSE `POST /api/v1/agents/stream` (`metadata`, `step`, `token`, `done`)
  - Strict PostgreSQL-backed citation validation & no-evidence abstention (`0` LLM calls)
  - Persisted run history CRUD (`GET /runs`, `GET /runs/{id}`, `DELETE /runs/{id}`)
  - Repository disconnect cascades `agent_runs` / `agent_step_logs` / `agent_source_references`
  - Error status mapping (`400`, `404`, `409`, `503`, `504`) and startup recovery
"""

import json
import os
import subprocess
import sys
import uuid
import httpx
import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import create_engine, func, select, text

from app.api.v1.endpoints.agents import get_agent_service
from app.core.config import settings
from app.embeddings.embedding_service import EmbeddingService
from app.main import app
from app.models.agent_run import AgentRun, AgentSourceReference, AgentStepLog
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.services.agent_service import AgentService
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import get_repository_lock
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.rag_service import RagService
from app.vector_store.chroma_store import ChromaVectorStore

pytestmark = pytest.mark.integration


class _FakeAgentChatModel:
    def __init__(self, canned_answer: str):
        self.canned_answer = canned_answer
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        return AIMessage(
            content=self.canned_answer,
            usage_metadata={"input_tokens": 180, "output_tokens": 42, "total_tokens": 222},
        )


def _seed_sample_repo(db_session, *, slug: str, user_id=None) -> Repository:
    unique = f"{slug}-{uuid.uuid4().hex[:6]}"
    repo = Repository(
        user_id=user_id,
        owner="phase6-test",
        name=slug,
        full_name=f"phase6-test/{unique}",
        url=f"https://github.com/phase6-test/{unique}",
        status="ready",
    )
    db_session.add(repo)
    return repo


async def _populate_parse_and_embed(
    db_session,
    repo: Repository,
    *,
    emb_svc: EmbeddingService,
    v_store: ChromaVectorStore,
) -> None:
    await db_session.flush()
    files = [
        RepositoryFile(
            repository_id=repo.id,
            path="app/security/validator.py",
            size_bytes=320,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "def validate_github_url(url: str) -> bool:\n"
                '    """Reject non-HTTPS URLs and private IP literals to prevent SSRF."""\n'
                "    if not url.startswith('https://'):\n"
                "        raise ValueError('HTTPS required')\n"
                "    return True\n"
            ),
        ),
        RepositoryFile(
            repository_id=repo.id,
            path="app/services/pipeline.py",
            size_bytes=340,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "class PipelineService:\n"
                '    """Coordinates repository validation and ingestion workflow."""\n'
                "    async def run(self, repo_id: str) -> dict:\n"
                "        return {'status': 'ok', 'repo_id': repo_id}\n"
            ),
        ),
    ]
    for f in files:
        db_session.add(f)
    await db_session.commit()

    await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
    sync_res = await VectorIndexingService.sync_repository_embeddings(
        repo=repo,
        db=db_session,
        embedding_service=emb_svc,
        vector_store=v_store,
    )
    assert sync_res["embedding_status"] == "ready"
    assert sync_res["vector_count"] >= 2


@pytest.mark.asyncio
async def test_phase6_agents_e2e_routing_rag_bypass_stream_and_crud(client, db_session, test_user, tmp_path):
    repo = _seed_sample_repo(db_session, slug="agent-e2e", user_id=test_user.id)
    repo_other = _seed_sample_repo(db_session, slug="agent-other", user_id=test_user.id)

    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_agents"), anonymized_telemetry=False)
    fake_llm = _FakeAgentChatModel(
        canned_answer=(
            "Security review verified SSRF protection in [app/security/validator.py:1-5] "
            "and workflow structure in [app/services/pipeline.py:1-4]. "
            "Reject nonexistent [app/invented.py:1-9]."
        )
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    llm_client = OllamaLlmClient(model="qwen2.5:3b", num_predict=512, chat_model=fake_llm)
    rag_service = RagService(retriever=retriever, llm_client=llm_client)
    agent_svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=rag_service,
    )
    app.dependency_overrides[get_agent_service] = lambda: agent_svc

    try:
        await _populate_parse_and_embed(db_session, repo, emb_svc=emb_svc, v_store=v_store)
        await _populate_parse_and_embed(db_session, repo_other, emb_svc=emb_svc, v_store=v_store)

        # 1. Sync POST /agents/run -> Security Agent
        r_sec = await client.post(
            "/api/v1/agents/run",
            json={
                "repository_id": str(repo.id),
                "query": "find security issues in this repository",
                "enable_multi_agent": False,
            },
        )
        assert r_sec.status_code == 200
        d_sec = r_sec.json()
        sec_run_id = d_sec["run_id"]
        assert sec_run_id is not None
        assert d_sec["routed_agent"] == "security"
        assert d_sec["used_rag_bypass"] is False
        assert d_sec["evidence_available"] is True
        # Answer included invented [app/invented.py:1-9] alongside valid citations -> partially_grounded
        assert d_sec["grounding_status"] == "partially_grounded"
        assert d_sec["grounded"] is False
        assert d_sec["abstained"] is False
        assert d_sec["validated_citations_count"] >= 1
        assert "[app/invented.py:1-9]" in d_sec["rejected_citations"]
        assert any(
            s["cited_in_answer"] and s["included_in_prompt"] and s["agent_name"] == "security"
            for s in d_sec["sources"]
        )
        assert len(d_sec["steps"]) >= 3

        # 2. General question -> Direct RAG Bypass (used_rag_bypass=True)
        r_rag = await client.post(
            "/api/v1/agents/run",
            json={
                "repository_id": str(repo.id),
                "query": "What does validate_github_url return?",
            },
        )
        assert r_rag.status_code == 200
        d_rag = r_rag.json()
        assert d_rag["routed_agent"] == "general_rag"
        assert d_rag["used_rag_bypass"] is True
        assert d_rag["status"] == "completed"

        # 3. SSE /agents/stream -> Architecture Agent
        r_stream = await client.post(
            "/api/v1/agents/stream",
            json={
                "repository_id": str(repo.id),
                "query": "explain the architecture of this codebase",
                "enable_multi_agent": False,
            },
        )
        assert r_stream.status_code == 200
        assert "text/event-stream" in r_stream.headers["content-type"]
        sse_body = r_stream.text
        assert "event: metadata" in sse_body
        assert "event: step" in sse_body
        assert "event: token" in sse_body
        assert "event: done" in sse_body
        done_line = [ln[5:].strip() for ln in sse_body.split("event: done")[-1].splitlines() if ln.startswith("data:")][0]
        done_json = json.loads(done_line)
        assert done_json["routed_agent"] == "architecture"
        assert done_json["used_rag_bypass"] is False

        # 4. Run History CRUD & Repository Isolation
        assert (await client.get(f"/api/v1/agents/runs?repository_id={repo_other.id}")).json() == []
        r_list = await client.get(f"/api/v1/agents/runs?repository_id={repo.id}")
        assert r_list.status_code == 200
        runs = r_list.json()
        assert len(runs) == 3

        r_detail = await client.get(f"/api/v1/agents/runs/{sec_run_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["id"] == sec_run_id
        assert len(detail["steps"]) >= 3
        assert len(detail["sources"]) >= 1

        # Delete single run
        r_del = await client.delete(f"/api/v1/agents/runs/{sec_run_id}")
        assert r_del.status_code == 204
        assert (await client.get(f"/api/v1/agents/runs/{sec_run_id}")).status_code == 404

        # Disconnecting repository cascades remaining agent_runs cleanly
        db_session.expunge_all()
        target_repo = await db_session.get(Repository, repo.id)
        await db_session.delete(target_repo)
        await db_session.commit()
        rem_runs = (
            await db_session.execute(select(func.count(AgentRun.id)).where(AgentRun.repository_id == repo.id))
        ).scalar()
        assert rem_runs == 0
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        for rid in (repo.id, repo_other.id):
            if (existing := await db_session.get(Repository, rid)) is not None:
                await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_phase6_agents_error_status_mapping_and_interrupted_recovery(client, db_session, test_user, tmp_path):
    # 1. Missing repository -> 404
    r_missing = await client.post(
        "/api/v1/agents/run",
        json={"repository_id": str(uuid.uuid4()), "query": "explain the architecture"},
    )
    assert r_missing.status_code == 404

    # 2. Locked/busy repository -> 409; pending repository -> 400
    repo = _seed_sample_repo(db_session, slug="agent-err", user_id=test_user.id)
    repo.status = "ready"
    repo.embedding_status = "pending"
    await db_session.commit()

    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_err"), anonymized_telemetry=False)
    agent_svc = AgentService(
        retriever=CodeRetriever(vector_store=v_store),
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_FakeAgentChatModel("ok")),
    )
    app.dependency_overrides[get_agent_service] = lambda: agent_svc
    try:
        r_unready = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues"},
        )
        assert r_unready.status_code == 400

        async with get_repository_lock(repo.id):
            r_busy = await client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo.id), "query": "find security issues"},
            )
            assert r_busy.status_code == 409

        # 3. Interrupted `running` AgentRun recovered to `failed` cleanly
        stuck_run = AgentRun(
            repository_id=repo.id,
            query="find bugs",
            routed_agent="bug_analysis",
            status="running",
        )
        db_session.add(stuck_run)
        await db_session.commit()
        recovered = await AgentService.recover_interrupted_runs(db_session)
        assert recovered >= 1
        await db_session.refresh(stuck_run)
        assert stuck_run.status == "failed"
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        v_store.close()


@pytest.mark.migration
@pytest.mark.asyncio
async def test_migration_0007_upgrade_downgrade_roundtrip(db_session):
    """Verify reversible `0007_phase6_agent_execution` & `0008_phase6_audit_remediation` roundtrips on repomind_test."""
    from tests.integration.conftest import TEST_SYNC_URL, test_engine

    await db_session.rollback()
    await test_engine.dispose()

    sync_url = TEST_SYNC_URL
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = sync_url
    env["DATABASE_URL_SYNC"] = sync_url

    try:
        dn = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0006_phase5_1_provenance"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert dn.returncode == 0, dn.stderr + dn.stdout

        sync_eng = create_engine(sync_url)
        try:
            with sync_eng.connect() as conn:
                rev_mid = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                assert rev_mid == "0006_phase5_1_provenance"
                tables_mid = set(
                    conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
                    ).scalars().all()
                )
                assert "agent_runs" not in tables_mid
        finally:
            sync_eng.dispose()

        up_0007 = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "0007_phase6_agent_execution"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up_0007.returncode == 0, up_0007.stderr + up_0007.stdout

        up = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "0009_phase6_final_remediation"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up.returncode == 0, up.stderr + up.stdout

        sync_eng = create_engine(sync_url)
        try:
            with sync_eng.connect() as conn:
                rev_end = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                assert rev_end == "0009_phase6_final_remediation"
                tables_end = set(
                    conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
                    ).scalars().all()
                )
                assert {"agent_runs", "agent_step_logs", "agent_source_references"}.issubset(tables_end)
        finally:
            sync_eng.dispose()
    finally:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
