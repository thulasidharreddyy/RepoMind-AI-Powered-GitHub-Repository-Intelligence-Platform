"""Cancelling an agent must not invalidate an in-flight vector read."""

import asyncio
import threading
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
import pytest

from app import main
from app.embeddings import embedding_service
from app.rag.retriever import CodeRetriever
from app.services import agent_service, concurrency
from app.vector_store import chroma_store
from tests.unit.test_phase6_shutdown import _mock_startup
from tests.unit.test_phase6_sse_response import _Exchange, SCOPE

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("method,stage", [
    ("run_agent", "count"),
    ("prepare_stream", "count"),
    ("run_agent", "embed"),
    ("run_agent", "query"),
    ("stream", "query"),
])
async def test_cancelled_agent_retains_live_vector_read(monkeypatch, method, stage):
    _mock_startup(monkeypatch)
    monkeypatch.setattr(agent_service, "AGENT_SHUTDOWN_DRAIN_SECONDS", 0.08)
    monkeypatch.setattr(agent_service, "SSE_TASK_DRAIN_TIMEOUT", 0.05)
    app = FastAPI()
    ex = _Exchange()
    repo = ex.db.repo
    repo.embedding_status = "ready"
    ex.db.get = AsyncMock(return_value=repo)
    entered, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def read(operation, result):
        if stage == operation:
            loop.call_soon_threadsafe(entered.set)
            try:
                assert release.wait(timeout=5)
            finally:
                loop.call_soon_threadsafe(finished.set)
        return result

    store = Mock()
    store.count_vectors.side_effect = lambda _: read("count", 1)
    store.query_similar.side_effect = lambda *args: read("query", [])
    embeddings = Mock()
    embeddings.embed_query.side_effect = lambda _: read("embed", [1.0])
    embeddings.aembed_query = lambda q: embedding_service.EmbeddingService.aembed_query(embeddings, q)
    monkeypatch.setattr(chroma_store, "_default_vector_store", store)
    monkeypatch.setattr(embedding_service, "_default_embedding_service", embeddings)
    ex.service.retriever = CodeRetriever(embedding_service=embeddings, vector_store=store)

    async def question(**kwargs):
        await ex.service.retriever.retrieve(
            repo_id=repo.id, query=kwargs["query"], db=kwargs["db"],
        )
        pytest.fail("Cancelled retrieval resumed")

    ex.ask_question = question
    try:
        async with main.lifespan(app):
            if method == "stream":
                await ex.prepare()
                request = asyncio.create_task(ex.response(SCOPE, ex.receive, AsyncMock()))
            else:
                request = asyncio.create_task(getattr(ex.service, method)(
                    repo_id=repo.id, query="Explain the project", db=ex.db, requested_agent="general_rag",
                ))
            await asyncio.wait_for(entered.wait(), 2)
            assert concurrency.get_active_repository_readers(repo.id) == 1
            assert concurrency.get_reserved_agent_run_count() == 1
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(request), 1)
            assert concurrency.get_tracked_agent_task_count() > 0
            assert concurrency.get_reserved_agent_run_count() == 1
            with pytest.raises(concurrency.AgentRunBusyError):
                concurrency.reserve_agent_run_slot(max_concurrent=1)
            started = loop.time()

        assert 0.06 <= loop.time() - started < 1
        assert not finished.is_set()
        assert concurrency.get_tracked_agent_task_count() > 0
        assert concurrency.get_reserved_agent_run_count() == 1
        assert concurrency.get_active_repository_readers(repo.id) == 1
        with pytest.raises(concurrency.RepositoryBusyError):
            async with concurrency.acquire_repository_lock(repo.id):
                pytest.fail("Repository mutation must wait for the vector read")
        store.close.assert_not_called()
        embeddings.unload.assert_not_called()
        main.engine.dispose.assert_not_awaited()
    finally:
        release.set()
        if entered.is_set():
            await asyncio.wait_for(finished.wait(), 2)

    async with asyncio.timeout(2):
        while concurrency.get_tracked_agent_task_count():
            await asyncio.sleep(0)
    # A zero drain count must already mean the completed read's leases are free.
    assert concurrency.get_reserved_agent_run_count() == 0
    assert concurrency.get_active_repository_readers(repo.id) == 0
    async with concurrency.acquire_repository_lock(repo.id):
        assert concurrency.get_repository_lock(repo.id).locked()
    await main._shutdown(app)
    store.close.assert_called_once()
    embeddings.unload.assert_called_once()
    main.engine.dispose.assert_awaited_once()


async def test_shutdown_joins_preflight_read_that_finishes_within_budget(monkeypatch):
    _mock_startup(monkeypatch)
    monkeypatch.setattr(agent_service, "AGENT_SHUTDOWN_DRAIN_SECONDS", 2)
    app = FastAPI()
    ex = _Exchange()
    repo = ex.db.repo
    repo.embedding_status = "ready"
    ex.db.get = AsyncMock(return_value=repo)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    events = []

    def count(repo_id):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=5)
        events.append("read finished")
        return 1

    store = Mock(count_vectors=count, close=lambda: events.append("closed"))
    monkeypatch.setattr(chroma_store, "_default_vector_store", store)
    ex.service.retriever = CodeRetriever(embedding_service=Mock(), vector_store=store)
    async with main.lifespan(app):
        request = asyncio.create_task(ex.service.prepare_stream(repo_id=repo.id, query="test", db=ex.db))
        await asyncio.wait_for(entered.wait(), 2)
        shutdown = asyncio.create_task(main._shutdown(app))
        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(request), 1)
            assert not shutdown.done() and not events
            assert concurrency.get_tracked_agent_task_count() == 1
            assert concurrency.get_reserved_agent_run_count() == 1
            assert concurrency.get_active_repository_readers(repo.id) == 1
        finally:
            release.set()
            await asyncio.wait_for(shutdown, 3)
        assert app.state.engine_disposed
        assert events == ["read finished", "closed"]
        assert concurrency.get_tracked_agent_task_count() == 0
        assert concurrency.get_reserved_agent_run_count() == 0
        assert concurrency.get_active_repository_readers(repo.id) == 0
    main.engine.dispose.assert_awaited_once()
