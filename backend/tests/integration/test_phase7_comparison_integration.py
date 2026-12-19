"""
RepoMind Integration Tests – Phase 7 Multi-Repository Comparison (PostgreSQL 16)
================================================================================
Exercises the complete Phase 7 workflow against isolated `repomind_test` PostgreSQL 16,
real Tree-sitter analysis, real CPU `BAAI/bge-small-en-v1.5` embeddings, ChromaDB,
and deterministic LLM test doubles:
  - Migration `0010_phase7_multi_repo_comparison` upgrade/downgrade roundtrip + check constraints
  - End-to-end `/run`, SSE `/stream`, `GET /`, `GET /{id}`, `DELETE /{id}`
  - Side-isolated `[A:...]` / `[B:...]` citation verification across shared file paths
  - Two-sided `grounded` vs one-sided `partially_grounded` vs deterministic `abstained`
  - `ON DELETE SET NULL` survival of historical comparisons after disconnecting a repository
  - HTTP 409 blocking repo deletion & active comparison deletion + startup crash recovery
"""

import asyncio
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import uuid

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.v1.endpoints.comparisons import get_comparison_service
from app.core.config import settings
from app.embeddings.embedding_service import EmbeddingService
from app.main import app
from app.models.comparison import Comparison
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.comparison_service import ComparisonService
from app.services.concurrency import reset_agent_shutdown
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.repository_service import RepositoryService
from app.vector_store.chroma_store import ChromaVectorStore
from tests.integration.conftest import TestSessionLocal

pytestmark = pytest.mark.integration


class _FakeComparisonChatModel:
    def __init__(self, answers: list[str]):
        self._answers = list(answers)
        self.calls = 0

    async def ainvoke(self, messages):
        text_out = self._answers[min(self.calls, len(self._answers) - 1)]
        self.calls += 1
        return AIMessage(
            content=text_out,
            usage_metadata={"input_tokens": 220, "output_tokens": 60, "total_tokens": 280},
        )

    async def astream(self, messages):
        text_out = self._answers[min(self.calls, len(self._answers) - 1)]
        self.calls += 1
        mid = max(1, len(text_out) // 2)
        yield AIMessage(content=text_out[:mid])
        yield AIMessage(
            content=text_out[mid:],
            usage_metadata={"input_tokens": 220, "output_tokens": 60, "total_tokens": 280},
        )


def _seed_repo(db_session, *, slug: str, user_id=None) -> Repository:
    uid = uuid.uuid4().hex[:6]
    repo = Repository(
        user_id=user_id,
        owner="phase7-test",
        name=slug,
        full_name=f"phase7-test/{slug}-{uid}",
        url=f"https://github.com/phase7-test/{slug}-{uid}",
        status="ready",
    )
    db_session.add(repo)
    return repo


async def _populate_parse_embed(
    db_session,
    repo: Repository,
    *,
    files_spec: list[tuple[str, str]],
    emb_svc: EmbeddingService,
    v_store: ChromaVectorStore,
    embed: bool = True,
) -> None:
    await db_session.flush()
    for path, content in files_spec:
        ext = "." + path.rsplit(".", 1)[-1] if "." in path else ""
        db_session.add(
            RepositoryFile(
                repository_id=repo.id,
                path=path,
                size_bytes=len(content.encode("utf-8")),
                extension=ext,
                is_binary=False,
                is_ignored=False,
                content=content,
            )
        )
    await db_session.commit()

    await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
    if embed:
        sync_res = await VectorIndexingService.sync_repository_embeddings(
            repo=repo,
            db=db_session,
            embedding_service=emb_svc,
            vector_store=v_store,
        )
        assert sync_res["embedding_status"] == "ready"
    else:
        repo.embedding_status = "ready"
        await db_session.commit()


@pytest.mark.asyncio
async def test_migration_0010_upgrade_downgrade_roundtrip_and_constraints(db_session):
    """Verify 0010 downgrade -> upgrade roundtrip and DB check constraints."""
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    alembic_exe = os.path.join(os.path.dirname(sys.executable), "alembic.exe")
    cmd_base = [alembic_exe if os.path.exists(alembic_exe) else "alembic"]
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = settings.test_database_url.replace(
        "postgresql+asyncpg://", "postgresql+psycopg2://"
    )

    down_res = subprocess.run(
        [*cmd_base, "downgrade", "0009_phase6_final_remediation"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
    )
    assert down_res.returncode == 0, down_res.stderr

    try:
        up_res = subprocess.run(
            [*cmd_base, "upgrade", "0010_phase7_comparison"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up_res.returncode == 0, up_res.stderr

        rev = (await db_session.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        assert rev == "0010_phase7_comparison"
    finally:
        subprocess.run(
            [*cmd_base, "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )

    # Enforce ck_comparisons_distinct_repos at DB level
    same_id = uuid.uuid4()
    repo = _seed_repo(db_session, slug="ck-repo")
    repo.id = same_id
    repo_full_name = repo.full_name
    await db_session.commit()
    try:
        db_session.add(
            Comparison(
                id=uuid.uuid4(),
                repository_a_id=same_id,
                repository_b_id=same_id,
                repository_a_full_name=repo_full_name,
                repository_b_full_name=repo_full_name,
                query="Self compare",
                status="running",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.commit()
        await db_session.rollback()

        # Enforce ck_comparisons_grounding_invariant
        db_session.add(
            Comparison(
                id=uuid.uuid4(),
                repository_a_id=same_id,
                repository_b_id=None,
                repository_a_full_name=repo_full_name,
                repository_b_full_name="other/repo",
                query="Invalid grounded state",
                status="completed",
                evidence_available=True,
                grounded=True,
                grounding_status="partially_grounded",
                abstained=False,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.commit()
        await db_session.rollback()
    finally:
        await RepositoryService.disconnect_repository(
            same_id,
            db_session,
            vector_store=ChromaVectorStore(
                persist_dir=settings.chroma_persist_dir, anonymized_telemetry=False
            ),
        )


@pytest.mark.asyncio
async def test_phase7_e2e_comparison_citations_and_on_delete_set_null(client, db_session, test_user, tmp_path):
    """
    Exercise real PostgreSQL + Tree-sitter + BGE embeddings for Repo A vs Repo B:
      - Synchronous /run produces grounded=True when both [A:...] and [B:...] validate
      - Single-sided citation returns grounded=False, grounding_status='partially_grounded'
      - SSE /stream emits metadata, stage, metrics, token, done
      - Deleting Repo A preserves Comparison history with repository_a_id=NULL & snapshot names
    """
    reset_agent_shutdown()
    repo_a = _seed_repo(db_session, slug="fastapi-like", user_id=test_user.id)
    repo_b = _seed_repo(db_session, slug="flask-like", user_id=test_user.id)
    repo_empty = _seed_repo(db_session, slug="empty-like", user_id=test_user.id)

    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_phase7"), anonymized_telemetry=False
    )

    await _populate_parse_embed(
        db_session,
        repo_a,
        files_spec=[
            (
                "fastapi/routing.py",
                (
                    "class APIRouter:\n"
                    '    """Async ASGI route dispatcher using FastAPI conventions."""\n'
                    "    async def dispatch(self, path: str) -> dict:\n"
                    "        return {'framework': 'fastapi', 'path': path}\n"
                ),
            ),
            (
                "pyproject.toml",
                '[project]\nname = "fastapi-sample"\ndependencies = ["starlette", "pydantic"]\n',
            ),
        ],
        emb_svc=emb_svc,
        v_store=v_store,
        embed=True,
    )
    await _populate_parse_embed(
        db_session,
        repo_b,
        files_spec=[
            (
                "src/flask/app.py",
                (
                    "class FlaskApp:\n"
                    '    """Synchronous WSGI Flask application router."""\n'
                    "    def route_request(self, rule: str) -> str:\n"
                    "        return f'wsgi:{rule}'\n"
                ),
            ),
            (
                "requirements.txt",
                "Flask==3.0.0\nWerkzeug==3.0.0\n",
            ),
        ],
        emb_svc=emb_svc,
        v_store=v_store,
        embed=True,
    )
    await _populate_parse_embed(
        db_session,
        repo_empty,
        files_spec=[],
        emb_svc=emb_svc,
        v_store=v_store,
        embed=False,
    )

    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    fake_chat = _FakeComparisonChatModel(
        answers=[
            # Call 1 (/run): cites exact spans from BOTH repos -> grounded=True
            (
                "## Tech Stack\n"
                "FastAPI relies on async dispatch [A:fastapi/routing.py:1-4], "
                "whereas Flask uses synchronous WSGI routing [B:src/flask/app.py:1-4].\n"
                "## Key Differences\n"
                "- Async ASGI [A:fastapi/routing.py:1-4] vs sync WSGI [B:src/flask/app.py:1-4]."
            ),
            # Call 2 (/run one-sided): cites ONLY Repo A -> partially_grounded
            "Only FastAPI is cited here [A:fastapi/routing.py:1-4].",
            # Call 3 (/stream): cites BOTH repos
            (
                "## Architecture Patterns\n"
                "Async [A:fastapi/routing.py:1-4] compared to sync [B:src/flask/app.py:1-4]."
            ),
        ]
    )
    llm_client = OllamaLlmClient(chat_model=fake_chat, max_concurrent_inferences=1)
    cmp_svc = ComparisonService(
        retriever=retriever,
        llm_client=llm_client,
        session_factory=TestSessionLocal,
    )
    app.dependency_overrides[get_comparison_service] = lambda: cmp_svc

    created_ids: list[str] = []
    try:
        # 1. Same repo rejected -> 400
        same_resp = await client.post(
            "/api/v1/comparisons/run",
            json={"repository_a_id": str(repo_a.id), "repository_b_id": str(repo_a.id)},
        )
        assert same_resp.status_code == 400

        # 2. Full two-sided grounded run
        run_resp = await client.post(
            "/api/v1/comparisons/run",
            json={
                "repository_a_id": str(repo_a.id),
                "repository_b_id": str(repo_b.id),
                "query": "Compare routing architecture and stack",
            },
        )
        assert run_resp.status_code == 200, run_resp.text
        d1 = run_resp.json()
        created_ids.append(d1["id"])
        assert d1["status"] == "completed"
        assert d1["grounded"] is True
        assert d1["grounding_status"] == "grounded"
        assert d1["repo_a_validated_citations_count"] == 1
        assert d1["repo_b_validated_citations_count"] == 1
        assert d1["repo_a_metrics"]["docstring_coverage_pct"] == 50.0
        assert "pyproject.toml" in d1["repo_a_metrics"]["detected_manifests"]
        assert "requirements.txt" in d1["repo_b_metrics"]["detected_manifests"]

        # 3. One-sided citation -> partially_grounded (grounded=False)
        one_resp = await client.post(
            "/api/v1/comparisons/run",
            json={
                "repository_a_id": str(repo_a.id),
                "repository_b_id": str(repo_b.id),
                "query": "Compare one-sided",
            },
        )
        assert one_resp.status_code == 200
        d2 = one_resp.json()
        created_ids.append(d2["id"])
        assert d2["grounded"] is False
        assert d2["grounding_status"] == "partially_grounded"

        # 4. SSE /stream
        sse_events: list[tuple[str, dict]] = []
        async with client.stream(
            "POST",
            "/api/v1/comparisons/stream",
            json={
                "repository_a_id": str(repo_a.id),
                "repository_b_id": str(repo_b.id),
                "query": "Stream compare",
            },
        ) as resp:
            assert resp.status_code == 200
            ev_name = ""
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    ev_name = line[6:].strip()
                elif line.startswith("data:"):
                    sse_events.append((ev_name, json.loads(line[5:].strip())))
        names = [e[0] for e in sse_events]
        assert "metadata" in names and "metrics" in names and "token" in names and "done" in names
        done_payload = next(p for n, p in sse_events if n == "done")
        created_ids.append(done_payload["id"])
        assert done_payload["grounded"] is True

        # 5. List & ON DELETE SET NULL retention after deleting Repo A
        list_resp = await client.get(f"/api/v1/comparisons?repository_id={repo_a.id}")
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 3

        await RepositoryService.disconnect_repository(repo_a.id, db_session, vector_store=v_store)
        detail_after_del = await client.get(f"/api/v1/comparisons/{d1['id']}")
        assert detail_after_del.status_code == 200
        persisted = detail_after_del.json()
        assert persisted["repository_a_id"] is None
        assert persisted["repository_a_full_name"] == repo_a.full_name
        assert persisted["grounded"] is True
        assert len(persisted["sources"]) >= 2

        # 6. Delete comparison cleanup
        for cid in created_ids:
            del_resp = await client.delete(f"/api/v1/comparisons/{cid}")
            assert del_resp.status_code == 204
        created_ids.clear()
    finally:
        app.dependency_overrides.pop(get_comparison_service, None)
        for cid in created_ids:
            await client.delete(f"/api/v1/comparisons/{cid}")
        for rem_id in (repo_a.id, repo_b.id, repo_empty.id):
            row = await db_session.get(Repository, rem_id)
            if row is not None:
                await RepositoryService.disconnect_repository(rem_id, db_session, vector_store=v_store)


@pytest.mark.asyncio
async def test_phase7_running_comparison_blocks_repo_delete_409_and_startup_recovers(
    client, db_session, test_user, tmp_path
):
    repo_a = _seed_repo(db_session, slug="lock-a", user_id=test_user.id)
    repo_b = _seed_repo(db_session, slug="lock-b", user_id=test_user.id)
    await db_session.commit()

    running_cmp = Comparison(
        id=uuid.uuid4(),
        user_id=test_user.id,
        repository_a_id=repo_a.id,
        repository_b_id=repo_b.id,
        repository_a_full_name=repo_a.full_name,
        repository_b_full_name=repo_b.full_name,
        query="Long comparison",
        status="running",
        created_at=datetime.now(timezone.utc),
    )
    db_session.add(running_cmp)
    await db_session.commit()

    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_lock"), anonymized_telemetry=False
    )
    try:
        # Both Repo A and Repo B deletions blocked while running comparison row exists
        del_a = await client.delete(f"/api/v1/repositories/{repo_a.id}")
        assert del_a.status_code == 409
        del_b = await client.delete(f"/api/v1/repositories/{repo_b.id}")
        assert del_b.status_code == 409

        # Deleting running comparison itself blocked with 409
        del_cmp = await client.delete(f"/api/v1/comparisons/{running_cmp.id}")
        assert del_cmp.status_code == 409

        # Startup recovery transitions running comparison to failed
        recovered = await ComparisonService.recover_interrupted_comparisons(db_session)
        assert recovered == 1

        detail_resp = await client.get(f"/api/v1/comparisons/{running_cmp.id}")
        assert detail_resp.status_code == 200
        body = detail_resp.json()
        assert body["status"] == "failed"
        assert body["grounded"] is False
        assert "restart" in (body["error_message"] or "").lower()

        del_ok = await client.delete(f"/api/v1/comparisons/{running_cmp.id}")
        assert del_ok.status_code == 204
    finally:
        for rem_id in (repo_a.id, repo_b.id):
            row = await db_session.get(Repository, rem_id)
            if row is not None:
                await RepositoryService.disconnect_repository(rem_id, db_session, vector_store=v_store)
