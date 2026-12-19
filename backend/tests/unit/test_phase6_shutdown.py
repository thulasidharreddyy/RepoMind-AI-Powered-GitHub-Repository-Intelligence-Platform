"""Agent startup and bounded shutdown, including a real process and event-loop boundary."""

import asyncio
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
import pytest

import app.main as main
from app.database import session as database
from app.services import agent_service as service
from app.services import concurrency
from app.services.repository_service import RepositoryService


pytestmark = pytest.mark.unit


def _mock_startup(monkeypatch):
    """Exercise real agent recovery without PostgreSQL or repository storage."""
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = Mock()
    session.execute.return_value.scalars.return_value.all.return_value = []
    monkeypatch.setattr(database, "AsyncSessionLocal", Mock(return_value=session))
    monkeypatch.setattr(main, "check_database_connection", AsyncMock(return_value={"status": "connected"}))
    monkeypatch.setattr(main, "engine", Mock(dispose=AsyncMock()))
    monkeypatch.setattr(RepositoryService, "recover_interrupted_ingestions", AsyncMock(return_value=0))
    monkeypatch.setattr(RepositoryService, "recover_pending_deletions", AsyncMock(return_value={"completed": 0, "failed": 0}))


@pytest.fixture
def application(monkeypatch):
    _mock_startup(monkeypatch)
    monkeypatch.setattr(service, "AGENT_SHUTDOWN_DRAIN_SECONDS", 0.5)
    return FastAPI()


async def test_startup_opens_admission_only_after_recovery_commit(application):
    session = database.AsyncSessionLocal.return_value
    session.execute.return_value.scalars.return_value.all.return_value = [uuid4()]

    async def commit():
        with pytest.raises(concurrency.ApplicationShuttingDownError):
            concurrency.reserve_agent_run_slot()

    session.commit.side_effect = commit
    async with main.lifespan(application):
        session.commit.assert_awaited_once()
        session.__aexit__.assert_awaited_once()
        lease = concurrency.reserve_agent_run_slot()
        lease.release()
    assert concurrency.get_reserved_agent_run_count() == 0
    main.engine.dispose.assert_awaited_once()


@pytest.mark.parametrize("operation", ["execute", "commit"])
async def test_startup_recovery_failure_blocks_readiness_and_admission(application, monkeypatch, operation):
    monkeypatch.setattr(main, "logger", Mock())
    session = database.AsyncSessionLocal.return_value
    session.execute.return_value.scalars.return_value.all.return_value = [uuid4()]
    failure = RuntimeError("recovery transaction failed")
    getattr(session, operation).side_effect = failure

    with pytest.raises(RuntimeError) as raised:
        async with main.lifespan(application):
            pytest.fail("Startup accepted traffic after failed reconciliation")
    assert raised.value is failure
    main.logger.error.assert_any_call("agent_run_recovery_check_failed", exc_type="RuntimeError")
    assert all(call.args[0] != "repomind_ready" for call in main.logger.info.call_args_list)
    session.__aexit__.assert_awaited_once()
    main.engine.dispose.assert_awaited_once()

    svc = service.AgentService(retriever=Mock(), llm_client=Mock(), rag_service=Mock())
    for method in (svc.run_agent, svc.prepare_stream):
        with pytest.raises(concurrency.ApplicationShuttingDownError):
            await method(repo_id=uuid4(), query="test", db=AsyncMock())
    assert concurrency.get_reserved_agent_run_count() == 0


async def test_startup_cannot_skip_reconciliation_when_database_is_offline(application):
    main.check_database_connection.return_value = {"status": "disconnected"}
    with pytest.raises(RuntimeError, match="reconcile interrupted agent runs"):
        async with main.lifespan(application):
            pytest.fail("Startup accepted traffic without a database")
    database.AsyncSessionLocal.assert_not_called()
    with pytest.raises(concurrency.ApplicationShuttingDownError):
        concurrency.reserve_agent_run_slot()


@pytest.mark.parametrize("method", ["run_agent", "prepare_stream"])
async def test_shutdown_owns_preflight_before_a_run_row_exists(application, method):
    entered = asyncio.Event()

    async def preflight(repo_id, db):
        entered.set()
        await asyncio.Event().wait()

    repo_id, db = uuid4(), AsyncMock()
    svc = service.AgentService(
        retriever=Mock(validate_repository_for_rag=preflight), llm_client=Mock(), rag_service=Mock(),
    )
    async with main.lifespan(application):
        task = asyncio.create_task(getattr(svc, method)(repo_id=repo_id, query="test", db=db))
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert concurrency.get_tracked_agent_task_count() == 1
    assert task.cancelled()
    assert concurrency.get_reserved_agent_run_count() == 0
    assert concurrency.get_active_repository_readers(repo_id) == 0
    db.commit.assert_not_awaited()
    main.engine.dispose.assert_awaited_once()


async def test_shutdown_drains_first_write_and_retry_created_during_cancellation(application, monkeypatch):
    first_write, release_write = asyncio.Event(), asyncio.Event()
    attempts = []

    async def write(**kwargs):
        assert not main.engine.dispose.called
        attempts.append(kwargs["run_id"])
        if len(attempts) == 1:
            first_write.set()
            await release_write.wait()
            raise RuntimeError("transient database failure")
        return True

    async def execution():
        try:
            await asyncio.Event().wait()
        finally:
            with pytest.raises(concurrency.ApplicationShuttingDownError):
                concurrency.reserve_agent_run_slot()
            release_write.set()

    monkeypatch.setattr(service, "_execute_terminal_row_write", write)
    monkeypatch.setattr(service, "TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS", 60)
    svc = service.AgentService(retriever=Mock(), llm_client=Mock(), rag_service=Mock())
    options = dict(run_id=uuid4(), status="cancelled", error_message="interrupted", elapsed_ms=1)
    async with main.lifespan(application):
        active = asyncio.create_task(execution())
        concurrency.register_active_agent_run(uuid4(), active)
        fallback = asyncio.create_task(svc._persist_terminal_fallback(**options))
        await asyncio.wait_for(first_write.wait(), timeout=1)
        assert len(service.pending_terminal_tasks()) == 1
    assert active.cancelled()
    assert await fallback is False
    assert attempts == [options["run_id"]] * 2
    assert not service.pending_terminal_tasks()
    await main._shutdown(application)
    main.engine.dispose.assert_awaited_once()
    # A response returning late from send must never reopen the disposed pool.
    assert await svc._persist_terminal_fallback(**options) is False
    assert len(attempts) == 2


async def test_shutdown_drain_failure_preserves_resources_and_original_exception(application, monkeypatch):
    monkeypatch.setattr(main, "drain_all_agent_tasks", AsyncMock(side_effect=RuntimeError("drain failed")))
    with pytest.raises(ValueError, match="lifespan interrupted"):
        async with main.lifespan(application):
            raise ValueError("lifespan interrupted")
    assert concurrency.is_agent_shutdown_in_progress()
    assert not application.state.engine_disposed
    main.engine.dispose.assert_not_awaited()


def _run_interrupted_worker():
    """Resist the lifespan cancellation, then allow asyncio.run to tear down the loop."""
    service.AGENT_SHUTDOWN_DRAIN_SECONDS = 0.05
    service.TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS = 60
    application = FastAPI()

    async def worker():
        resisted, writing = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()

        async def execution():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                resisted.set()
                await asyncio.Event().wait()

        async def blocked_write(**kwargs):
            writing.set()
            await asyncio.Event().wait()

        service._execute_terminal_row_write = blocked_write
        async with main.lifespan(application):
            active = asyncio.create_task(execution())
            concurrency.register_active_agent_run(uuid4(), active)
            service._schedule_terminal_write_recovery(
                run_id=uuid4(), status="cancelled", error_message="cancelled", elapsed_ms=1,
                session_factory=Mock(), initial_error="transient database failure",
            )
            await asyncio.sleep(0)
            started = loop.time()
        assert loop.time() - started < 1.0
        assert resisted.is_set() and writing.is_set()
        assert not active.done() and concurrency.get_tracked_agent_task_count() == 1
        retry, = service.pending_terminal_tasks()
        assert not retry.done()
        assert not application.state.engine_disposed
        with pytest.raises(RuntimeError, match="previous agent tasks"):
            async with main.lifespan(application):
                pytest.fail("A second lifespan must not race the first worker's resources")
        return loop, active, retry

    with pytest.MonkeyPatch.context() as monkeypatch:
        _mock_startup(monkeypatch)
        loop, active, retry = asyncio.run(worker())
        assert loop.is_closed() and active.done() and retry.done()
        main.engine.dispose.assert_not_awaited()


def test_process_exits_after_shutdown_deadline_with_resistant_work_and_pending_retry():
    result = subprocess.run(
        [sys.executable, "-c", "from tests.unit.test_phase6_shutdown import _run_interrupted_worker; _run_interrupted_worker()"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True, timeout=30,
    )
    assert result.returncode == 0
    assert b"Task was destroyed" not in result.stderr
