"""
RepoMind Integration Tests – Phase 6 Independent Audit Remediation (PG 16 + Chroma + FastAPI)
===========================================================================================
Deterministic integration verification against isolated PostgreSQL (`repomind_test`),
CPU `BAAI/bge-small-en-v1.5`, persistent ChromaDB, and FastAPI `AsyncClient`:
  - A1/A2/A4: Per-specialist `AgentSourceReference` persistence, cross-specialist blocking,
              grounding states (`grounded`, `partially_grounded`, `evidence_only`), & findings JSON
  - B1: SSE disconnect cancellation during router, specialist, follow-up tool, aggregation, and DB persistence
  - B2: Active-run deletion protection (`409 Conflict` while running; `204` once terminal)
  - B3: Shared global Ollama semaphore serializing concurrent `/agents/run` and `/chat/ask`
  - B4: Complete-run timeout (`AGENT_TIMEOUT_SECONDS`) across routing, specialist, and persistence (`504` + `timed_out`)
  - B5: Error sanitization hiding SQL/DSN/paths/tokens from REST, SSE, and DB `error_message`
  - Migration 0007 consistency + 0008 backfill & upgrade/downgrade roundtrip
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid

from langchain_core.messages import AIMessage
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError

import app.agents.graph as agent_graph_mod
from app.agents.tools import AgentToolkit
from app.api.v1.endpoints.agents import get_agent_service
from app.api.v1.endpoints.chat import get_rag_service
from app.core.config import settings
from app.embeddings.embedding_service import EmbeddingService
from app.main import app
from app.models.agent_run import AgentRun, AgentSourceReference
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
import app.services.agent_service as agent_service_mod
from app.services.agent_service import (
    AgentService,
    TerminalTransitionConflictError,
    clear_terminal_recovery_state,
    drain_terminal_recovery_tasks,
    get_pending_terminal_recovery_count,
    get_unresolved_terminal_recoveries,
)
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import (
    AgentRunBusyError,
    ApplicationShuttingDownError,
    RepositoryBusyError,
    RepositoryNotFoundError,
    drain_all_agent_tasks,
    drain_lingering_agent_tasks,
    get_active_agent_run_count,
    get_active_repository_readers,
    get_lingering_agent_task_count,
    get_reserved_agent_run_count,
    get_tracked_agent_task_count,
    is_agent_run_active,
    register_active_agent_run,
    reset_agent_shutdown,
    reset_inference_semaphores,
)
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.rag_service import RagService
import app.services.repository_service as repo_svc_mod
from app.services.repository_service import RepositoryService
from app.vector_store.chroma_store import ChromaVectorStore
from tests.integration.conftest import TEST_SYNC_URL, TestSessionLocal, test_engine

pytestmark = pytest.mark.integration


def _make_repo(slug: str, user_id=None) -> Repository:
    uid = f"{slug}-{uuid.uuid4().hex[:6]}"
    return Repository(
        user_id=user_id,
        owner="p6-audit",
        name=slug,
        full_name=f"p6-audit/{uid}",
        url=f"https://github.com/p6-audit/{uid}",
        status="ready",
    )


async def _seed_and_index(db_session, repo: Repository, emb_svc: EmbeddingService, v_store: ChromaVectorStore) -> None:
    db_session.add(repo)
    await db_session.flush()
    files = [
        RepositoryFile(
            repository_id=repo.id,
            path="app/security/validator.py",
            size_bytes=280,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "def validate_url(url: str) -> bool:\n"
                '    """Allow HTTPS URLs only and block private IP ranges."""\n'
                "    return url.startswith('https://')\n"
            ),
        ),
        RepositoryFile(
            repository_id=repo.id,
            path="app/auth/tokens.py",
            size_bytes=260,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "def verify_jwt(token: str) -> bool:\n"
                '    """Decode HMAC token cleanly."""\n'
                "    return bool(token and '.' in token)\n"
            ),
        ),
        RepositoryFile(
            repository_id=repo.id,
            path="app/core/executor.py",
            size_bytes=220,
            extension=".py",
            is_binary=False,
            is_ignored=False,
            content=(
                "import subprocess\n\n"
                "def run_shell_command(user_cmd: str):\n"
                "    return subprocess.run(user_cmd, shell=True, check=True)\n"
            ),
        ),
    ]
    for f in files:
        db_session.add(f)
    await db_session.commit()
    await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
    sync = await VectorIndexingService.sync_repository_embeddings(
        repo=repo, db=db_session, embedding_service=emb_svc, vector_store=v_store
    )
    assert sync["embedding_status"] == "ready"
    await db_session.commit()


@pytest.mark.asyncio
async def test_a1_a2_a4_pg_persistence_and_grounding_states(client, db_session, test_user, tmp_path):
    repo = _make_repo("a124-pg", user_id=test_user.id)
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_a124"), anonymized_telemetry=False)

    class _SequenceChatModel:
        def __init__(self, answers):
            self._answers = list(answers)

        async def ainvoke(self, messages):
            content = self._answers.pop(0) if self._answers else "No citation answer."
            return AIMessage(content=content, usage_metadata={"input_tokens": 100, "output_tokens": 30, "total_tokens": 130})

    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    llm_model = _SequenceChatModel(
        [
            # Run 1: Clean claim + matching sink in app/core/executor.py:3-4 -> grounded=True, evidence_verified=True
            (
                "- [confirmed_defect] run_shell_command executes subprocess.run with shell=True command injection "
                "in [app/core/executor.py:3-4]."
            ),
            # Run 2: Evidence available, 0 citations -> evidence_only, grounded=False
            "URL validation ensures safe schemes without brackets.",
            # Run 3: Mixed: supported shell=True defect + contradictory claim against https-only validator -> partially_grounded
            (
                "- [confirmed_defect] run_shell_command passes user_cmd to subprocess.run(..., shell=True) "
                "in [app/core/executor.py:3-4].\n"
                "- [confirmed_defect] validate_url permits plain http:// connections without https check "
                "in [app/security/validator.py:1-3]."
            ),
        ]
    )
    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=llm_model)
    agent_svc = AgentService(retriever=retriever, llm_client=llm_client, rag_service=RagService(retriever=retriever, llm_client=llm_client))
    app.dependency_overrides[get_agent_service] = lambda: agent_svc

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # 1. Clean grounded run
        r1 = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find shell command injection", "requested_agent": "security"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["grounded"] is True
        assert d1["grounding_status"] == "grounded"
        assert d1["evidence_available"] is True
        assert d1["findings"][0]["category"] == "confirmed_defect"
        assert d1["findings"][0]["evidence_verified"] is True
        assert any(s["agent_name"] == "security" and s["cited_in_answer"] for s in d1["sources"])

        # 2. Evidence available but 0 citations -> MUST NOT report grounded=True
        r2 = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "explain the architecture", "requested_agent": "architecture"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["evidence_available"] is True
        assert d2["grounded"] is False
        assert d2["grounding_status"] == "evidence_only"
        assert "without brackets" in d2["answer"]

        # Detail endpoint preserves A1/A2/A4 fields in PostgreSQL
        det2 = (await client.get(f"/api/v1/agents/runs/{d2['run_id']}")).json()
        assert det2["grounding_status"] == "evidence_only"
        assert det2["evidence_available"] is True
        assert det2["grounded"] is False

        # 3. Partial grounding + uncited confirmed_defect downgrade -> potential_issue
        r3 = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["grounded"] is False
        assert d3["grounding_status"] == "partially_grounded"
        cats = [f["category"] for f in d3["findings"]]
        assert cats == ["confirmed_defect", "potential_issue"]
        assert d3["findings"][1]["evidence_verified"] is False
        assert d3["findings"][1]["uncertainty_note"] is not None
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_b1_sse_disconnect_cancels_cleanly_at_all_five_stages(db_session, tmp_path):
    """
    Exercise client disconnect cancellation at:
      (1) router, (2) specialist, (3) follow-up tool, (4) aggregation, (5) DB persistence.
    Verifies zero orphaned `running` records, task completion, and semaphore release.
    """
    reset_inference_semaphores()
    repo = _make_repo("b1-cancel")
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b1"), anonymized_telemetry=False)
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        async def _run_cancel_scenario(stage: str) -> None:
            disconnect_flag = False
            entered = asyncio.Event()
            never_finish = asyncio.Event()

            async def _is_disconnected() -> bool:
                return disconnect_flag

            class _StageChatModel:
                def __init__(self):
                    self.call_idx = 0

                async def ainvoke(self, messages):
                    self.call_idx += 1
                    sys_txt = str(messages[0].content)
                    if stage == "router" and "Request Router" in sys_txt:
                        entered.set()
                        await never_finish.wait()
                    if stage == "specialist" and "Request Router" not in sys_txt:
                        entered.set()
                        await never_finish.wait()
                    if stage == "followup" and self.call_idx == 1:
                        return AIMessage(content="Need auth file. NEED_FILE: app/auth/tokens.py:1-3")
                    return AIMessage(content="Verified [app/security/validator.py:1-3].")

            llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_StageChatModel())
            svc = AgentService(
                retriever=retriever,
                llm_client=llm_client,
                rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
                session_factory=TestSessionLocal,
            )

            orig_persist = svc._persist_completed_run
            orig_get_file = None
            orig_agg = None

            if stage == "followup":
                orig_get_file = AgentToolkit.get_file_content

                async def _slow_get_file(self_tk, **kwargs):
                    entered.set()
                    await never_finish.wait()
                    return await orig_get_file(self_tk, **kwargs)

                AgentToolkit.get_file_content = _slow_get_file  # type: ignore[method-assign]
            elif stage == "aggregation":
                orig_agg = agent_graph_mod.aggregate_specialist_findings_detailed

                def _agg_with_disconnect_hook(**kwargs):
                    disconnect_flag_box[0] = True
                    entered.set()
                    return orig_agg(**kwargs)

                disconnect_flag_box = [False]
                agent_graph_mod.aggregate_specialist_findings_detailed = _agg_with_disconnect_hook  # type: ignore[assignment]

                async def _paused_persist_during_agg(**kwargs):
                    await asyncio.sleep(0.15)
                    return await orig_persist(**kwargs)

                svc._persist_completed_run = _paused_persist_during_agg  # type: ignore[method-assign]
            elif stage == "persist":
                async def _slow_persist(**kwargs):
                    entered.set()
                    await never_finish.wait()
                    return await orig_persist(**kwargs)

                svc._persist_completed_run = _slow_persist  # type: ignore[method-assign]

            query_txt = "evaluate the entire repository overall" if stage == "router" else "find security issues"
            req_agent = "auto" if stage == "router" else "security"

            async with TestSessionLocal() as req_db:
                prepared = await svc.prepare_stream(
                    repo_id=repo.id,
                    query=query_txt,
                    db=req_db,
                    requested_agent=req_agent,
                )

            seen_events = []

            async def _is_disconnected_agg() -> bool:
                return disconnect_flag_box[0] if stage == "aggregation" else disconnect_flag

            async def _consume():
                nonlocal disconnect_flag
                gen = svc.iter_sse_events(prepared, is_disconnected=_is_disconnected_agg)
                try:
                    async for frame in gen:
                        seen_events.append(frame)
                finally:
                    await gen.aclose()

            consumer = asyncio.create_task(_consume())
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            disconnect_flag = True

            try:
                await asyncio.wait_for(consumer, timeout=6.0)
            finally:
                if orig_get_file is not None:
                    AgentToolkit.get_file_content = orig_get_file  # type: ignore[method-assign]
                if orig_agg is not None:
                    agent_graph_mod.aggregate_specialist_findings_detailed = orig_agg  # type: ignore[assignment]

            async with TestSessionLocal() as check_db:
                latest = (
                    await check_db.execute(
                        select(AgentRun)
                        .where(AgentRun.repository_id == repo.id)
                        .order_by(AgentRun.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one()
                assert latest.status == "cancelled", f"Stage {stage} left status={latest.status}"
                assert not is_agent_run_active(latest.id)
                running_cnt = (
                    await check_db.execute(
                        select(func.count(AgentRun.id)).where(
                            AgentRun.repository_id == repo.id, AgentRun.status == "running"
                        )
                    )
                ).scalar()
                assert running_cnt == 0

        for st in ("router", "specialist", "followup", "aggregation", "persist"):
            await _run_cancel_scenario(st)
            assert get_active_repository_readers(repo.id) == 0
            assert get_active_agent_run_count() == 0
    finally:
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_b4_early_lifecycle_cancellation_timeouts_and_races(client, db_session, test_user, tmp_path, monkeypatch):
    """
    Verify unified B1/B4 run lifecycle, atomic terminal locking, and zero leaked tasks/running rows:
      1. Client disconnect BEFORE run creation -> zero AgentRun rows persisted.
      2. Cancellation DURING init_db commit -> fallback transitions to cancelled safely.
      3. Client disconnect immediately AFTER init_db commit before background graph spawn.
      4. Sync `/agents/run` timeout DURING initial AgentRun commit -> 504 + zero orphaned running rows.
      5. Concurrent timeout + disconnect -> single terminal state, zero duplicates.
      6. Concurrent cancellation fallback vs completion commit -> single terminal outcome wins (`FOR UPDATE`).
    """
    reset_inference_semaphores()
    repo = _make_repo("b14-early", user_id=test_user.id)
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b14"), anonymized_telemetry=False)
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    class _SimpleModel:
        async def ainvoke(self, messages):
            return AIMessage(
                content=(
                    "- [confirmed_defect] run_shell_command uses shell=True in [app/core/executor.py:3-4]."
                )
            )

    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_SimpleModel())

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        svc = AgentService(
            retriever=retriever,
            llm_client=llm_client,
            rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
            session_factory=TestSessionLocal,
        )

        # 1. Disconnect BEFORE run creation -> zero AgentRun rows created
        async with TestSessionLocal() as req_db:
            prep_before = await svc.prepare_stream(repo_id=repo.id, query="find security bugs", db=req_db, requested_agent="security")

        frames_before = []
        async for frame in svc.iter_sse_events(prep_before, is_disconnected=lambda: asyncio.sleep(0, result=True)):
            frames_before.append(frame)
        assert frames_before == []
        async with TestSessionLocal() as chk:
            cnt = (await chk.execute(select(func.count(AgentRun.id)).where(AgentRun.repository_id == repo.id))).scalar()
            assert cnt == 0

        # 2. Cancel consumer coroutine DURING initial commit (after commit SQL succeeds or stalls)
        commit_entered = asyncio.Event()
        release_commit = asyncio.Event()

        def _session_with_slow_first_commit():
            base_ctx = TestSessionLocal()
            first = [True]

            class _WrappedSessionCtx:
                async def __aenter__(self_ctx):
                    sess = await base_ctx.__aenter__()
                    orig_commit = sess.commit

                    async def _delayed_commit():
                        if first[0]:
                            first[0] = False
                            await orig_commit()
                            commit_entered.set()
                            await release_commit.wait()
                            return
                        return await orig_commit()

                    sess.commit = _delayed_commit  # type: ignore[method-assign]
                    return sess

                async def __aexit__(self_ctx, exc_type, exc, tb):
                    return await base_ctx.__aexit__(exc_type, exc, tb)

            return _WrappedSessionCtx()

        svc_commit_cancel = AgentService(
            retriever=retriever,
            llm_client=llm_client,
            rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
            session_factory=_session_with_slow_first_commit,
        )
        # Switch `_session_factory` to normal TestSessionLocal cleanly when fallback runs?
        # Even better: only init_db wraps first commit (fallback uses second session -> first[0] is local? No, share outer counter!)
        used_slow_commit = [False]

        def _init_slow_factory():
            base_ctx = TestSessionLocal()

            class _WrappedInitCtx:
                async def __aenter__(self_ctx):
                    sess = await base_ctx.__aenter__()
                    orig_commit = sess.commit

                    async def _delayed_commit():
                        if not used_slow_commit[0]:
                            used_slow_commit[0] = True
                            await orig_commit()
                            commit_entered.set()
                            await release_commit.wait()
                            return
                        return await orig_commit()

                    sess.commit = _delayed_commit  # type: ignore[method-assign]
                    return sess

                async def __aexit__(self_ctx, exc_type, exc, tb):
                    return await base_ctx.__aexit__(exc_type, exc, tb)

            return _WrappedInitCtx()

        svc_commit_cancel._session_factory = _init_slow_factory
        async with TestSessionLocal() as req_db:
            prep_ic = await svc_commit_cancel.prepare_stream(
                repo_id=repo.id, query="find bugs", db=req_db, requested_agent="security"
            )

        async def _consume_ic():
            async for _frame in svc_commit_cancel.iter_sse_events(prep_ic):
                pass

        task_ic = asyncio.create_task(_consume_ic())
        await asyncio.wait_for(commit_entered.wait(), timeout=5.0)
        task_ic.cancel()
        release_commit.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task_ic, timeout=5.0)

        async with TestSessionLocal() as chk:
            row_ic = (await chk.execute(select(AgentRun).where(AgentRun.id == prep_ic.run_id))).scalar_one()
            assert row_ic.status == "cancelled"
            assert not is_agent_run_active(prep_ic.run_id)
            assert get_active_repository_readers(repo.id) == 0

        # 3. Disconnect AFTER init_db commit before background task spawn
        calls = [0]

        async def _disconnect_on_3rd_poll() -> bool:
            calls[0] += 1
            return calls[0] >= 3

        async with TestSessionLocal() as req_db:
            prep_post_init = await svc.prepare_stream(
                repo_id=repo.id, query="find bugs", db=req_db, requested_agent="security"
            )
        async for _frame in svc.iter_sse_events(prep_post_init, is_disconnected=_disconnect_on_3rd_poll):
            pass

        async with TestSessionLocal() as chk:
            row_pi = (await chk.execute(select(AgentRun).where(AgentRun.id == prep_post_init.run_id))).scalar_one()
            assert row_pi.status == "cancelled"

        # 4. Sync `/agents/run` timeout DURING initial commit -> 504 + zero running orphans
        monkeypatch.setattr(settings, "agent_timeout_seconds", 0.9)
        app.dependency_overrides[get_agent_service] = lambda: svc
        from sqlalchemy.ext.asyncio import AsyncSession as _AS

        orig_as_commit = _AS.commit
        committed_before_hang = [False]

        async def _slow_initial_sync_commit(self_sess):
            if not committed_before_hang[0]:
                committed_before_hang[0] = True
                await orig_as_commit(self_sess)
                await asyncio.sleep(1.5)
                return
            return await orig_as_commit(self_sess)

        await db_session.commit()
        monkeypatch.setattr(_AS, "commit", _slow_initial_sync_commit)
        r_sync_to = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        monkeypatch.setattr(_AS, "commit", orig_as_commit)
        assert r_sync_to.status_code == 504
        async with TestSessionLocal() as chk:
            running_left = (
                await chk.execute(
                    select(func.count(AgentRun.id)).where(
                        AgentRun.repository_id == repo.id, AgentRun.status == "running"
                    )
                )
            ).scalar()
            assert running_left == 0

        # 5. Concurrent timeout + disconnect on SSE -> single terminal status, zero leaked tasks
        monkeypatch.setattr(settings, "agent_timeout_seconds", 1.1)

        class _SlowChat:
            async def ainvoke(self, messages):
                await asyncio.sleep(2.5)
                return AIMessage(content="late")

        svc_race = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", timeout=120, chat_model=_SlowChat()),
            session_factory=TestSessionLocal,
        )
        async with TestSessionLocal() as req_db:
            prep_race = await svc_race.prepare_stream(
                repo_id=repo.id, query="find security issues", db=req_db, requested_agent="security"
            )
        disconnect_race = [False]

        async def _flip_disc():
            return disconnect_race[0]

        race_frames = []

        async def _run_sse_race():
            async for fr in svc_race.iter_sse_events(prep_race, is_disconnected=_flip_disc):
                race_frames.append(fr)

        t_race = asyncio.create_task(_run_sse_race())
        await asyncio.sleep(0.95)
        disconnect_race[0] = True
        await asyncio.wait_for(t_race, timeout=6.0)
        async with TestSessionLocal() as chk:
            r_row = (await chk.execute(select(AgentRun).where(AgentRun.id == prep_race.run_id))).scalar_one()
            assert r_row.status in {"timed_out", "cancelled"}
            assert not is_agent_run_active(prep_race.run_id)

        # 6a & 6b. Concurrent cancellation fallback vs `_persist_completed_run`: strictly one terminal outcome wins!
        monkeypatch.setattr(settings, "agent_timeout_seconds", 240)
        async with TestSessionLocal() as s_a:
            run_a = AgentRun(
                repository_id=repo.id,
                query="race winner completion first",
                requested_agent="security",
                routed_agent="security",
                status="running",
            )
            s_a.add(run_a)
            await s_a.commit()
            run_a_id = run_a.id

        async with TestSessionLocal() as s_comp:
            await svc._persist_completed_run(
                db=s_comp,
                run_id=run_a_id,
                routed_agent="security",
                routing_reason="r",
                used_rag_bypass=False,
                evidence_available=True,
                grounded=False,
                grounding_status="evidence_only",
                abstained=False,
                status="completed",
                answer="done",
                error_message=None,
                steps_executed=3,
                tool_calls_count=1,
                model_name="qwen2.5:3b",
                total_latency_ms=10,
                prompt_tokens=None,
                completion_tokens=None,
                rejected_citations=[],
                findings=[],
                steps=[],
                provenance_sources=[],
            )
        # Fallback racing AFTER completion commit MUST NOT overwrite `"completed"`!
        await svc._persist_terminal_fallback(
            run_id=run_a_id,
            status="cancelled",
            error_message="late cancel",
            elapsed_ms=20,
        )
        async with TestSessionLocal() as chk:
            row_a = (await chk.execute(select(AgentRun).where(AgentRun.id == run_a_id))).scalar_one()
            assert row_a.status == "completed"
            assert row_a.final_answer == "done"

        async with TestSessionLocal() as s_b:
            run_b = AgentRun(
                repository_id=repo.id,
                query="race winner cancel first",
                requested_agent="security",
                routed_agent="security",
                status="running",
            )
            s_b.add(run_b)
            await s_b.commit()
            run_b_id = run_b.id

        await svc._persist_terminal_fallback(
            run_id=run_b_id,
            status="cancelled",
            error_message="cancelled first",
            elapsed_ms=15,
        )
        async with TestSessionLocal() as s_late_comp:
            with pytest.raises(TerminalTransitionConflictError):
                await svc._persist_completed_run(
                    db=s_late_comp,
                    run_id=run_b_id,
                    routed_agent="security",
                    routing_reason="r",
                    used_rag_bypass=False,
                    evidence_available=True,
                    grounded=False,
                    grounding_status="evidence_only",
                    abstained=False,
                    status="completed",
                    answer="late complete",
                    error_message=None,
                    steps_executed=3,
                    tool_calls_count=1,
                    model_name="qwen2.5:3b",
                    total_latency_ms=20,
                    prompt_tokens=None,
                    completion_tokens=None,
                    rejected_citations=[],
                    findings=[],
                    steps=[],
                    provenance_sources=[],
                )
        async with TestSessionLocal() as chk:
            row_b = (await chk.execute(select(AgentRun).where(AgentRun.id == run_b_id))).scalar_one()
            assert row_b.status == "cancelled"
            assert get_active_agent_run_count() == 0
            assert get_active_repository_readers(repo.id) == 0
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b2_active_run_deletion_conflict_and_concurrent_completion(client, db_session, test_user, tmp_path):
    repo = _make_repo("b2-del", user_id=test_user.id)
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b2"), anonymized_telemetry=False)
    entered = asyncio.Event()
    release = asyncio.Event()

    class _BlockingChatModel:
        async def ainvoke(self, messages):
            entered.set()
            await release.wait()
            return AIMessage(
                content=(
                    "- [confirmed_defect] run_shell_command uses shell=True in [app/core/executor.py:3-4]."
                )
            )

    persist_entered = asyncio.Event()
    release_persist = asyncio.Event()

    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_BlockingChatModel())
    svc = AgentService(retriever=retriever, llm_client=llm_client, rag_service=RagService(retriever=retriever, llm_client=llm_client))
    orig_persist = svc._persist_completed_run

    async def _barrier_persist(**kwargs):
        persist_entered.set()
        await release_persist.wait()
        return await orig_persist(**kwargs)

    svc._persist_completed_run = _barrier_persist  # type: ignore[method-assign]
    app.dependency_overrides[get_agent_service] = lambda: svc

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        run_task = asyncio.create_task(
            client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo.id), "query": "find shell command injection", "requested_agent": "security"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)

        active_row = (
            await db_session.execute(select(AgentRun).where(AgentRun.repository_id == repo.id, AgentRun.status == "running"))
        ).scalar_one()
        await db_session.commit()

        # Deleting while running MUST fail with 409 Conflict
        del_busy = await client.delete(f"/api/v1/agents/runs/{active_row.id}")
        assert del_busy.status_code == 409

        # Let specialist finish and pause inside `_persist_completed_run` barrier, racing DELETE
        release.set()
        await asyncio.wait_for(persist_entered.wait(), timeout=5.0)
        del_during_persist = await client.delete(f"/api/v1/agents/runs/{active_row.id}")
        assert del_during_persist.status_code == 409

        # Release completion commit -> subsequent delete MUST return 204
        release_persist.set()
        resp_done = await run_task
        assert resp_done.status_code == 200
        del_ok = await client.delete(f"/api/v1/agents/runs/{active_row.id}")
        assert del_ok.status_code == 204
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.asyncio
async def test_b3_api_agent_and_rag_share_inference_semaphore(client, db_session, test_user, tmp_path):
    reset_inference_semaphores()
    repo = _make_repo("b3-sem", user_id=test_user.id)
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b3"), anonymized_telemetry=False)

    active = 0
    max_active = 0
    first_in = asyncio.Event()
    allow_exit = asyncio.Event()

    class _OverlapGuardModel:
        async def ainvoke(self, messages):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                if not first_in.is_set():
                    first_in.set()
                    await allow_exit.wait()
                return AIMessage(content="Verified [app/security/validator.py:1-3].")
            finally:
                active -= 1

    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    shared_llm = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_OverlapGuardModel())
    rag_svc = RagService(retriever=retriever, llm_client=shared_llm)
    agent_svc = AgentService(retriever=retriever, llm_client=shared_llm, rag_service=rag_svc)
    app.dependency_overrides[get_agent_service] = lambda: agent_svc
    app.dependency_overrides[get_rag_service] = lambda: rag_svc

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        t_agent = asyncio.create_task(
            client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
            )
        )
        await asyncio.wait_for(first_in.wait(), timeout=5.0)
        t_rag = asyncio.create_task(
            client.post(
                "/api/v1/chat/ask",
                json={"repository_id": str(repo.id), "query": "How does validate_url work?"},
            )
        )
        await asyncio.sleep(0.05)
        assert active == 1
        assert not t_rag.done()

        allow_exit.set()
        res_a, res_r = await asyncio.gather(t_agent, t_rag)
        assert res_a.status_code == 200
        assert res_r.status_code == 200
        assert max_active == 1
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        app.dependency_overrides.pop(get_rag_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b4_complete_run_timeout_across_stages_and_b5_sanitization(client, db_session, test_user, tmp_path, monkeypatch):
    repo = _make_repo("b45-sec", user_id=test_user.id)
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_b45"), anonymized_telemetry=False)
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    class _SlowRouterModel:
        async def ainvoke(self, messages):
            await asyncio.sleep(2.5)
            return AIMessage(content='{"route": "security", "reason": "slow"}')

    class _SecretCrashModel:
        async def ainvoke(self, messages):
            raise RuntimeError(
                "FATAL postgresql+asyncpg://repomind:SuperSecret99@localhost:5432/repomind "
                "SELECT * FROM users C:\\secret\\path ghp_SecretTokenXYZ"
            )

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # B4: Timeout during routing phase when AGENT_TIMEOUT_SECONDS=0.08 (< OLLAMA_TIMEOUT=120)
        monkeypatch.setattr(settings, "agent_timeout_seconds", 0.08)
        svc_to = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", timeout=120, chat_model=_SlowRouterModel()),
        )
        app.dependency_overrides[get_agent_service] = lambda: svc_to
        r_to = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "evaluate the entire codebase overall"},
        )
        assert r_to.status_code == 504
        assert "timed out" in r_to.json()["detail"].lower()

        row_to = (
            await db_session.execute(
                select(AgentRun).where(AgentRun.repository_id == repo.id).order_by(AgentRun.created_at.desc()).limit(1)
            )
        ).scalar_one()
        assert row_to.status == "timed_out"
        await db_session.commit()

        # B4 via SSE during specialist -> set timeout=1.2s so preflight completes cleanly, opens SSE stream, and specialist times out!
        monkeypatch.setattr(settings, "agent_timeout_seconds", 1.2)
        svc_to_sse = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", timeout=120, chat_model=_SlowRouterModel()),
        )
        app.dependency_overrides[get_agent_service] = lambda: svc_to_sse
        r_sse_to = await client.post(
            "/api/v1/agents/stream",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r_sse_to.status_code == 200
        assert "event: error" in r_sse_to.text
        assert '"status": "timed_out"' in r_sse_to.text

        # B4 during DB persistence stage -> bounded fallback still transitions row to timed_out cleanly
        async def _slow_persist_timeout(**kwargs):
            await asyncio.sleep(2.5)

        class _FastModelForPersist:
            async def ainvoke(self, messages):
                return AIMessage(content="Valid [app/security/validator.py:1-3].")

        monkeypatch.setattr(settings, "agent_timeout_seconds", 1.2)
        svc_persist_to = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", timeout=120, chat_model=_FastModelForPersist()),
        )
        svc_persist_to._persist_completed_run = _slow_persist_timeout  # type: ignore[method-assign]
        app.dependency_overrides[get_agent_service] = lambda: svc_persist_to
        r_pto = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r_pto.status_code == 504
        row_pto = (
            await db_session.execute(
                select(AgentRun).where(AgentRun.repository_id == repo.id).order_by(AgentRun.created_at.desc()).limit(1)
            )
        ).scalar_one()
        assert row_pto.status == "timed_out"
        await db_session.commit()

        # Restore normal timeout and test B5 sensitive error redaction in REST, SSE & DB
        monkeypatch.setattr(settings, "agent_timeout_seconds", 240)
        svc_err = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_SecretCrashModel()),
        )
        app.dependency_overrides[get_agent_service] = lambda: svc_err

        r_err = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r_err.status_code == 503
        body_err = r_err.text
        for secret in ("SuperSecret99", "postgresql", "SELECT * FROM", "ghp_SecretTokenXYZ", "C:\\secret"):
            assert secret not in body_err

        r_sse_err = await client.post(
            "/api/v1/agents/stream",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r_sse_err.status_code == 200
        assert "event: error" in r_sse_err.text
        for secret in ("SuperSecret99", "postgresql", "SELECT * FROM", "ghp_SecretTokenXYZ", "C:\\secret"):
            assert secret not in r_sse_err.text

        latest_err = (
            await db_session.execute(
                select(AgentRun).where(AgentRun.repository_id == repo.id).order_by(AgentRun.created_at.desc()).limit(1)
            )
        ).scalar_one()
        assert latest_err.status == "failed"
        assert latest_err.error_message == "Local LLM generation failed."
        await db_session.commit()

        # Also verify unexpected internal DB/RuntimeError maps to HTTP 500 with sanitized error
        async def _crash_persist(**kwargs):
            raise RuntimeError(
                "FATAL postgresql+asyncpg://repomind:SuperSecret99@localhost:5432/repomind "
                "SELECT * FROM users C:\\secret\\path ghp_SecretTokenXYZ"
            )

        svc_int_err = AgentService(
            retriever=retriever,
            llm_client=OllamaLlmClient(model="qwen2.5:3b", chat_model=_FastModelForPersist()),
        )
        svc_int_err._persist_completed_run = _crash_persist  # type: ignore[method-assign]
        app.dependency_overrides[get_agent_service] = lambda: svc_int_err
        r_int_err = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo.id), "query": "find security issues", "requested_agent": "security"},
        )
        assert r_int_err.status_code == 500
        for secret in ("SuperSecret99", "postgresql", "SELECT * FROM", "ghp_SecretTokenXYZ", "C:\\secret"):
            assert secret not in r_int_err.text

        latest_int_err = (
            await db_session.execute(
                select(AgentRun).where(AgentRun.repository_id == repo.id).order_by(AgentRun.created_at.desc()).limit(1)
            )
        ).scalar_one()
        assert latest_int_err.status == "failed"
        assert latest_int_err.error_message == "Internal agent execution error."
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()


@pytest.mark.migration
@pytest.mark.asyncio
async def test_migration_0008_to_0009_grounding_invariant_and_roundtrip(db_session):
    """
    Verify migration 0009 fixes every 0008 contradictory grounding combination across realistic rows:
      - Valid 0008 grounded row with cited + verified findings -> preserved (`grounded=true, 'grounded'`).
      - Contradictory 0008 `(evidence_only, grounded=true)` -> `grounded=false, 'evidence_only'`.
      - Legacy 0007 completed row without findings_json (`partially_grounded`) -> `grounded=false, 'partially_grounded'`.
      - Rejected citations row -> `grounded=false, 'ungrounded'`.
      - Zero prompt-included evidence with historical `grounded=true` -> `grounded=false, 'ungrounded', evidence_available=false`.
      - Abstained / incomplete historical row with `grounded=true` -> `grounded=false, 'abstained', abstained=true, evidence_available=false`.
    Also verifies `0008 -> 0009 -> downgrade(0008) -> upgrade(0009)` roundtrip + PostgreSQL `CHECK` constraint.
    """
    await db_session.rollback()
    await test_engine.dispose()

    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = TEST_SYNC_URL
    env["DATABASE_URL_SYNC"] = TEST_SYNC_URL

    repo_id = str(uuid.uuid4())
    run_valid_id = str(uuid.uuid4())
    run_contra_id = str(uuid.uuid4())
    run_rej_id = str(uuid.uuid4())
    run_no_ev_id = str(uuid.uuid4())
    run_abst_id = str(uuid.uuid4())
    run_legacy_null_id = str(uuid.uuid4())

    sync_eng = create_engine(TEST_SYNC_URL)
    try:
        dn_0008 = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0008_phase6_audit_remediation"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert dn_0008.returncode == 0, dn_0008.stderr + dn_0008.stdout

        with sync_eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO repositories "
                    "(id, owner, name, full_name, url, default_branch, is_private, stars_count, forks_count, "
                    "open_issues_count, size_kb, status, total_files, processed_files, embedding_status, embedded_units_count) "
                    "VALUES (:rid, 'mig', 'mig09', :fn, :url, 'main', false, 0, 0, 0, 0, 'ready', 1, 1, 'ready', 1)"
                ),
                {"rid": repo_id, "fn": f"mig/mig09-{repo_id[:6]}", "url": f"https://github.com/mig/mig09-{repo_id[:6]}"},
            )
            # 1. Valid 0008 grounded row
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count, findings_json, rejected_citations_json) "
                    "VALUES (:id, :rid, 'q_valid', 'auto', 'security', false, true, true, 'grounded', false, 'completed', 4, 2, CAST(:fjson AS json), CAST(:rjson AS json))"
                ),
                {
                    "id": run_valid_id,
                    "rid": repo_id,
                    "fjson": json.dumps([{"agent_name": "security", "category": "confirmed_defect", "evidence_verified": True}]),
                    "rjson": "[]",
                },
            )
            conn.execute(
                text(
                    "INSERT INTO agent_source_references "
                    "(id, run_id, repository_id, rank, file_path, start_line, end_line, similarity_score, cited_in_answer, included_in_prompt) "
                    "VALUES (:refid, :id, :rid, 1, 'app/core/executor.py', 1, 4, 0.9, true, true)"
                ),
                {"refid": str(uuid.uuid4()), "id": run_valid_id, "rid": repo_id},
            )
            # 2. Contradictory (evidence_only, grounded=true)
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count) "
                    "VALUES (:id, :rid, 'q_contra', 'auto', 'architecture', false, true, true, 'evidence_only', false, 'completed', 4, 2)"
                ),
                {"id": run_contra_id, "rid": repo_id},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_source_references "
                    "(id, run_id, repository_id, rank, file_path, start_line, end_line, similarity_score, cited_in_answer, included_in_prompt) "
                    "VALUES (:refid, :id, :rid, 1, 'app/a.py', 1, 10, 0.8, false, true)"
                ),
                {"refid": str(uuid.uuid4()), "id": run_contra_id, "rid": repo_id},
            )
            # 3. Rejected citations with contradictory grounded=true
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count, rejected_citations_json) "
                    "VALUES (:id, :rid, 'q_rej', 'auto', 'security', false, true, true, 'ungrounded', false, 'completed', 4, 2, CAST(:rjson AS json))"
                ),
                {"id": run_rej_id, "rid": repo_id, "rjson": json.dumps(["[fake.py:1-2]"])},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_source_references "
                    "(id, run_id, repository_id, rank, file_path, start_line, end_line, similarity_score, cited_in_answer, included_in_prompt) "
                    "VALUES (:refid, :id, :rid, 1, 'app/a.py', 1, 10, 0.8, false, true)"
                ),
                {"refid": str(uuid.uuid4()), "id": run_rej_id, "rid": repo_id},
            )
            # 4. No evidence but grounded=true
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count) "
                    "VALUES (:id, :rid, 'q_noev', 'auto', 'security', false, false, true, 'evidence_only', false, 'completed', 3, 1)"
                ),
                {"id": run_no_ev_id, "rid": repo_id},
            )
            # 5. Abstained with contradictory grounded=true
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count) "
                    "VALUES (:id, :rid, 'q_abst', 'auto', 'security', false, true, true, 'abstained', true, 'abstained', 3, 1)"
                ),
                {"id": run_abst_id, "rid": repo_id},
            )
            # 6. Null findings_json + legacy partially_grounded with contradictory grounded=true
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, repository_id, query, requested_agent, routed_agent, used_rag_bypass, evidence_available, grounded, grounding_status, abstained, status, steps_executed, tool_calls_count, findings_json) "
                    "VALUES (:id, :rid, 'q_null', 'auto', 'architecture', false, true, true, 'partially_grounded', false, 'completed', 4, 2, NULL)"
                ),
                {"id": run_legacy_null_id, "rid": repo_id},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_source_references "
                    "(id, run_id, repository_id, rank, file_path, start_line, end_line, similarity_score, cited_in_answer, included_in_prompt) "
                    "VALUES (:refid, :id, :rid, 1, 'app/b.py', 1, 5, 0.9, true, true)"
                ),
                {"refid": str(uuid.uuid4()), "id": run_legacy_null_id, "rid": repo_id},
            )

        up_0009 = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up_0009.returncode == 0, up_0009.stderr + up_0009.stdout

        with sync_eng.connect() as conn:
            def _fetch(rid_val: str):
                return conn.execute(
                    text("SELECT evidence_available, grounded, grounding_status, abstained FROM agent_runs WHERE id = :id"),
                    {"id": rid_val},
                ).one()

            assert _fetch(run_valid_id) == (True, True, "grounded", False)
            assert _fetch(run_contra_id) == (True, False, "evidence_only", False)
            assert _fetch(run_rej_id) == (True, False, "ungrounded", False)
            assert _fetch(run_no_ev_id) == (False, False, "ungrounded", False)
            assert _fetch(run_abst_id) == (False, False, "abstained", True)
            assert _fetch(run_legacy_null_id) == (True, False, "partially_grounded", False)

            contradictions = conn.execute(
                text(
                    "SELECT COUNT(*) FROM agent_runs "
                    "WHERE grounded = true AND (grounding_status <> 'grounded' OR abstained = true OR evidence_available = false)"
                )
            ).scalar()
            assert contradictions == 0

        # CHECK constraint must reject contradictory database writes
        with pytest.raises(IntegrityError):
            with sync_eng.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE agent_runs SET grounded = true, grounding_status = 'evidence_only' WHERE id = :id"
                    ),
                    {"id": run_contra_id},
                )

        # Roundtrip 0009 -> 0008 -> 0009 + alembic check
        dn_rt = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0008_phase6_audit_remediation"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert dn_rt.returncode == 0, dn_rt.stderr + dn_rt.stdout
        up_rt = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert up_rt.returncode == 0, up_rt.stderr + up_rt.stdout
        chk_rt = subprocess.run(
            [sys.executable, "-m", "alembic", "check"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )
        assert chk_rt.returncode == 0, chk_rt.stderr + chk_rt.stdout
    finally:
        with sync_eng.begin() as conn:
            conn.execute(text("DELETE FROM repositories WHERE id = :rid"), {"rid": repo_id})
        sync_eng.dispose()
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
        )


@pytest.mark.asyncio
async def test_blocker4_repository_deletion_vs_active_agent_execution(client, db_session, test_user, tmp_path, monkeypatch):
    """
    Cross-service PostgreSQL integration verification of Repository deletion vs active Agent execution:
      1. Delete repository while an agent run is actively executing -> 409 Conflict; repo preserved; agent finishes 200.
      2. Start agent (REST + SSE) while repository deletion is in progress (`deleting` / lock held) -> 409 Conflict, 0 AgentRun rows created.
      3. Concurrent repository deletion requests -> one succeeds (204), racing request rejected cleanly (409 or 404).
      4. Agent completion racing with deletion -> busy -> after completion releases lock, DELETE succeeds 204.
      5. Agent cancellation racing with deletion -> after cancel unwinds, DELETE succeeds 204 (never permanently blocked).
      6. Simulated DB error mid-deletion coordination -> repository recovers cleanly for subsequent DELETE retry.
      7. Interrupted crash state (`AgentRun.status == 'running'` + `Repository.status == 'deleting'`):
         `recover_pending_deletions` skips busy until `recover_interrupted_runs` marks run `failed`,
         then deletion recovery completes cleanup cleanly.
      8. Active `AgentToolkit` call aborts with `RepositoryBusyError` if repository enters `deleting` state mid-flight.
    """
    reset_inference_semaphores()
    emb_svc = EmbeddingService(model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu")
    v_store = ChromaVectorStore(persist_dir=str(tmp_path / "chroma_blk4"), anonymized_telemetry=False)
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    monkeypatch.setattr(repo_svc_mod, "get_vector_store", lambda: v_store)

    entered_agent = asyncio.Event()
    release_agent = asyncio.Event()

    class _ControllableAgentModel:
        async def ainvoke(self, messages):
            entered_agent.set()
            await release_agent.wait()
            return AIMessage(
                content=(
                    "- [confirmed_defect] run_shell_command invokes subprocess.run with shell=True "
                    "in [app/core/executor.py:3-4]."
                )
            )

    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_ControllableAgentModel())
    svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
        session_factory=TestSessionLocal,
    )
    app.dependency_overrides[get_agent_service] = lambda: svc

    repo1 = _make_repo("blk4-r1", user_id=test_user.id)
    repo2 = _make_repo("blk4-r2", user_id=test_user.id)
    repo3 = _make_repo("blk4-r3", user_id=test_user.id)
    repo4 = _make_repo("blk4-r4", user_id=test_user.id)
    for _r in (repo1, repo2, repo3, repo4):
        _r.id = uuid.uuid4()
    cleanup_repo_ids = [repo1.id, repo2.id, repo3.id, repo4.id]

    try:
        # ---- Scenarios 1, 4, 5: Repo1 lifecycle (delete during active -> 409; after complete -> 204) ----
        await _seed_and_index(db_session, repo1, emb_svc, v_store)
        run_task = asyncio.create_task(
            client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo1.id), "query": "find shell command injection", "requested_agent": "security"},
            )
        )
        await asyncio.wait_for(entered_agent.wait(), timeout=5.0)

        # Scenario 1: DELETE repo while agent running MUST fail 409 Conflict
        del_while_active = await client.delete(f"/api/v1/repositories/{repo1.id}")
        assert del_while_active.status_code == 409
        async with TestSessionLocal() as chk:
            r_alive = await chk.get(Repository, repo1.id)
            assert r_alive is not None and r_alive.status == "ready"

        # Scenario 4: Release agent completion -> agent returns 200 -> subsequent DELETE returns 204
        release_agent.set()
        agent_resp = await run_task
        assert agent_resp.status_code == 200
        assert get_active_repository_readers(repo1.id) == 0

        del_after_done = await client.delete(f"/api/v1/repositories/{repo1.id}")
        assert del_after_done.status_code == 204
        async with TestSessionLocal() as chk:
            assert await chk.get(Repository, repo1.id) is None

        # ---- Scenarios 2 & 3: Start agent during deletion + concurrent DELETE requests (Repo2) ----
        await _seed_and_index(db_session, repo2, emb_svc, v_store)
        entered_agent.clear()
        release_agent.clear()

        del_entered = asyncio.Event()
        del_release = asyncio.Event()
        orig_vec_del = v_store.delete_repository_collection

        def _paused_vec_del(rid):
            if rid == repo2.id:
                del_entered.set()
                # Synchronously block worker thread briefly via loop-friendly busy check? Use threading.Event!
                del_sync_ev.wait(timeout=5.0)
            return orig_vec_del(rid)

        import threading
        del_sync_ev = threading.Event()
        monkeypatch.setattr(v_store, "delete_repository_collection", _paused_vec_del)

        del_task_1 = asyncio.create_task(client.delete(f"/api/v1/repositories/{repo2.id}"))
        await asyncio.wait_for(del_entered.wait(), timeout=5.0)

        # Scenario 2: Start REST & SSE agent while deletion is actively executing -> 409 Conflict
        agent_during_del = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo2.id), "query": "find bugs", "requested_agent": "security"},
        )
        assert agent_during_del.status_code == 409
        sse_during_del = await client.post(
            "/api/v1/agents/stream",
            json={"repository_id": str(repo2.id), "query": "find bugs", "requested_agent": "security"},
        )
        assert sse_during_del.status_code == 409

        # Scenario 3: Concurrent second DELETE request -> 409 Conflict
        del_task_2 = await client.delete(f"/api/v1/repositories/{repo2.id}")
        assert del_task_2.status_code == 409

        del_sync_ev.set()
        del_res_1 = await del_task_1
        assert del_res_1.status_code == 204
        monkeypatch.setattr(v_store, "delete_repository_collection", orig_vec_del)

        # ---- Scenarios 5 & 6: Agent cancellation racing deletion + DB error recovery (Repo3) ----
        await _seed_and_index(db_session, repo3, emb_svc, v_store)
        entered_agent.clear()
        release_agent.clear()

        async with TestSessionLocal() as req_db:
            prep_cancel = await svc.prepare_stream(
                repo_id=repo3.id, query="find security issues", db=req_db, requested_agent="security"
            )
        cancel_flag = [False]

        async def _consume_cancel():
            async for _fr in svc.iter_sse_events(prep_cancel, is_disconnected=lambda: asyncio.sleep(0, result=cancel_flag[0])):
                pass

        c_task = asyncio.create_task(_consume_cancel())
        await asyncio.wait_for(entered_agent.wait(), timeout=5.0)
        assert (await client.delete(f"/api/v1/repositories/{repo3.id}")).status_code == 409

        cancel_flag[0] = True
        await asyncio.wait_for(c_task, timeout=5.0)
        assert get_active_repository_readers(repo3.id) == 0

        # Inject Chroma failure mid-delete -> returns 503 (`delete_failed`), retry DELETE -> 204!
        def _fail_once(rid):
            raise RuntimeError("transient disk busy")

        monkeypatch.setattr(v_store, "delete_repository_collection", _fail_once)
        del_fail = await client.delete(f"/api/v1/repositories/{repo3.id}")
        assert del_fail.status_code == 503
        # Starting an agent on `delete_failed` repository MUST also fail cleanly (409 Conflict)
        agent_on_df = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(repo3.id), "query": "find bugs", "requested_agent": "security"},
        )
        assert agent_on_df.status_code == 409

        monkeypatch.setattr(v_store, "delete_repository_collection", orig_vec_del)
        del_retry = await client.delete(f"/api/v1/repositories/{repo3.id}")
        assert del_retry.status_code == 204

        # ---- Scenarios 7 & 8: Interrupted running agent blocks deletion recovery until `recover_interrupted_runs` + AgentToolkit abort guard ----
        await _seed_and_index(db_session, repo4, emb_svc, v_store)
        stuck_run = AgentRun(
            repository_id=repo4.id,
            query="interrupted run",
            requested_agent="security",
            routed_agent="security",
            status="running",
        )
        repo4.status = "deleting"
        db_session.add(stuck_run)
        await db_session.commit()

        # AgentToolkit directly against a `deleting` repo aborts immediately with RepositoryBusyError!
        tk_del = AgentToolkit(repo=repo4, db=db_session, retriever=retriever)
        with pytest.raises(RepositoryBusyError):
            await tk_del.list_files()
        await db_session.rollback()

        stats_before = await RepositoryService.recover_pending_deletions(db_session, vector_store=v_store)
        assert stats_before["skipped_busy"] == 1
        assert stats_before["completed"] == 0

        recovered_runs = await AgentService.recover_interrupted_runs(db_session)
        assert recovered_runs >= 1
        stats_after = await RepositoryService.recover_pending_deletions(db_session, vector_store=v_store)
        assert stats_after["completed"] == 1
        assert await db_session.get(Repository, repo4.id) is None
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        for rid in cleanup_repo_ids:
            if (ex := await db_session.get(Repository, rid)) is not None:
                await db_session.delete(ex)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_a4_adversarial_persisted_classifications_in_pg(client, db_session, test_user, tmp_path):
    """
    End-to-end PostgreSQL + FastAPI verification asserting the FINAL PERSISTED `AgentRun`
    classification and GET `/api/v1/agents/runs/{run_id}` payload across adversarial
    A4 security/bug bypass attempts vs genuine supported security & bug defects.
    """
    reset_inference_semaphores()
    repo = _make_repo("a4-adv-pg", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_a4_adv"), anonymized_telemetry=False
    )

    try:
        db_session.add(repo)
        await db_session.flush()
        custom_files = [
            RepositoryFile(
                repository_id=repo.id,
                path="app/security/redirect.py",
                size_bytes=120,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def validate_redirect_url(url: str) -> bool:\n"
                    "    return url.startswith('https://')\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/security/http_fetcher.py",
                size_bytes=160,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def check_url(url: str) -> str:\n"
                    "    if url.startswith('http://') or url.startswith('https://'):\n"
                    "        return fetch_remote(url)\n"
                    "    return ''\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/auth/tokens.py",
                size_bytes=160,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def verify_jwt(token: str) -> bool:\n"
                    '    """Decode HMAC token cleanly."""\n'
                    "    return bool(token and '.' in token)\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/core/cfg_loader.py",
                size_bytes=120,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def load_cfg(path: str) -> str:\n"
                    "    fh = open(path, 'r', encoding='utf-8')\n"
                    "    return fh.read()\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/core/executor.py",
                size_bytes=160,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "import subprocess\n\n"
                    "def run_shell_command(user_cmd: str):\n"
                    "    return subprocess.run(user_cmd, shell=True, check=True)\n"
                ),
            ),
        ]
        # Three claims below cite this exact same function, only the SQL is dynamic.
        mixed_source = (
            "def mixed_probe(url):\n"
            "    cursor.execute(f'SELECT * FROM t WHERE id = {url}')\n"
            "    subprocess.run('echo fixed', shell=True)\n"
            "    target = '/home'\n"
            "    return RedirectResponse(target)\n"
        )
        custom_files.append(RepositoryFile(
            repository_id=repo.id, path="app/security/mixed_probe.py", extension=".py",
            size_bytes=len(mixed_source), is_binary=False, is_ignored=False, content=mixed_source,
        ))
        for f in custom_files:
            db_session.add(f)
        await db_session.commit()

        await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
        sync = await VectorIndexingService.sync_repository_embeddings(
            repo=repo, db=db_session, embedding_service=emb_svc, vector_store=v_store
        )
        assert sync["embedding_status"] == "ready"
        await db_session.commit()

        units = (
            await db_session.execute(
                select(CodeUnit, RepositoryFile.path)
                .join(RepositoryFile, CodeUnit.file_id == RepositoryFile.id)
                .where(CodeUnit.repository_id == repo.id, CodeUnit.unit_type == "function")
            )
        ).all()
        spans = {
            path: f"[{path}:{cu.start_line}-{cu.end_line}]"
            for cu, path in units
        }
        mixed_span = spans.pop("app/security/mixed_probe.py")
        assert len(spans) == 5

        planned_outputs: list[str] = []

        class _StaticAnswerModel:
            async def ainvoke(self, messages):
                text_out = planned_outputs.pop(0)
                return AIMessage(
                    content=text_out,
                    usage_metadata={"input_tokens": 90, "output_tokens": 30, "total_tokens": 120},
                )

        retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
        llm = OllamaLlmClient(
            model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_StaticAnswerModel()
        )
        svc = AgentService(
            retriever=retriever,
            llm_client=llm,
            rag_service=RagService(retriever=retriever, llm_client=llm, session_factory=TestSessionLocal),
            session_factory=TestSessionLocal,
        )
        app.dependency_overrides[get_agent_service] = lambda: svc

        cases = [
            # 1. Audit Bypass #1: https-only redirect validator claimed as open redirect
            (
                "security",
                "validate_redirect_url redirect check",
                f"- [confirmed_defect] validate_redirect_url permits an open redirect in {spans['app/security/redirect.py']}.",
                "potential_issue",
                False,
                False,
            ),
            # 2. Audit Bypass #2: multi-proposition under one citation (plain http + unsupported open redirect)
            (
                "security",
                "check_url http fetch scheme",
                f"- [confirmed_defect] check_url permits plain http:// and allows an open redirect in {spans['app/security/http_fetcher.py']}.",
                "potential_issue",
                False,
                False,
            ),
            # 3. Matching identifier without hardcoded secret literal in verify_jwt
            (
                "security",
                "verify_jwt token signing secret",
                f"- [confirmed_defect] verify_jwt exposes a hardcoded secret token in {spans['app/auth/tokens.py']}.",
                "potential_issue",
                False,
                False,
            ),
            # 4. Genuine confirmed security defect (shell=True)
            (
                "security",
                "run_shell_command subprocess shell injection",
                f"- [confirmed_defect] run_shell_command invokes subprocess.run with shell=True command injection in {spans['app/core/executor.py']}.",
                "confirmed_defect",
                True,
                True,
            ),
            # 5. Genuine confirmed bug defect (unclosed open(path) file handle)
            (
                "bug_analysis",
                "load_cfg open path file handle leak",
                f"- [confirmed_defect] load_cfg leaks file handles via open(path) without closing in {spans['app/core/cfg_loader.py']}.",
                "confirmed_defect",
                True,
                True,
            ),
        ]

        for req_agent, q_text, mock_ans, exp_cat, exp_ver, exp_grounded in cases:
            planned_outputs.append(mock_ans)
            resp = await client.post(
                "/api/v1/agents/run",
                json={
                    "repository_id": str(repo.id),
                    "query": q_text,
                    "requested_agent": req_agent,
                },
            )
            assert resp.status_code == 200, resp.text
            run_id = uuid.UUID(resp.json()["run_id"])

            async with TestSessionLocal() as chk_db:
                row = (
                    await chk_db.execute(select(AgentRun).where(AgentRun.id == run_id))
                ).scalar_one()
                assert row.grounded is exp_grounded
                assert len(row.findings_json) == 1
                assert row.findings_json[0]["category"] == exp_cat
                assert row.findings_json[0]["evidence_verified"] is exp_ver

            detail_resp = await client.get(f"/api/v1/agents/runs/{run_id}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert detail["grounded"] is exp_grounded
            assert detail["findings"][0]["category"] == exp_cat
            assert detail["findings"][0]["evidence_verified"] is exp_ver

        planned_outputs.append(
            f"- [confirmed_defect] mixed_probe allows SQL injection in {mixed_span}.\n"
            f"- [confirmed_defect] mixed_probe allows open redirect in {mixed_span}.\n"
            f"- [confirmed_defect] mixed_probe allows command injection in {mixed_span}."
        )
        response = await client.post("/api/v1/agents/run", json={
            "repository_id": str(repo.id), "query": "mixed_probe SQL redirect subprocess", "requested_agent": "security",
        })
        assert response.status_code == 200
        run_id = uuid.UUID(response.json()["run_id"])
        async with TestSessionLocal() as check:
            row = await check.get(AgentRun, run_id)
            detail = await client.get(f"/api/v1/agents/runs/{run_id}")
            assert detail.status_code == 200
            for findings in (row.findings_json, detail.json()["findings"]):
                assert [(item["category"], item["evidence_verified"]) for item in findings] == [
                    ("confirmed_defect", True), ("potential_issue", False), ("potential_issue", False),
                ]
                assert all(item["uncertainty_note"] for item in findings[1:])
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_comprehensive_sse_lifecycle_and_cancellation_resistant_drain(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Exercises every B1 SSE cleanup path against PostgreSQL:
      - Generator closed early (`gen.aclose()` after metadata frame)
      - Request task externally cancelled WITH `is_disconnected` attached (`CancelledError` preserved!)
      - Cleanup task cancelled mid-`_persist_terminal_fallback` (shielded DB write still finishes + re-raises CancelledError)
      - Terminal persistence failure + repeated disconnect/cleanup attempts (bounded, zero leaks)
      - Cancellation-resistant background task exceeding `SSE_TASK_DRAIN_TIMEOUT`:
          stream unwinds boundedly, DB status becomes `cancelled`, YET registry/read lease/admission
          stay retained until background task finishes, then clean to 0!
    """
    reset_inference_semaphores()
    repo = _make_repo("b1-full-sse", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_b1_sse"), anonymized_telemetry=False
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    entered_model = asyncio.Event()
    release_model = asyncio.Event()
    swallow_cancel_mode = [False]
    finish_resistant = asyncio.Event()

    class _LifecycleModel:
        async def ainvoke(self, messages):
            entered_model.set()
            if swallow_cancel_mode[0]:
                try:
                    await release_model.wait()
                except asyncio.CancelledError:
                    while not finish_resistant.is_set():
                        try:
                            await finish_resistant.wait()
                        except asyncio.CancelledError:
                            pass
                    return AIMessage(content="late resistant")
            else:
                await release_model.wait()
            return AIMessage(
                content="- [confirmed_defect] run_shell_command uses shell=True in [app/core/executor.py:3-4]."
            )

    llm_client = OllamaLlmClient(
        model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_LifecycleModel()
    )
    svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=RagService(
            retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal
        ),
        session_factory=TestSessionLocal,
    )
    app.dependency_overrides[get_agent_service] = lambda: svc

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # 1. Early `gen.aclose()` during active specialist execution
        entered_model.clear()
        release_model.clear()
        async with TestSessionLocal() as req_db:
            prep_close = await svc.prepare_stream(
                repo_id=repo.id,
                query="find security issues",
                db=req_db,
                requested_agent="security",
            )
        gen = svc.iter_sse_events(prep_close)
        first_frame = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
        assert "event: metadata" in first_frame
        await asyncio.wait_for(entered_model.wait(), timeout=5.0)
        await gen.aclose()
        await gen.aclose()  # idempotent repeated close!
        async with TestSessionLocal() as chk:
            r1 = (
                await chk.execute(select(AgentRun).where(AgentRun.id == prep_close.run_id))
            ).scalar_one()
            assert r1.status == "cancelled"
        assert get_active_agent_run_count() == 0
        assert get_active_repository_readers(repo.id) == 0
        assert get_reserved_agent_run_count() == 0

        # 2. Request task cancelled WITH `is_disconnected` provided -> MUST preserve CancelledError!
        entered_model.clear()
        release_model.clear()
        async with TestSessionLocal() as req_db:
            prep_req_cancel = await svc.prepare_stream(
                repo_id=repo.id,
                query="find security issues",
                db=req_db,
                requested_agent="security",
            )

        async def _consume_with_poll():
            async for _fr in svc.iter_sse_events(
                prep_req_cancel,
                is_disconnected=lambda: asyncio.sleep(0, result=False),
            ):
                pass

        req_task = asyncio.create_task(_consume_with_poll())
        await asyncio.wait_for(entered_model.wait(), timeout=5.0)
        req_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(req_task, timeout=5.0)
        async with TestSessionLocal() as chk:
            r2 = (
                await chk.execute(select(AgentRun).where(AgentRun.id == prep_req_cancel.run_id))
            ).scalar_one()
            assert r2.status == "cancelled"
        assert get_active_agent_run_count() == 0
        assert get_active_repository_readers(repo.id) == 0
        assert get_reserved_agent_run_count() == 0

        # 3. Cleanup task cancellation mid-`_persist_terminal_fallback`:
        #    shielded DB write STILL persists `cancelled` AND CancelledError propagates cleanly!
        entered_model.clear()
        release_model.clear()
        fb_entered = asyncio.Event()
        fb_release = asyncio.Event()
        base_factory = svc._get_session_factory()
        intercept_cleanup = [False]

        def _cleanup_pause_factory():
            ctx = base_factory()
            if not intercept_cleanup[0]:
                return ctx

            class _SlowCleanupCtx:
                async def __aenter__(self_c):
                    sess = await ctx.__aenter__()
                    orig_exec = sess.execute

                    async def _pause_exec(*args, **kwargs):
                        fb_entered.set()
                        await fb_release.wait()
                        return await orig_exec(*args, **kwargs)

                    sess.execute = _pause_exec  # type: ignore[method-assign]
                    return sess

                async def __aexit__(self_c, exc_type, exc, tb):
                    return await ctx.__aexit__(exc_type, exc, tb)

            return _SlowCleanupCtx()

        svc._session_factory = _cleanup_pause_factory
        async with TestSessionLocal() as req_db:
            prep_cc = await svc.prepare_stream(
                repo_id=repo.id,
                query="find security issues",
                db=req_db,
                requested_agent="security",
            )

        async def _consume_cc():
            async for _fr in svc.iter_sse_events(prep_cc):
                pass

        task_cc = asyncio.create_task(_consume_cc())
        await asyncio.wait_for(entered_model.wait(), timeout=5.0)
        intercept_cleanup[0] = True
        task_cc.cancel()
        await asyncio.wait_for(fb_entered.wait(), timeout=5.0)
        # Cancel a SECOND time while cleanup DB session is inside `_persist_terminal_fallback`!
        task_cc.cancel()
        fb_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task_cc, timeout=5.0)
        svc._session_factory = TestSessionLocal
        async with TestSessionLocal() as chk:
            r3 = (
                await chk.execute(select(AgentRun).where(AgentRun.id == prep_cc.run_id))
            ).scalar_one()
            assert r3.status == "cancelled"
        assert get_active_agent_run_count() == 0
        assert get_reserved_agent_run_count() == 0

        # 4. Terminal persistence failure during disconnect (injected DB error) + repeated fallback
        entered_model.clear()
        release_model.clear()
        svc_db_err = AgentService(
            retriever=retriever,
            llm_client=llm_client,
            rag_service=RagService(
                retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal
            ),
            session_factory=TestSessionLocal,
        )
        orig_fallback = svc_db_err._persist_terminal_fallback
        fail_writes = [False]

        def _failing_session_factory():
            if not fail_writes[0]:
                return TestSessionLocal()

            class _ErrCtx:
                async def __aenter__(self_e):
                    raise RuntimeError("injected postgresql connection lost")

                async def __aexit__(self_e, exc_type, exc, tb):
                    return False

            return _ErrCtx()

        svc_db_err._session_factory = _failing_session_factory
        async with TestSessionLocal() as req_db:
            prep_err = await svc_db_err.prepare_stream(
                repo_id=repo.id,
                query="find security issues",
                db=req_db,
                requested_agent="security",
            )
        disc_err = [False]

        async def _run_err_sse():
            async for _f in svc_db_err.iter_sse_events(
                prep_err, is_disconnected=lambda: asyncio.sleep(0, result=disc_err[0])
            ):
                pass

        t_err = asyncio.create_task(_run_err_sse())
        await asyncio.wait_for(entered_model.wait(), timeout=5.0)
        fail_writes[0] = True
        disc_err[0] = True
        await asyncio.wait_for(t_err, timeout=5.0)
        # Switch DB back and verify repeated fallback cleanly updates idempotently without leak
        fail_writes[0] = False
        assert await orig_fallback(
            run_id=prep_err.run_id, status="cancelled", error_message="retry", elapsed_ms=10
        )
        assert await orig_fallback(
            run_id=prep_err.run_id, status="failed", error_message="dup ignored", elapsed_ms=99
        )
        async with TestSessionLocal() as chk:
            r4 = (
                await chk.execute(select(AgentRun).where(AgentRun.id == prep_err.run_id))
            ).scalar_one()
            assert r4.status == "cancelled"
        assert get_active_agent_run_count() == 0
        assert get_reserved_agent_run_count() == 0

        # 5. Cancellation-resistant background task exceeding `SSE_TASK_DRAIN_TIMEOUT`:
        #    generator unwinds cleanly inside bounded timeout, DB is `cancelled`,
        #    YET active registry + repo read lease stay alive until background task stops!
        monkeypatch.setattr(agent_service_mod, "SSE_TASK_DRAIN_TIMEOUT", 0.15)
        swallow_cancel_mode[0] = True
        entered_model.clear()
        finish_resistant.clear()

        async with TestSessionLocal() as req_db:
            prep_res = await svc.prepare_stream(
                repo_id=repo.id,
                query="find security issues",
                db=req_db,
                requested_agent="security",
                user_id=test_user.id,
            )
        disc_res = [False]

        async def _consume_res():
            async for _f in svc.iter_sse_events(
                prep_res, is_disconnected=lambda: asyncio.sleep(0, result=disc_res[0])
            ):
                pass

        t_res = asyncio.create_task(_consume_res())
        await asyncio.wait_for(entered_model.wait(), timeout=5.0)
        disc_res[0] = True
        await asyncio.wait_for(t_res, timeout=3.0)

        # Stream returned cleanly after 0.15s bounded drain & DB marked `cancelled`...
        async with TestSessionLocal() as chk:
            r5 = (
                await chk.execute(select(AgentRun).where(AgentRun.id == prep_res.run_id))
            ).scalar_one()
            assert r5.status == "cancelled"
        # ...YET because the background task is STILL executing, registry + read lease STAY HELD!
        assert is_agent_run_active(prep_res.run_id) is True
        assert get_active_repository_readers(repo.id) >= 1
        assert get_lingering_agent_task_count() >= 1
        assert (await client.delete(f"/api/v1/agents/runs/{prep_res.run_id}")).status_code == 409
        assert (await client.delete(f"/api/v1/repositories/{repo.id}")).status_code == 409

        # Release cancellation-resistant task and verify lingering supervisor & callbacks clean to 0
        finish_resistant.set()
        rem = await drain_lingering_agent_tasks(timeout=3.0)
        assert rem == 0
        assert is_agent_run_active(prep_res.run_id) is False
        assert get_active_repository_readers(repo.id) == 0
        assert get_reserved_agent_run_count() == 0
        assert (await client.delete(f"/api/v1/agents/runs/{prep_res.run_id}")).status_code == 204
    finally:
        finish_resistant.set()
        await drain_lingering_agent_tasks(timeout=2.0)
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_b2_atomic_admission_cap_and_pg_row_lock_contention(
    client, db_session, test_user, tmp_path, monkeypatch
):
    """
    Verify:
      1. Atomic synchronous admission slot cap rejects concurrent `/run` + `/stream` bursts
         exceeding `agent_max_concurrent_runs` with 409 Conflict (zero check-then-await bypass).
      2. True PostgreSQL `FOR UPDATE` row-lock contention on `AgentService.delete_run()`
         serializes cleanly against an uncommitted PG row lock on `agent_runs`.
    """
    reset_inference_semaphores()
    repo = _make_repo("b12-admit-lock", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_b12"), anonymized_telemetry=False
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)

    class _FastModel:
        async def ainvoke(self, messages):
            return AIMessage(
                content="- [confirmed_defect] run_shell_command uses shell=True in [app/core/executor.py:3-4]."
            )

    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=2, chat_model=_FastModel())
    svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=RagService(
            retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal
        ),
        session_factory=TestSessionLocal,
    )
    entered_preflight = asyncio.Event()
    release_preflight = asyncio.Event()
    admitted_count = 0

    orig_validate = retriever.validate_repository_for_rag

    async def _barrier_validate(repo_id_arg, db_arg, *, user_id=None):
        nonlocal admitted_count
        admitted_count += 1
        if admitted_count >= 2:
            entered_preflight.set()
        await release_preflight.wait()
        return await orig_validate(repo_id_arg, db_arg, user_id=user_id)

    monkeypatch.setattr(retriever, "validate_repository_for_rag", _barrier_validate)
    monkeypatch.setattr(settings, "agent_max_concurrent_runs", 2)
    app.dependency_overrides[get_agent_service] = lambda: svc

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # Fire 5 simultaneous run requests: only 2 pass synchronous admission slot reservation!
        tasks = [
            asyncio.create_task(
                client.post(
                    "/api/v1/agents/run",
                    json={
                        "repository_id": str(repo.id),
                        "query": f"find security issues burst {idx}",
                        "requested_agent": "security",
                    },
                )
            )
            for idx in range(5)
        ]
        await asyncio.wait_for(entered_preflight.wait(), timeout=5.0)
        await asyncio.sleep(0.05)
        assert admitted_count == 2
        assert get_reserved_agent_run_count() == 2

        release_preflight.set()
        responses = await asyncio.gather(*tasks)
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [200, 200, 409, 409, 409]
        assert get_reserved_agent_run_count() == 0

        # Verify true PostgreSQL `FOR UPDATE` row-lock contention on `AgentService.delete_run()`
        completed_run_id = uuid.UUID([r.json()["run_id"] for r in responses if r.status_code == 200][0])
        lock_acquired = asyncio.Event()
        release_pg_lock = asyncio.Event()

        async def _hold_row_lock():
            async with TestSessionLocal() as lock_db:
                row = (
                    await lock_db.execute(
                        select(AgentRun).where(AgentRun.id == completed_run_id).with_for_update()
                    )
                ).scalar_one()
                assert row.id == completed_run_id
                lock_acquired.set()
                await release_pg_lock.wait()
                await lock_db.commit()

        holder_task = asyncio.create_task(_hold_row_lock())
        await asyncio.wait_for(lock_acquired.wait(), timeout=5.0)

        async def _delete_while_locked():
            async with TestSessionLocal() as del_db:
                await AgentService.delete_run(completed_run_id, del_db, user_id=test_user.id)

        del_task = asyncio.create_task(_delete_while_locked())
        await asyncio.sleep(0.1)
        assert not del_task.done()  # Blocked strictly on PostgreSQL row-level `FOR UPDATE` lock!

        release_pg_lock.set()
        await asyncio.gather(holder_task, del_task)
        async with TestSessionLocal() as chk:
            assert await chk.get(AgentRun, completed_run_id) is None
    finally:
        release_preflight.set()
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_a4_audit_eight_probes_persisted_in_pg_and_api(client, db_session, test_user, tmp_path):
    """
    End-to-end PostgreSQL + FastAPI persistence for A4 false-positive probes,
    including parameter rebinding, and the short-symbol positive control.
    """
    reset_inference_semaphores()
    repo = _make_repo("a4-probes-pg", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_a4_probes"), anonymized_telemetry=False
    )

    try:
        db_session.add(repo)
        await db_session.flush()
        probe_files = [
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/doc_only.py",
                size_bytes=120,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def doc_helper(cmd: str) -> int:\n"
                    '    """Example only: subprocess.run(cmd, shell=True)"""\n'
                    "    return 0\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/block_comment.js",
                size_bytes=120,
                extension=".js",
                is_binary=False,
                is_ignored=False,
                content=(
                    "function safeJs(x) {\n"
                    "  /* eval(x); document.write(x); */\n"
                    "  return String(x);\n"
                    "}\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/import_redirect.py",
                size_bytes=140,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "from fastapi.responses import RedirectResponse\n\n"
                    "def payload_only(url: str) -> dict:\n"
                    "    return {'target': url}\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/import_aiohttp.py",
                size_bytes=120,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "import aiohttp\n\n"
                    "def norm_url(url: str) -> str:\n"
                    "    return url.strip()\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/sql_param.py",
                size_bytes=160,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def get_user(cursor, user_id: str):\n"
                    '    logger.info(f"User={user_id}")\n'
                    '    return cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))\n'
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/secret_redacted.py",
                size_bytes=90,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "def get_token_tag() -> str:\n"
                    '    API_TOKEN = "[REDACTED]"\n'
                    "    return API_TOKEN\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/ssrf_guarded.py",
                size_bytes=220,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "import ipaddress, requests\n\n"
                    "def safe_fetch(ip_s: str, url: str):\n"
                    "    ip_obj = ipaddress.ip_address(ip_s)\n"
                    "    if ip_obj.is_private or ip_obj.is_loopback:\n"
                    "        raise ValueError('blocked')\n"
                    "    return requests.get(url, timeout=5)\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/sub_default.py",
                size_bytes=120,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "import subprocess\n\n"
                    "def run_safe_cmd(cmd):\n"
                    "    return subprocess.run(cmd)\n"
                ),
            ),
            RepositoryFile(
                repository_id=repo.id,
                path="app/probes/short_go.py",
                size_bytes=140,
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=(
                    "from fastapi.responses import RedirectResponse\n\n"
                    "def go(url: str):\n"
                    "    return RedirectResponse(url)\n"
                ),
            ),
        ]
        redirect_rebindings = {
            "go_walrus": '(url := "/home")',
            "go_loop": 'for url in ("/home",): pass',
        }
        for name, write in redirect_rebindings.items():
            content = (
                f"def {name}(url, local):\n"
                "    external = url\n"
                f"    {write}\n"
                "    if local:\n"
                "        return RedirectResponse(url)\n"
                "    return RedirectResponse(external)\n"
            )
            probe_files.append(RepositoryFile(
                repository_id=repo.id,
                path=f"app/probes/{name}.py",
                size_bytes=len(content.encode("utf-8")),
                extension=".py",
                is_binary=False,
                is_ignored=False,
                content=content,
            ))
        for f in probe_files:
            db_session.add(f)
        await db_session.commit()

        await CodeIntelligenceService.analyze_repository_locked(repo=repo, db=db_session, force=True)
        sync = await VectorIndexingService.sync_repository_embeddings(
            repo=repo, db=db_session, embedding_service=emb_svc, vector_store=v_store
        )
        assert sync["embedding_status"] == "ready"
        await db_session.commit()

        units = (
            await db_session.execute(
                select(CodeUnit, RepositoryFile.path)
                .join(RepositoryFile, CodeUnit.file_id == RepositoryFile.id)
                .where(CodeUnit.repository_id == repo.id, CodeUnit.unit_type == "function")
            )
        ).all()
        spans = {path: f"[{path}:{cu.start_line}-{cu.end_line}]" for cu, path in units}
        assert len(spans) == 9 + len(redirect_rebindings)

        planned: list[str] = []

        class _ProbeModel:
            async def ainvoke(self, messages):
                return AIMessage(content=planned.pop(0))

        retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
        llm = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_ProbeModel())
        svc = AgentService(
            retriever=retriever,
            llm_client=llm,
            rag_service=RagService(retriever=retriever, llm_client=llm, session_factory=TestSessionLocal),
            session_factory=TestSessionLocal,
        )
        app.dependency_overrides[get_agent_service] = lambda: svc

        cases = [
            ("doc_helper subprocess", f"- [confirmed_defect] doc_helper runs subprocess.run with shell=True in {spans['app/probes/doc_only.py']}.", "potential_issue", False, False),
            ("safeJs eval", f"- [confirmed_defect] safeJs executes eval for remote code execution in {spans['app/probes/block_comment.js']}.", "potential_issue", False, False),
            ("payload_only RedirectResponse", f"- [confirmed_defect] payload_only performs open redirect via RedirectResponse in {spans['app/probes/import_redirect.py']}.", "potential_issue", False, False),
            ("norm_url aiohttp", f"- [confirmed_defect] norm_url enables SSRF via aiohttp in {spans['app/probes/import_aiohttp.py']}.", "potential_issue", False, False),
            ("get_user sql query", f"- [confirmed_defect] get_user contains SQL injection in {spans['app/probes/sql_param.py']}.", "potential_issue", False, False),
            ("get_token_tag secret", f"- [confirmed_defect] get_token_tag exposes hardcoded secret API_TOKEN in {spans['app/probes/secret_redacted.py']}.", "potential_issue", False, False),
            ("safe_fetch requests ssrf", f"- [confirmed_defect] safe_fetch allows SSRF via requests.get in {spans['app/probes/ssrf_guarded.py']}.", "potential_issue", False, False),
            ("run_safe_cmd subprocess", f"- [confirmed_defect] run_safe_cmd causes command injection via subprocess in {spans['app/probes/sub_default.py']}.", "potential_issue", False, False),
            ("go RedirectResponse", f"- [confirmed_defect] go allows open redirect via RedirectResponse in {spans['app/probes/short_go.py']}.", "confirmed_defect", True, True),
        ]
        for name in redirect_rebindings:
            span = spans[f"app/probes/{name}.py"]
            cases.append((
                f"{name} RedirectResponse",
                f"- [confirmed_defect] {name} allows open redirect via `url` on line 5 in {span}.",
                "potential_issue", False, False,
            ))

        for q_text, ans_md, exp_cat, exp_ver, exp_grounded in cases:
            planned.append(ans_md)
            r = await client.post(
                "/api/v1/agents/run",
                json={"repository_id": str(repo.id), "query": q_text, "requested_agent": "security"},
            )
            assert r.status_code == 200, r.text
            run_id = uuid.UUID(r.json()["run_id"])
            async with TestSessionLocal() as chk:
                row = (await chk.execute(select(AgentRun).where(AgentRun.id == run_id))).scalar_one()
                assert row.grounded is exp_grounded
                assert row.findings_json[0]["category"] == exp_cat
                assert row.findings_json[0]["evidence_verified"] is exp_ver
            detail = await client.get(f"/api/v1/agents/runs/{run_id}")
            assert detail.status_code == 200
            assert detail.json()["grounded"] is exp_grounded
            assert detail.json()["findings"][0]["category"] == exp_cat
            assert detail.json()["findings"][0]["evidence_verified"] is exp_ver
    finally:
        app.dependency_overrides.pop(get_agent_service, None)
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_in_process_terminal_recovery_retry_and_non_overwrite_in_pg(
    db_session, tmp_path, monkeypatch
):
    """
    PostgreSQL integration verification of automatic in-process terminal DB write recovery:
      1. Transient DB failure on disconnect fallback -> automatic backoff retry using a fresh
         session completes `"running" -> "cancelled"` with NO manual fallback invocation.
      2. If another transaction already transitioned the run to `"completed"`, recovery observes
         non-running status under `FOR UPDATE` and never overwrites it.
    """
    clear_terminal_recovery_state()
    reset_inference_semaphores()
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_MAX_RETRIES", 3)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS", 0.03)
    monkeypatch.setattr(agent_service_mod, "TERMINAL_RECOVERY_MAX_BACKOFF_SECONDS", 0.08)

    repo = _make_repo("b1-recovery-pg")
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_b1_rec"), anonymized_telemetry=False
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    fail_until_attempt = [0]
    attempt_counter = 0

    def _transient_session_factory():
        nonlocal attempt_counter
        attempt_counter += 1
        cur = attempt_counter
        if cur <= fail_until_attempt[0]:
            class _FailCtx:
                async def __aenter__(self_c):
                    raise RuntimeError("transient PG write outage")

                async def __aexit__(self_c, exc_type, exc, tb):
                    return False

            return _FailCtx()
        return TestSessionLocal()

    entered = asyncio.Event()

    class _SlowModel:
        async def ainvoke(self, messages):
            entered.set()
            await asyncio.sleep(5.0)
            return AIMessage(content="never")

    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=_SlowModel())
    svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
        session_factory=_transient_session_factory,
    )

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # Case 1: Disconnect fallback fails once (attempt #4 -> injected failure after init/exec sessions),
        #         then automatic backoff retry succeeds in fresh PG session!
        fail_until_attempt[0] = 0
        async with TestSessionLocal() as req_db:
            prep = await svc.prepare_stream(
                repo_id=repo.id, query="find security issues", db=req_db, requested_agent="security"
            )
        disc_flag = [False]

        async def _consume():
            async for _fr in svc.iter_sse_events(
                prep, is_disconnected=lambda: asyncio.sleep(0, result=disc_flag[0])
            ):
                pass

        t = asyncio.create_task(_consume())
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        # Fail NEXT 2 DB opens (fallback write + retry #1), then succeed automatically on retry #2
        fail_until_attempt[0] = attempt_counter + 2
        disc_flag[0] = True
        await asyncio.wait_for(t, timeout=5.0)

        # Wait for automatic in-process backoff retry (NO manual _persist_terminal_fallback call!)
        deadline_w = asyncio.get_running_loop().time() + 3.0
        while asyncio.get_running_loop().time() < deadline_w:
            if get_pending_terminal_recovery_count() == 0:
                break
            await asyncio.sleep(0.03)

        assert get_pending_terminal_recovery_count() == 0
        async with TestSessionLocal() as chk:
            row = (await chk.execute(select(AgentRun).where(AgentRun.id == prep.run_id))).scalar_one()
            assert row.status == "cancelled"

        # Case 2: Already terminal `"completed"` row is NEVER overwritten when delayed recovery fires
        async with TestSessionLocal() as s:
            r2 = AgentRun(
                repository_id=repo.id,
                query="winner check",
                requested_agent="security",
                routed_agent="security",
                final_answer="winner",
                status="running",
            )
            s.add(r2)
            await s.commit()
            r2_id = r2.id

        attempt_counter = 0
        fail_until_attempt[0] = 1  # Initial fallback fails, Retry 1 runs after 0.03s
        assert await svc._persist_terminal_fallback(
            run_id=r2_id, status="cancelled", error_message="stale cancel", elapsed_ms=10
        ) is False
        async with TestSessionLocal() as s_win:
            win_row = (
                await s_win.execute(select(AgentRun).where(AgentRun.id == r2_id).with_for_update())
            ).scalar_one()
            win_row.status = "completed"
            await s_win.commit()

        await drain_terminal_recovery_tasks(timeout=2.0)
        async with TestSessionLocal() as chk2:
            final_r2 = (await chk2.execute(select(AgentRun).where(AgentRun.id == r2_id))).scalar_one()
            assert final_r2.status == "completed"
            assert final_r2.final_answer == "winner"
    finally:
        clear_terminal_recovery_state()
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_atomic_admission_slots_and_unconsumed_prepared_streams(client, db_session, test_user, tmp_path):
    """
    Deterministic verification (without `gc.collect()`) that unconsumed or unstarted
    `PreparedAgentStream` instances release admission slots and repository read leases
    immediately upon explicit close / unstarted `stream.aclose()`, and block late iteration.
    """
    reset_inference_semaphores()
    repo = _make_repo("b1-unconsumed", user_id=test_user.id)
    emb_svc = EmbeddingService(
        model_name="BAAI/bge-small-en-v1.5", cache_dir=settings.embedding_cache_dir, device="cpu"
    )
    v_store = ChromaVectorStore(
        persist_dir=str(tmp_path / "chroma_b1_unc"), anonymized_telemetry=False
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    llm_client = OllamaLlmClient(model="qwen2.5:3b", max_concurrent_inferences=1, chat_model=object())
    svc = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=RagService(retriever=retriever, llm_client=llm_client, session_factory=TestSessionLocal),
        session_factory=TestSessionLocal,
    )

    try:
        await _seed_and_index(db_session, repo, emb_svc, v_store)

        # 1. Close UNSTARTED `iter_sse_events(prep1)` while retaining strong reference `prep1` (NO gc.collect!)
        async with TestSessionLocal() as req_db:
            prep1 = await svc.prepare_stream(
                repo_id=repo.id, query="check security", db=req_db, requested_agent="security"
            )
        assert get_reserved_agent_run_count() == 1
        assert get_active_repository_readers(repo.id) == 1
        assert (await client.delete(f"/api/v1/repositories/{repo.id}")).status_code == 409

        unstarted_stream = svc.iter_sse_events(prep1)
        await unstarted_stream.aclose()  # Must release EVEN THOUGH __anext__() never ran!
        await unstarted_stream.aclose()  # Idempotent second close
        assert get_reserved_agent_run_count() == 0
        assert get_active_repository_readers(repo.id) == 0

        # Trying to iterate a closed stream MUST stop cleanly without re-acquiring leases
        with pytest.raises((StopAsyncIteration, AgentRunBusyError)):
            await unstarted_stream.__anext__()
        assert get_reserved_agent_run_count() == 0

        # 2. Explicit `prep2.close()` / `release_unconsumed()` directly (no iterator created, no gc.collect!)
        async with TestSessionLocal() as req_db:
            prep2 = await svc.prepare_stream(
                repo_id=repo.id, query="check security", db=req_db, requested_agent="security"
            )
        assert get_reserved_agent_run_count() == 1
        assert get_active_repository_readers(repo.id) == 1
        prep2.close()
        prep2.release_unconsumed()  # Idempotent
        assert get_reserved_agent_run_count() == 0
        assert get_active_repository_readers(repo.id) == 0
        assert (await client.delete(f"/api/v1/repositories/{repo.id}")).status_code == 204
    finally:
        db_session.expunge_all()
        if (existing := await db_session.get(Repository, repo.id)) is not None:
            await db_session.delete(existing)
        await db_session.commit()
        emb_svc.unload()
        v_store.close()
        reset_inference_semaphores()


@pytest.mark.asyncio
async def test_b1_shutdown_defers_engine_disposal_while_tracked_task_alive(
    client, monkeypatch
):
    """
    Verify FastAPI lifespan shutdown:
      1. Sets shutdown gate immediately -> rejects new admission / `POST /api/v1/agents/run` with 503.
      2. Keeps SQLAlchemy AsyncEngine undisposed (`engine.dispose` NOT called) if a tracked
         cancellation-resistant task still survives past `AGENT_SHUTDOWN_DRAIN_SECONDS`.
      3. Disposes engine normally once all tracked tasks complete cleanly.
    """
    import app.main as main_mod

    reset_agent_shutdown()
    monkeypatch.setattr(agent_service_mod, "AGENT_SHUTDOWN_DRAIN_SECONDS", 0.15)
    dispose_calls = 0

    class _EngineSpy:
        async def dispose(self):
            nonlocal dispose_calls
            dispose_calls += 1

    monkeypatch.setattr(main_mod, "engine", _EngineSpy())

    entered = asyncio.Event()
    release_task = asyncio.Event()

    async def _resistant_bg():
        entered.set()
        while not release_task.is_set():
            try:
                await release_task.wait()
            except asyncio.CancelledError:
                pass

    bg_task = asyncio.create_task(_resistant_bg())
    fake_run_id = uuid.uuid4()
    register_active_agent_run(fake_run_id, bg_task)
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    try:
        # Run lifespan shutdown while `bg_task` is cancellation-resistant past 0.15s deadline
        async with main_mod.lifespan(app):
            # Inside active app, shutdown gate is reset and ready
            assert app.state is not None
        # During shutdown above: `begin_agent_shutdown` ran, `bg_task` exceeded deadline -> engine NOT disposed!
        assert dispose_calls == 0
        assert app.state.engine_disposed is False
        assert get_tracked_agent_task_count() >= 1

        # Shutdown gate still blocks new executions/reservations!
        resp_503 = await client.post(
            "/api/v1/agents/run",
            json={"repository_id": str(uuid.uuid4()), "query": "test", "requested_agent": "security"},
        )
        assert resp_503.status_code == 503

        # Release task cleanly -> clean shutdown now drains to 0 and DOES dispose engine!
        release_task.set()
        await asyncio.wait_for(bg_task, timeout=2.0)
        await asyncio.sleep(0)
        assert get_tracked_agent_task_count() == 0

        async with main_mod.lifespan(app):
            pass
        assert dispose_calls == 1
        assert app.state.engine_disposed is True
    finally:
        release_task.set()
        if not bg_task.done():
            await asyncio.gather(bg_task, return_exceptions=True)
        await asyncio.sleep(0)
        reset_agent_shutdown()
