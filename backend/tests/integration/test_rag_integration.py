"""
RepoMind Integration Tests – Phase 5 RAG Engine, Remediation & History CRUD
=============================================================================
Exercises the complete Phase 5 RAG pipeline against isolated PostgreSQL
(`repomind_test`), persistent ChromaDB, real Phase 4 CPU embeddings
(`BAAI/bge-small-en-v1.5`), and deterministic ChatOllama test doubles:
  - ORM cascade delete & `SET NULL` on CodeUnit removal
  - End-to-end `/retrieve`, `/ask`, SSE `/stream`, and conversation CRUD
  - Exact line-range citation validation (`cited_in_answer` & `rejected_citations`)
  - Deterministic no-evidence abstention (LLM not invoked, zero PG persistence)
  - Authoritative PG `CodeUnit` ownership (zero-unit, deleted, cross-repo vectors)
  - Bounded SQL history loading on multi-turn long conversations (`LIMIT N`)
"""

from datetime import datetime, timedelta, timezone
import json
import uuid
import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from sqlalchemy import event, func, select

from app.api.v1.endpoints.chat import get_rag_service
from app.core.config import settings
from app.embeddings.embedding_service import EmbeddingService
from app.main import app
from app.models.code_unit import CodeUnit
from app.models.conversation import Conversation, Message, SourceReference
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import get_repository_lock
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.rag_service import ABSTENTION_RESPONSE_TEXT, RagService
from app.vector_store.chroma_store import ChromaVectorStore

pytestmark = pytest.mark.integration


class _RecordingFakeChatModel:
    """Captures exact LangChain messages sent to Ollama and simulates invoke + astream."""

    def __init__(self, canned_answer: str, chunks: list[str] | None = None):
        self.canned_answer = canned_answer
        self.chunks = chunks or [c for c in canned_answer.partition(" ")[0:3]]
        self.seen_calls: list[list] = []

    async def ainvoke(self, messages):
        self.seen_calls.append(messages)
        return AIMessage(
            content=self.canned_answer,
            usage_metadata={"input_tokens": 210, "output_tokens": 35, "total_tokens": 245},
        )

    async def astream(self, messages):
        self.seen_calls.append(messages)
        for idx, tok in enumerate(self.chunks):
            if idx == len(self.chunks) - 1:
                yield AIMessageChunk(
                    content=tok,
                    usage_metadata={"input_tokens": 215, "output_tokens": 40, "total_tokens": 255},
                )
            else:
                yield AIMessageChunk(content=tok)


def _seed_fastapi_like_repo(db_session, *, slug: str, user_id=None):
    unique_slug = f"{slug}-{uuid.uuid4().hex[:6]}"
    repo = Repository(
        user_id=user_id,
        owner="phase5-test",
        name=slug,
        full_name=f"phase5-test/{unique_slug}",
        url=f"https://github.com/phase5-test/{unique_slug}",
        status="ready",
    )
    db_session.add(repo)
    return repo


async def _populate_and_embed_fastapi_sample(
    db_session,
    repo: Repository,
    *,
    emb_svc: EmbeddingService,
    v_store: ChromaVectorStore,
):
    await db_session.flush()
    files = [
        RepositoryFile(
            repository_id=repo.id,
            path="fastapi/dependencies/utils.py",
            size_bytes=520,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "async def solve_dependencies(request, dependant, dependency_cache=None):\n"
                '    """Resolve declared Depends callables recursively and cache values per request."""\n'
                "    values = {}\n"
                "    cache = dependency_cache if dependency_cache is not None else {}\n"
                "    for sub in getattr(dependant, 'dependencies', []):\n"
                "        if sub.use_cache and sub.cache_key in cache:\n"
                "            values[sub.name] = cache[sub.cache_key]\n"
                "        else:\n"
                "            values[sub.name] = sub.call()\n"
                "    return values\n"
            ),
        ),
        RepositoryFile(
            repository_id=repo.id,
            path="fastapi/routing.py",
            size_bytes=420,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "class APIRoute:\n"
                '    """Represents an HTTP endpoint route bound to a callable and Dependant graph."""\n'
                "    def __init__(self, path: str, endpoint):\n"
                "        self.path = path\n"
                "        self.endpoint = endpoint\n"
                "\n"
                "    def get_route_handler(self):\n"
                '        """Build async request handler wrapping dependency resolution and validation."""\n'
                "        return self.endpoint\n"
            ),
        ),
        RepositoryFile(
            repository_id=repo.id,
            path="fastapi/security/oauth2.py",
            size_bytes=360,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "class OAuth2PasswordBearer:\n"
                '    """Extract bearer authorization tokens from incoming HTTP requests."""\n'
                "    def __init__(self, tokenUrl: str):\n"
                "        self.token_url = tokenUrl\n"
            ),
        ),
    ]
    for f in files:
        db_session.add(f)
    await db_session.commit()

    await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
    sync_stats = await VectorIndexingService.sync_repository_embeddings(
        repo=repo,
        db=db_session,
        embedding_service=emb_svc,
        vector_store=v_store,
    )
    assert sync_stats["embedding_status"] == "ready"
    assert sync_stats["vector_count"] >= 3


@pytest.mark.asyncio
async def test_conversation_cascade_and_code_unit_set_null(db_session):
    """Verify PostgreSQL 0005 ORM FK constraints: CodeUnit delete -> SET NULL; Repo delete -> CASCADE."""
    repo = _seed_fastapi_like_repo(db_session, slug="cascade-check")
    await db_session.flush()
    rf = RepositoryFile(
        repository_id=repo.id,
        path="app/core.py",
        size_bytes=64,
        extension=".py",
        is_binary=False,
        is_ignored=False,
        content="def run_job():\n    return True\n",
    )
    db_session.add(rf)
    await db_session.flush()

    cu = CodeUnit(
        repository_id=repo.id,
        file_id=rf.id,
        file_path="app/core.py",
        language="python",
        unit_type="function",
        name="run_job",
        qualified_name="run_job",
        start_line=1,
        end_line=2,
        source_text="def run_job():\n    return True",
        file_hash="abc123",
        embedding_status="embedded",
    )
    db_session.add(cu)
    await db_session.flush()

    conv = Conversation(
        repository_id=repo.id,
        title="How does run_job work?",
        model_name="qwen2.5:3b",
        embedding_model="BAAI/bge-small-en-v1.5",
    )
    db_session.add(conv)
    await db_session.flush()

    msg = Message(conversation_id=conv.id, role="assistant", content="See [app/core.py:1-2].", retrieved_chunks_count=1)
    db_session.add(msg)
    await db_session.flush()

    ref = SourceReference(
        message_id=msg.id,
        repository_id=repo.id,
        code_unit_id=cu.id,
        rank=1,
        file_path="app/core.py",
        language="python",
        unit_type="function",
        symbol_name="run_job",
        start_line=1,
        end_line=2,
        similarity_score=0.95,
        snippet="def run_job():\n    return True",
        cited_in_answer=True,
    )
    db_session.add(ref)
    await db_session.commit()

    conv_id = conv.id
    ref_id = ref.id

    try:
        await db_session.delete(cu)
        await db_session.commit()
        db_session.expunge_all()

        kept_ref = await db_session.get(SourceReference, ref_id)
        assert kept_ref is not None
        assert kept_ref.code_unit_id is None
        assert kept_ref.file_path == "app/core.py"

        repo_row = await db_session.get(Repository, repo.id)
        await db_session.delete(repo_row)
        await db_session.commit()
        db_session.expunge_all()

        assert await db_session.get(Conversation, conv_id) is None
        assert await db_session.get(SourceReference, ref_id) is None
    finally:
        if (leftover := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(leftover)
            await db_session.commit()


@pytest.mark.asyncio
async def test_real_bge_rag_retrieve_ask_stream_and_history_crud(client, db_session, test_user, tmp_path):
    """
    End-to-end Phase 5 API integration against real PostgreSQL (`repomind_test`),
    real `BAAI/bge-small-en-v1.5` embeddings, exact citation validator, and ChromaDB.
    """
    repo = _seed_fastapi_like_repo(db_session, slug="rag-e2e-fastapi", user_id=test_user.id)
    repo_other = _seed_fastapi_like_repo(db_session, slug="rag-e2e-other", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
        batch_size=16,
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_rag"), anonymized_telemetry=False)
    # Note: solve_dependencies in sample spans lines 1-10; also emits bad line range & bogus path to test exact rejection
    fake_llm = _RecordingFakeChatModel(
        canned_answer=(
            "FastAPI resolves dependency injection via `solve_dependencies` in "
            "[fastapi/dependencies/utils.py:1-10], caching per-request values. "
            "Reject wrong line range [fastapi/dependencies/utils.py:1-3] and bogus [invented/missing.py:1-2]."
        ),
        chunks=[
            "FastAPI resolves dependency injection ",
            "via [fastapi/dependencies/utils.py:1-10].",
        ],
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_service = RagService(
        retriever=retriever,
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=fake_llm),
    )

    app.dependency_overrides[get_rag_service] = lambda: rag_service

    try:
        await _populate_and_embed_fastapi_sample(db_session, repo, emb_svc=emb_svc, v_store=v_store)
        await _populate_and_embed_fastapi_sample(db_session, repo_other, emb_svc=emb_svc, v_store=v_store)

        # 1. Semantic retrieval endpoint
        r_ret = await client.post(
            "/api/v1/chat/retrieve",
            json={
                "repository_id": str(repo.id),
                "query": "How does FastAPI handle dependency injection and cache Depends calls?",
                "top_k": 3,
                "language": "python",
            },
        )
        assert r_ret.status_code == 200
        ret_data = r_ret.json()
        assert ret_data["chunks_count"] >= 1
        top_src = ret_data["sources"][0]
        assert top_src["file_path"] == "fastapi/dependencies/utils.py"
        assert top_src["start_line"] == 1
        assert top_src["similarity_score"] > 0.3

        # 2. Synchronous /ask endpoint -> strict exact citations + rejected citation reporting
        r_ask = await client.post(
            "/api/v1/chat/ask",
            json={
                "repository_id": str(repo.id),
                "query": "How does FastAPI handle dependency injection?",
                "top_k": 3,
            },
        )
        assert r_ask.status_code == 200
        ask_data = r_ask.json()
        conv_id = ask_data["conversation_id"]
        assert ask_data["grounded"] is True
        assert ask_data["abstained"] is False
        assert ask_data["validated_citations_count"] == 1
        assert "[fastapi/dependencies/utils.py:1-3]" in ask_data["rejected_citations"]
        assert "[invented/missing.py:1-2]" in ask_data["rejected_citations"]
        assert all("invented/missing.py" not in s["file_path"] for s in ask_data["sources"])
        cited_paths = [s["file_path"] for s in ask_data["sources"] if s["cited_in_answer"]]
        assert cited_paths == ["fastapi/dependencies/utils.py"]

        # 3. Multi-turn follow-up SSE /stream on same conversation_id -> verifies history passed to LLM
        r_stream = await client.post(
            "/api/v1/chat/stream",
            json={
                "repository_id": str(repo.id),
                "conversation_id": conv_id,
                "query": "Where is dependency caching applied inside solve_dependencies?",
                "top_k": 3,
            },
        )
        assert r_stream.status_code == 200
        assert "text/event-stream" in r_stream.headers["content-type"]
        body = r_stream.text
        assert "event: metadata" in body
        assert "event: token" in body
        assert "event: done" in body

        second_call_msgs = fake_llm.seen_calls[-1]
        history_texts = [m.content for m in second_call_msgs[1:-1]]
        assert any("How does FastAPI handle dependency injection?" in t for t in history_texts)
        assert any("solve_dependencies" in t for t in history_texts)

        done_lines = [line[5:].strip() for line in body.split("event: done")[-1].splitlines() if line.startswith("data:")]
        done_payload = json.loads(done_lines[0])
        assert done_payload["conversation_id"] == conv_id
        assert done_payload["grounded"] is True
        assert done_payload["abstained"] is False
        assert done_payload["completion_tokens"] == 40

        # 4. Repo-scoped conversation history isolation: repo_other must return 0 conversations for repo
        assert (await client.get(f"/api/v1/chat/conversations?repository_id={repo_other.id}")).json() == []

        r_list = await client.get(f"/api/v1/chat/conversations?repository_id={repo.id}")
        assert r_list.status_code == 200
        convs = r_list.json()
        assert len(convs) == 1
        assert convs[0]["id"] == conv_id
        assert convs[0]["message_count"] == 4

        r_detail = await client.get(f"/api/v1/chat/conversations/{conv_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant", "user", "assistant"]
        assert len(detail["messages"][1]["sources"]) >= 1

        # 5. Stale CodeUnit pruning: remove fastapi/routing.py CodeUnit -> retriever skips orphan vector!
        routing_units = (
            await db_session.execute(
                select(CodeUnit).where(
                    CodeUnit.repository_id == repo.id,
                    CodeUnit.file_path == "fastapi/routing.py",
                )
            )
        ).scalars().all()
        for u in routing_units:
            await db_session.delete(u)
        await db_session.commit()

        r_ret_after = await client.post(
            "/api/v1/chat/retrieve",
            json={
                "repository_id": str(repo.id),
                "query": "APIRoute get_route_handler",
                "top_k": 5,
            },
        )
        assert r_ret_after.status_code == 200
        returned_paths = {s["file_path"] for s in r_ret_after.json()["sources"]}
        assert "fastapi/routing.py" not in returned_paths

        # 6. Delete conversation cleanly
        r_del_conv = await client.delete(f"/api/v1/chat/conversations/{conv_id}")
        assert r_del_conv.status_code == 204
        assert (await client.get(f"/api/v1/chat/conversations/{conv_id}")).status_code == 404
    finally:
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        for r_id in (repo.id, repo_other.id):
            if (existing := await db_session.get(Repository, r_id)) is not None:
                await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_no_evidence_abstention_stale_vectors_and_ownership_rejection(client, db_session, test_user, tmp_path):
    """
    Blocker 2 + Finding 3 Integration:
      - Similarity threshold filtering out all hits -> abstains deterministically without calling Ollama or persisting.
      - Empty filter (`language='rust'`) on /stream SSE -> emits non-grounded abstention without calling Ollama or persisting.
      - Zero PG CodeUnits + non-zero ChromaDB vectors (all stale) -> rejects metadata-only vectors & abstains.
      - Cross-repository vector ownership mismatch -> rejected unconditionally.
      - When Ollama is DOWN: no-evidence still abstains cleanly (HTTP 200), while valid evidence fails cleanly (HTTP 503).
    """
    repo_a = _seed_fastapi_like_repo(db_session, slug="rag-reconcile-a", user_id=test_user.id)
    repo_b = _seed_fastapi_like_repo(db_session, slug="rag-reconcile-b", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_reconcile"), anonymized_telemetry=False)

    class _DownCountingOllama:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, messages):
            self.calls += 1
            raise httpx.ConnectError("Connection refused")

        async def astream(self, messages):
            self.calls += 1
            raise httpx.ConnectError("Connection refused")
            yield  # pragma: no cover

    down_llm = _DownCountingOllama()
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_service = RagService(
        retriever=retriever,
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=down_llm),
    )
    app.dependency_overrides[get_rag_service] = lambda: rag_service

    try:
        await _populate_and_embed_fastapi_sample(db_session, repo_a, emb_svc=emb_svc, v_store=v_store)
        await _populate_and_embed_fastapi_sample(db_session, repo_b, emb_svc=emb_svc, v_store=v_store)

        # 1. No chunks pass similarity threshold -> abstains cleanly without calling down Ollama!
        r_thresh = await client.post(
            "/api/v1/chat/ask",
            json={
                "repository_id": str(repo_a.id),
                "query": "Explain solve_dependencies",
                "min_similarity": 0.9999,
            },
        )
        assert r_thresh.status_code == 200
        d_thresh = r_thresh.json()
        assert d_thresh["grounded"] is False
        assert d_thresh["abstained"] is True
        assert d_thresh["model_name"] is None
        assert d_thresh["message_id"] is None
        assert d_thresh["conversation_id"] is None
        assert d_thresh["sources"] == []
        assert d_thresh["answer"] == ABSTENTION_RESPONSE_TEXT
        assert down_llm.calls == 0

        # 2. SSE /stream when metadata filter returns zero evidence -> abstains cleanly without calling down Ollama!
        r_sse_empty = await client.post(
            "/api/v1/chat/stream",
            json={
                "repository_id": str(repo_a.id),
                "query": "Explain Rust traits",
                "language": "rust",
            },
        )
        assert r_sse_empty.status_code == 200
        sse_text = r_sse_empty.text
        assert '"abstained": true' in sse_text
        assert '"grounded": false' in sse_text
        assert down_llm.calls == 0

        # Confirm zero ungrounded abstentions persisted to PostgreSQL
        msg_cnt = (
            await db_session.execute(
                select(func.count(Message.id))
                .join(Conversation, Message.conversation_id == Conversation.id)
                .where(Conversation.repository_id == repo_a.id)
            )
        ).scalar()
        assert msg_cnt == 0

        # 3. With real evidence while Ollama is down -> calls Ollama -> HTTP 503 cleanly
        r_down = await client.post(
            "/api/v1/chat/ask",
            json={
                "repository_id": str(repo_a.id),
                "query": "Explain solve_dependencies",
            },
        )
        assert r_down.status_code == 503
        assert down_llm.calls == 1

        # 4. Inject cross-repo vector from repo_b into repo_a's ChromaDB collection AND delete all repo_a PG CodeUnits
        # Zero PG CodeUnits in repo_a + non-zero Chroma vectors -> must NEVER accept Chroma metadata!
        repo_b_unit = (
            await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo_b.id).limit(1))
        ).scalar_one()
        fake_vec = await emb_svc.aembed_query("Explain OAuth2PasswordBearer")
        v_store.upsert_vectors(
            repo_a.id,
            ids=[str(repo_b_unit.id)],
            embeddings=[fake_vec],
            documents=["def poisoned_cross_repo(): pass"],
            metadatas=[
                {
                    "repository_id": str(repo_a.id),  # Even if spoofed in metadata, PG owns repo_b_unit under repo_b!
                    "code_unit_id": str(repo_b_unit.id),
                    "file_id": str(repo_b_unit.file_id),
                    "file_path": "spoofed/cross_repo.py",
                    "language": "python",
                    "unit_type": "function",
                    "name": "poisoned_cross_repo",
                    "qualified_name": "poisoned_cross_repo",
                    "start_line": 1,
                    "end_line": 2,
                    "content_hash": "deadbeef",
                    "embedding_model": settings.embedding_model,
                }
            ],
            embedding_model=settings.embedding_model,
        )

        # Delete ALL CodeUnits from repo_a cleanly in PG while Chroma still has >0 stale + cross-repo vectors
        a_units = (
            await db_session.execute(select(CodeUnit).where(CodeUnit.repository_id == repo_a.id))
        ).scalars().all()
        for u in a_units:
            await db_session.delete(u)
        await db_session.commit()
        assert v_store.count_vectors(repo_a.id) > 0

        r_stale_ret = await client.post(
            "/api/v1/chat/retrieve",
            json={
                "repository_id": str(repo_a.id),
                "query": "Explain solve_dependencies",
                "top_k": 5,
            },
        )
        assert r_stale_ret.status_code == 200
        assert r_stale_ret.json()["chunks_count"] == 0
        assert r_stale_ret.json()["sources"] == []

        prev_calls = down_llm.calls
        r_stale_ask = await client.post(
            "/api/v1/chat/ask",
            json={
                "repository_id": str(repo_a.id),
                "query": "Explain solve_dependencies",
            },
        )
        assert r_stale_ask.status_code == 200
        assert r_stale_ask.json()["abstained"] is True
        assert r_stale_ask.json()["grounded"] is False
        assert down_llm.calls == prev_calls  # LLM was NOT invoked when all vectors were stale/unowned!
    finally:
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        for r_id in (repo_a.id, repo_b.id):
            if (existing := await db_session.get(Repository, r_id)) is not None:
                await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_bounded_sql_history_query_on_long_conversation(client, db_session, test_user, tmp_path):
    """
    Finding 5 Integration:
      Seed 20 historical turns (40 DB Message rows) and assert:
        1. PostgreSQL SQL query fetches `messages ... LIMIT :param` rather than loading all 40 rows.
        2. LLM prompt includes only `rag_max_history_messages` newest turns and respects OLLAMA_NUM_CTX.
    """
    from tests.integration.conftest import test_engine

    repo = _seed_fastapi_like_repo(db_session, slug="rag-bounded-hist", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_hist"), anonymized_telemetry=False)
    fake_llm = _RecordingFakeChatModel(
        canned_answer="See [fastapi/dependencies/utils.py:1-10].",
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_service = RagService(
        retriever=retriever,
        llm_client=OllamaLlmClient(model="qwen2.5:3b", num_ctx=4096, chat_model=fake_llm),
    )
    app.dependency_overrides[get_rag_service] = lambda: rag_service

    executed_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        if "FROM messages" in statement:
            executed_sql.append(statement)

    try:
        await _populate_and_embed_fastapi_sample(db_session, repo, emb_svc=emb_svc, v_store=v_store)

        conv = Conversation(
            user_id=test_user.id,
            repository_id=repo.id,
            title="Long history test",
            model_name="qwen2.5:3b",
            embedding_model="BAAI/bge-small-en-v1.5",
        )
        db_session.add(conv)
        await db_session.flush()
        base_ts = datetime.now(timezone.utc) - timedelta(minutes=60)
        for idx in range(40):
            db_session.add(
                Message(
                    conversation_id=conv.id,
                    role="user" if idx % 2 == 0 else "assistant",
                    content=f"Historical message #{idx}",
                    created_at=base_ts + timedelta(seconds=idx),
                )
            )
        await db_session.commit()

        event.listen(test_engine.sync_engine, "before_cursor_execute", _capture_sql)
        try:
            r_ask = await client.post(
                "/api/v1/chat/ask",
                json={
                    "repository_id": str(repo.id),
                    "conversation_id": str(conv.id),
                    "query": "Explain solve_dependencies",
                },
            )
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", _capture_sql)

        assert r_ask.status_code == 200
        assert len(executed_sql) >= 1
        assert any("LIMIT" in sql.upper() and "ORDER BY" in sql.upper() for sql in executed_sql)

        sent_msgs = fake_llm.seen_calls[-1]
        history_only = [m.content for m in sent_msgs[1:-1]]
        assert len(history_only) <= settings.rag_max_history_messages
        assert any("Historical message #39" in h for h in history_only)
        assert not any("Historical message #0" in h for h in history_only)
    finally:
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
            await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_rag_error_status_mapping_400_404_409_503_504(client, db_session, test_user, tmp_path):
    """Verify HTTP status mapping across missing repos, locks, unembedded state, and Ollama errors."""
    repo = _seed_fastapi_like_repo(db_session, slug="rag-err-map", user_id=test_user.id)
    await db_session.commit()

    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_err"), anonymized_telemetry=False)

    class _DownOllama:
        async def ainvoke(self, messages):
            raise httpx.ConnectError("Connection refused")

    class _TimeoutOllama:
        async def ainvoke(self, messages):
            raise httpx.ReadTimeout("Timed out")

    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_down = RagService(
        retriever=retriever,
        llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_DownOllama()),
    )
    app.dependency_overrides[get_rag_service] = lambda: rag_down

    try:
        r_unemb = await client.post(
            "/api/v1/chat/ask",
            json={"repository_id": str(repo.id), "query": "Explain routing"},
        )
        assert r_unemb.status_code == 400

        r_missing = await client.post(
            "/api/v1/chat/ask",
            json={"repository_id": "00000000-0000-0000-0000-000000000099", "query": "Explain routing"},
        )
        assert r_missing.status_code == 404

        async with get_repository_lock(repo.id):
            r_locked = await client.post(
                "/api/v1/chat/stream",
                json={"repository_id": str(repo.id), "query": "Explain routing"},
            )
            assert r_locked.status_code == 409

        await _populate_and_embed_fastapi_sample(db_session, repo, emb_svc=emb_svc, v_store=v_store)

        r_503 = await client.post(
            "/api/v1/chat/ask",
            json={"repository_id": str(repo.id), "query": "Explain OAuth2PasswordBearer"},
        )
        assert r_503.status_code == 503

        rag_timeout = RagService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_TimeoutOllama()),
        )
        app.dependency_overrides[get_rag_service] = lambda: rag_timeout
        r_504 = await client.post(
            "/api/v1/chat/ask",
            json={"repository_id": str(repo.id), "query": "Explain OAuth2PasswordBearer"},
        )
        assert r_504.status_code == 504

        convs = (
            await db_session.execute(select(Conversation).where(Conversation.repository_id == repo.id))
        ).scalars().all()
        assert convs == []
    finally:
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_rest_and_sse_citation_provenance_budget_exclusion(client, db_session, test_user, tmp_path, monkeypatch):
    """
    Phase 5.1 Provenance Integration:
      - Repository has >= 3 embedded CodeUnits (`solve_dependencies`, `APIRoute`, `OAuth2PasswordBearer`).
      - Tight `rag_max_context_chars` fits ONLY Rank #1 (`solve_dependencies`) inside the prompt while
        top_k=3 returns all 3 retrieved chunks.
      - Fake ChatOllama cites BOTH the prompt-visible Rank #1 AND a retrieved-but-excluded Rank #2/#3 chunk.
      - Proves REST `/ask` AND SSE `/stream` enforce IDENTICAL prompt-only citation provenance:
        prompt-visible chunk -> cited_in_answer=True, included_in_prompt=True;
        retrieved-but-excluded chunk -> cited_in_answer=False, included_in_prompt=False, added to rejected_citations.
    """
    repo = _seed_fastapi_like_repo(db_session, slug="rag-provenance", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5",
        cache_dir=settings.embedding_cache_dir,
        device="cpu",
    )
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_prov"), anonymized_telemetry=False)
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    try:
        await _populate_and_embed_fastapi_sample(db_session, repo, emb_svc=emb_svc, v_store=v_store)

        # First run /retrieve to observe exact retrieved rank 1 and rank 2 coordinates
        rag_probe = RagService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_RecordingFakeChatModel("unused")),
        )
        app.dependency_overrides[get_rag_service] = lambda: rag_probe
        r_ret = await client.post(
            "/api/v1/chat/retrieve",
            json={
                "repository_id": str(repo.id),
                "query": "Explain solve_dependencies Depends dependency_cache",
                "top_k": 3,
            },
        )
        assert r_ret.status_code == 200
        ret_sources = r_ret.json()["sources"]
        assert len(ret_sources) >= 3
        src_included_cited = ret_sources[0]
        src_included_uncited = ret_sources[1]
        src_excluded = ret_sources[2]

        from app.rag.prompts import format_single_source_block
        from app.rag.types import RetrievedChunk

        def _as_chunk(src_dict):
            return RetrievedChunk(
                rank=src_dict["rank"],
                code_unit_id=uuid.UUID(src_dict["code_unit_id"]) if src_dict.get("code_unit_id") else None,
                file_path=src_dict["file_path"],
                language=src_dict.get("language") or "python",
                unit_type=src_dict.get("unit_type") or "function",
                symbol_name=src_dict.get("symbol_name") or "",
                start_line=src_dict["start_line"],
                end_line=src_dict["end_line"],
                similarity_score=src_dict["similarity_score"],
                distance=0.1,
                document=src_dict.get("snippet") or "",
                snippet=src_dict.get("snippet") or "",
            )

        cap_for_two = (
            len(format_single_source_block(_as_chunk(src_included_cited)))
            + 2
            + len(format_single_source_block(_as_chunk(src_included_uncited)))
            + 5
        )
        included_tag = (
            f"[{src_included_cited['file_path']}:{src_included_cited['start_line']}-{src_included_cited['end_line']}]"
        )
        excluded_tag = (
            f"[{src_excluded['file_path']}:{src_excluded['start_line']}-{src_excluded['end_line']}]"
        )

        # Restrict prompt context so ONLY Rank #1 and Rank #2 fit inside `<code_context>`
        monkeypatch.setattr("app.rag.prompts.settings.rag_max_context_chars", cap_for_two)

        fake_llm = _RecordingFakeChatModel(
            canned_answer=f"Allowed {included_tag}. Unseen retrieved {excluded_tag}.",
            chunks=[f"Allowed {included_tag}. ", f"Unseen retrieved {excluded_tag}."],
        )
        rag_svc = RagService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=fake_llm),
        )
        app.dependency_overrides[get_rag_service] = lambda: rag_svc

        r_ask = await client.post(
            "/api/v1/chat/ask",
            json={
                "repository_id": str(repo.id),
                "query": "Explain solve_dependencies Depends dependency_cache",
                "top_k": 3,
            },
        )
        assert r_ask.status_code == 200
        d_ask = r_ask.json()
        assert d_ask["validated_citations_count"] == 1
        assert excluded_tag in d_ask["rejected_citations"]
        assert [(s["included_in_prompt"], s["cited_in_answer"]) for s in d_ask["sources"]] == [
            (True, True),
            (True, False),
            (False, False),
        ]

        # Reopen REST conversation via GET /conversations/{id} & verify persisted PostgreSQL provenance
        r_ask_detail = await client.get(f"/api/v1/chat/conversations/{d_ask['conversation_id']}")
        assert r_ask_detail.status_code == 200
        reopened_rest_sources = r_ask_detail.json()["messages"][1]["sources"]
        assert [(s["included_in_prompt"], s["cited_in_answer"]) for s in reopened_rest_sources] == [
            (True, True),
            (True, False),
            (False, False),
        ]

        r_sse = await client.post(
            "/api/v1/chat/stream",
            json={
                "repository_id": str(repo.id),
                "query": "Explain solve_dependencies Depends dependency_cache",
                "top_k": 3,
            },
        )
        assert r_sse.status_code == 200
        done_lines = [
            line[5:].strip()
            for line in r_sse.text.split("event: done")[-1].splitlines()
            if line.startswith("data:")
        ]
        d_sse = json.loads(done_lines[0])
        assert d_sse["validated_citations_count"] == d_ask["validated_citations_count"]
        assert d_sse["rejected_citations"] == d_ask["rejected_citations"]
        assert [(s["included_in_prompt"], s["cited_in_answer"]) for s in d_sse["sources"]] == [
            (True, True),
            (True, False),
            (False, False),
        ]

        # Reopen SSE conversation via GET /conversations/{id} & verify persisted PostgreSQL provenance
        r_sse_detail = await client.get(f"/api/v1/chat/conversations/{d_sse['conversation_id']}")
        assert r_sse_detail.status_code == 200
        reopened_sse_sources = r_sse_detail.json()["messages"][1]["sources"]
        assert [(s["included_in_prompt"], s["cited_in_answer"]) for s in reopened_sse_sources] == [
            (True, True),
            (True, False),
            (False, False),
        ]
    finally:
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
            await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_migration_0006_conservative_backfill_and_downgrade_roundtrip(db_session):
    """
    Blocker 1 DB Migration Regression:
      1. Downgrade test DB to 0005_phase5_rag_conversations.
      2. Seed legacy pre-0006 turns: single-chunk (`retrieved_chunks_count=1`) vs multi-chunk (`=2`).
      3. Upgrade to 0006_phase5_1_provenance & verify conservative backfill:
         - retrieved_chunks_count=1 -> included_in_prompt IS True
         - retrieved_chunks_count=2 -> included_in_prompt IS None (explicit unknown; never guessed)
      4. Clean up test rows cleanly and keep DB at 0006 head.
    """
    import os
    from pathlib import Path
    import subprocess
    import sys
    from sqlalchemy import create_engine, text
    from tests.integration.conftest import test_engine

    backend_root = Path(__file__).resolve().parents[2]
    sync_test_url = test_engine.url.render_as_string(hide_password=False).replace("+asyncpg", "+psycopg2")
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = sync_test_url

    await db_session.rollback()
    await test_engine.dispose()

    repo_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg_single_id = str(uuid.uuid4())
    msg_multi_id = str(uuid.uuid4())
    ref_single_id = str(uuid.uuid4())
    ref_multi_1_id = str(uuid.uuid4())
    ref_multi_2_id = str(uuid.uuid4())

    sync_eng = create_engine(sync_test_url)
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0005_phase5_rag_conversations"],
            cwd=str(backend_root),
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

        with sync_eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO repositories "
                    "(id, owner, name, full_name, url, default_branch, is_private, stars_count, forks_count, "
                    "open_issues_count, size_kb, status, embedding_status, embedded_units_count, total_files, processed_files) "
                    "VALUES (:id, 'mig-test', 'legacy', :fn, :url, 'main', false, 0, 0, 0, 0, 'ready', 'ready', 0, 0, 0)"
                ),
                {
                    "id": repo_id,
                    "fn": f"mig-test/legacy-{repo_id[:8]}",
                    "url": f"https://github.com/mig-test/{repo_id[:8]}",
                },
            )
            conn.execute(
                text(
                    "INSERT INTO conversations (id, repository_id, title, model_name) "
                    "VALUES (:cid, :rid, 'Legacy Turn', 'qwen2.5:3b')"
                ),
                {"cid": conv_id, "rid": repo_id},
            )
            conn.execute(
                text(
                    "INSERT INTO messages (id, conversation_id, role, content, retrieved_chunks_count) VALUES "
                    "(:m1, :cid, 'assistant', 'Single', 1), "
                    "(:m2, :cid, 'assistant', 'Multi', 2)"
                ),
                {"m1": msg_single_id, "m2": msg_multi_id, "cid": conv_id},
            )
            conn.execute(
                text(
                    "INSERT INTO source_references "
                    "(id, message_id, repository_id, rank, file_path, start_line, end_line, similarity_score, cited_in_answer) VALUES "
                    "(:r1, :m1, :rid, 1, 'a.py', 1, 5, 0.9, true), "
                    "(:r2, :m2, :rid, 1, 'b.py', 1, 5, 0.9, true), "
                    "(:r3, :m2, :rid, 2, 'c.py', 1, 5, 0.8, false)"
                ),
                {
                    "r1": ref_single_id,
                    "r2": ref_multi_1_id,
                    "r3": ref_multi_2_id,
                    "m1": msg_single_id,
                    "m2": msg_multi_id,
                    "rid": repo_id,
                },
            )

        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(backend_root),
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

        with sync_eng.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id::text, included_in_prompt FROM source_references "
                    "WHERE message_id IN (:m1, :m2)"
                ),
                {"m1": msg_single_id, "m2": msg_multi_id},
            ).all()
            by_id = {rid: inc for rid, inc in rows}
            assert by_id[ref_single_id] is True
            assert by_id[ref_multi_1_id] is None
            assert by_id[ref_multi_2_id] is None
    finally:
        with sync_eng.begin() as conn:
            conn.execute(text("DELETE FROM repositories WHERE id = :id"), {"id": repo_id})
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(backend_root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        sync_eng.dispose()
