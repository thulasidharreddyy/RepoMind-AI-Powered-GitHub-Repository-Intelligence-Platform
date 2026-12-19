"""Exercise the gap between preparing an SSE response and calling it via ASGI."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import main
from app.api import deps
from app.api.v1.endpoints import agents
from app.database import session as database
from app.services import concurrency
from tests.unit.test_phase6_sse_response import _Exchange

pytestmark = pytest.mark.unit


@pytest.fixture
async def exchange(monkeypatch):
    ex = _Exchange()
    ex.db.close = AsyncMock()
    ex.finish.set()
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: ex.db)
    monkeypatch.setitem(main.app.dependency_overrides, agents.get_agent_service, lambda: ex.service)
    monkeypatch.setitem(main.app.dependency_overrides, deps.get_current_user, lambda: ex.db.user)
    make_stream = ex.service.iter_sse_events

    def capture(prepared, **kwargs):
        # Retain strong references throughout the checks so finalizers cannot help.
        ex.prepared = prepared
        ex.leases = (prepared._admission_lease, prepared._read_lease)
        for lease in ex.leases:
            lease.release = Mock(wraps=lease.release)
        ex.stream = make_stream(prepared, **kwargs)
        return ex.stream

    monkeypatch.setattr(ex.service, "iter_sse_events", capture)
    try:
        yield ex
    finally:
        if hasattr(ex, "stream"):
            await ex.stream.aclose()


async def _post(ex, *, propagate=True):
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=propagate)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        payload = {
            "repository_id": str(ex.db.repo.id),
            "query": "Explain the project",
            "requested_agent": "general_rag",
        }
        before = asyncio.all_tasks()
        try:
            async with asyncio.timeout(3):
                return await client.post("/api/v1/agents/stream", json=payload)
        finally:
            assert asyncio.all_tasks() <= before


async def _check_unstarted(ex):
    ex.check_leases(0)
    assert ex.prepared._closed and not ex.prepared._admission_consumed
    assert concurrency.get_tracked_agent_task_count() == 0
    assert ex.db.run is None and ex.db.commits == []
    assert not ex.running.is_set()
    async with concurrency.acquire_repository_lock(ex.db.repo.id) as lock:
        assert lock.locked()
    await ex.stream.aclose()
    await ex.check_closed()


@pytest.mark.parametrize("propagate", [True, False], ids=["exception", "http-500"])
async def test_failed_session_close_releases_unused_stream(exchange, propagate):
    failure = RuntimeError("session close failed")
    exchange.db.close.side_effect = failure
    if propagate:
        with pytest.raises(RuntimeError) as caught:
            await _post(exchange)
        assert caught.value is failure
    else:
        response = await _post(exchange, propagate=False)
        assert response.status_code == 500
    exchange.db.close.assert_awaited_once()
    await _check_unstarted(exchange)


async def test_overridden_database_dependency_can_also_abort_handoff(exchange, monkeypatch):
    failure = RuntimeError("overridden dependency failed")

    async def override_db():
        yield exchange.db
        exchange.check_leases(1)
        raise failure

    monkeypatch.setitem(main.app.dependency_overrides, agents.get_db, override_db)
    with pytest.raises(RuntimeError) as caught:
        await _post(exchange)
    assert caught.value is failure
    exchange.db.close.assert_not_awaited()
    await _check_unstarted(exchange)


async def test_cancel_during_session_close_releases_unused_stream(exchange):
    closing = asyncio.Event()

    async def block_close():
        closing.set()
        await asyncio.Event().wait()

    exchange.db.close.side_effect = block_close
    request = asyncio.create_task(_post(exchange))
    try:
        await asyncio.wait_for(closing.wait(), timeout=2)
        exchange.check_leases(1)
        with pytest.raises(concurrency.RepositoryBusyError):
            async with concurrency.acquire_repository_lock(exchange.db.repo.id):
                pytest.fail("Exclusive lock granted during preparation")
        request.cancel("cancel during dependency teardown")
        with pytest.raises(asyncio.CancelledError, match="cancel during dependency teardown"):
            await request
        await _check_unstarted(exchange)
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)


async def test_response_construction_failure_releases_unused_stream(exchange, monkeypatch):
    failure = RuntimeError("response construction failed")
    monkeypatch.setattr(agents, "_AgentStreamingResponse", Mock(side_effect=failure))
    with pytest.raises(RuntimeError) as caught:
        await _post(exchange)
    assert caught.value is failure
    exchange.db.close.assert_awaited_once()
    await _check_unstarted(exchange)


async def test_successful_session_close_hands_off_to_sse_response(exchange):
    async def close():
        exchange.check_leases(1)
        assert exchange.db.run is None

    exchange.db.close.side_effect = close
    response = await _post(exchange)
    exchange.db.close.assert_awaited_once()
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: done" in response.text
    assert exchange.db.commits == ["running", "completed"]
    await exchange.check_closed()
