"""Exercise the real agent endpoint, Starlette response and lease counters offline."""

import asyncio
from contextlib import asynccontextmanager
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.api.v1.endpoints.agents import stream_agent_workflow
from app.models.agent_run import AgentRun
from app.models.repository import Repository
from app.schemas.agent import AgentRunRequest
from app.services import agent_service
from app.services.concurrency import (
    AgentRunBusyError,
    ApplicationShuttingDownError,
    begin_agent_shutdown,
    get_active_agent_run_count,
    get_active_repository_readers,
    get_lingering_agent_task_count,
    get_reserved_agent_run_count,
    reset_agent_shutdown,
)

pytestmark = pytest.mark.unit
SCOPE = {"type": "http", "method": "POST", "path": "/api/v1/agents/stream"}


class _Session:
    """Stand in for the repository and run rows without contacting PostgreSQL."""

    def __init__(self):
        self.user_id = uuid4()
        self.user = SimpleNamespace(id=self.user_id, email="sse-unit@example.com", is_active=True)
        self.repo = SimpleNamespace(
            id=uuid4(), user_id=self.user_id, full_name="test/repo", status="ready"
        )
        self.run = None
        self.commits = []
        self.terminal_write = asyncio.Event()
        self.allow_write = asyncio.Event()
        self.allow_write.set()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def __contains__(self, row):
        return False

    async def execute(self, stmt):
        entity = stmt.column_descriptions[0]["entity"]
        assert entity in (Repository, AgentRun)
        row = self.repo if entity is Repository else self.run
        return SimpleNamespace(scalar_one_or_none=lambda: row)

    def add(self, row):
        if isinstance(row, AgentRun):
            self.run = row

    async def commit(self):
        if self.run.status != "running":
            self.terminal_write.set()
            await self.allow_write.wait()
        self.commits.append(self.run.status)

    async def rollback(self):
        pass


class _Exchange:
    def __init__(self):
        self.db = _Session()
        self.running = asyncio.Event()
        self.finish = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.disconnect = asyncio.Event()
        self.sending = asyncio.Event()
        self.resist_cancel = False
        self.service = agent_service.AgentService(
            retriever=SimpleNamespace(
                validate_repository_for_rag=AsyncMock(return_value=(self.db.repo, 1))
            ),
            rag_service=self,
            session_factory=lambda: self.db,
        )

    async def ask_question(self, **kwargs):
        self.running.set()
        try:
            await self.finish.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            if self.resist_cancel:
                await self.finish.wait()
            raise
        return {"answer": "answer", "abstained": False}

    async def receive(self):
        await self.disconnect.wait()
        return {"type": "http.disconnect"}

    async def blocked_send(self, message):
        if message["type"] == "http.response.body":
            await self.running.wait()
            self.sending.set()
            await asyncio.Future()

    async def prepare(self):
        self.response = await stream_agent_workflow(
            AgentRunRequest(
                repository_id=self.db.repo.id,
                query="Explain the project",
                requested_agent="general_rag",
            ),
            Request(SCOPE, receive=self.receive),
            self.db,
            self.service,
            self.db.user,
        )
        self.stream = self.response.body_iterator
        self.prepared = self.stream._prepared
        self.leases = (self.prepared._admission_lease, self.prepared._read_lease)
        for lease in self.leases:
            lease.release = Mock(wraps=lease.release)
        self.check_leases(1)

    def check_leases(self, held):
        assert get_reserved_agent_run_count() == held
        assert get_active_repository_readers(self.db.repo.id) == held
        for lease in self.leases:
            assert lease.release.call_count == 1 - held

    async def check_closed(self):
        assert self.stream._closed
        self.check_leases(0)
        assert get_active_agent_run_count() == get_lingering_agent_task_count() == 0
        await self.stream.aclose()
        await self.stream.aclose()
        self.prepared.close()
        self.check_leases(0)
        with pytest.raises(StopAsyncIteration):
            await anext(self.stream)


@pytest.fixture
async def exchange():
    ex = _Exchange()
    await ex.prepare()
    try:
        yield ex
    finally:
        ex.finish.set()
        ex.db.allow_write.set()
        await ex.stream.aclose()


@pytest.mark.parametrize("initial", [True, False], ids=["headers", "mid-body"])
async def test_send_exception_closes_stream_and_preserves_error(exchange, initial):
    ex = exchange
    failure = OSError("header send failed") if initial else RuntimeError("body send failed")

    async def send(message):
        if initial:
            assert message["type"] == "http.response.start"
        elif message["type"] == "http.response.start":
            return
        else:
            await ex.running.wait()
            assert ex.prepared._admission_lease is ex.prepared._read_lease is None
            ex.check_leases(1)
        raise failure

    with pytest.raises(ExceptionGroup) as caught:
        await asyncio.wait_for(ex.response(SCOPE, ex.receive, send), timeout=2)
    assert caught.value.exceptions == (failure,)
    assert ex.cancelled.is_set() is (not initial)
    assert ex.db.commits == ([] if initial else ["running", "cancelled"])
    await ex.check_closed()


@pytest.mark.parametrize("resistant", [False, True])
async def test_disconnect_during_blocked_body_send(exchange, monkeypatch, resistant):
    ex = exchange
    ex.resist_cancel = resistant
    monkeypatch.setattr(agent_service, "SSE_TASK_DRAIN_TIMEOUT", 0.05)
    task = asyncio.create_task(ex.response(SCOPE, ex.receive, ex.blocked_send))
    await asyncio.wait_for(ex.sending.wait(), timeout=2)
    ex.prepared.release_unconsumed()
    ex.check_leases(1)
    ex.disconnect.set()
    await asyncio.wait_for(task, timeout=2)
    assert ex.cancelled.is_set()
    assert ex.db.commits == ["running", "cancelled"]
    if resistant:
        ex.check_leases(1)
        assert get_active_agent_run_count() == get_lingering_agent_task_count() == 1
        ex.finish.set()
        async with asyncio.timeout(2):
            while get_reserved_agent_run_count():
                await asyncio.sleep(0)
    await ex.check_closed()


async def test_repeated_request_cancellation_during_stream_cleanup(exchange):
    ex = exchange
    ex.db.allow_write.clear()
    task = asyncio.create_task(ex.response(SCOPE, ex.receive, ex.blocked_send))
    await asyncio.wait_for(ex.sending.wait(), timeout=2)
    task.cancel()
    await asyncio.wait_for(ex.db.terminal_write.wait(), timeout=2)
    for _ in range(2):
        task.cancel()
        await asyncio.sleep(0)
    ex.db.allow_write.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert ex.db.commits == ["running", "cancelled"]
    await ex.check_closed()


async def test_disconnect_while_awaiting_next_event_finishes_terminal_write(exchange):
    ex = exchange
    ex.db.allow_write.clear()
    step_sent = asyncio.Event()

    async def send(message):
        if b"event: step" in message.get("body", b""):
            step_sent.set()

    task = asyncio.create_task(ex.response(SCOPE, ex.receive, send))
    await asyncio.wait_for(step_sent.wait(), timeout=2)
    await asyncio.wait_for(ex.running.wait(), timeout=2)
    ex.disconnect.set()
    await asyncio.wait_for(ex.db.terminal_write.wait(), timeout=2)
    ex.db.allow_write.set()
    await asyncio.wait_for(task, timeout=2)
    assert ex.cancelled.is_set()
    assert ex.db.commits == ["running", "cancelled"]
    await ex.check_closed()


async def test_normal_completion_closes_stream_and_prevents_reuse(exchange):
    ex = exchange
    ex.finish.set()
    send = AsyncMock()
    await asyncio.wait_for(ex.response(SCOPE, ex.receive, send), timeout=2)
    frames = [call.args[0] for call in send.await_args_list]
    assert frames[0]["type"] == "http.response.start"
    assert b"event: done" in frames[-2]["body"]
    assert frames[-1]["more_body"] is False
    assert ex.db.commits == ["running", "completed"]
    await ex.check_closed()
    with pytest.raises(AgentRunBusyError):
        await anext(ex.service.iter_sse_events(ex.prepared))
    assert ex.db.commits == ["running", "completed"]
    ex.check_leases(0)


async def test_shutdown_after_preparation_prevents_first_iteration(exchange):
    ex = exchange
    begin_agent_shutdown()
    try:
        with pytest.raises(ApplicationShuttingDownError):
            await anext(ex.stream)
        assert ex.db.commits == []
        await ex.check_closed()
    finally:
        reset_agent_shutdown()


@pytest.mark.parametrize("first", ["deadline", "shutdown"])
async def test_disconnect_during_resistant_child_cancellation(exchange, monkeypatch, first):
    """A second cancellation must not separate a live operation from its owner."""
    from app import main
    from app.services import concurrency

    ex = exchange
    app = SimpleNamespace(state=SimpleNamespace(shutdown_lock=asyncio.Lock(), engine_disposed=False))
    monkeypatch.setattr(main, "engine", Mock(dispose=AsyncMock()))
    monkeypatch.setattr(agent_service, "AGENT_SHUTDOWN_DRAIN_SECONDS", 0.1)
    monkeypatch.setattr(agent_service, "SSE_TASK_DRAIN_TIMEOUT", 0.05)
    if first == "deadline":
        ex.prepared.deadline_monotonic = time.monotonic() + 1

    sessions = set()
    child = None

    @asynccontextmanager
    async def session():
        owner = asyncio.current_task()
        sessions.add(owner)
        try:
            yield ex.db
        finally:
            sessions.remove(owner)

    async def resistant_question(**kwargs):
        nonlocal child
        child = asyncio.current_task()
        ex.running.set()
        while not ex.finish.is_set():
            try:
                await ex.finish.wait()
            except asyncio.CancelledError:
                ex.cancelled.set()
        raise asyncio.CancelledError

    async def check_protected():
        assert not child.done()
        ex.check_leases(1)
        assert concurrency.get_tracked_agent_task_count() > 0
        assert pipeline in sessions
        main.engine.dispose.assert_not_awaited()
        with pytest.raises(concurrency.RepositoryBusyError):
            async with concurrency.acquire_repository_lock(ex.db.repo.id):
                pytest.fail("Exclusive access granted while the operation is still running")

    monkeypatch.setattr(ex.service, "_session_factory", session)
    monkeypatch.setattr(ex, "ask_question", resistant_question)
    response = asyncio.create_task(ex.response(SCOPE, ex.receive, ex.blocked_send))
    shutdown = None
    try:
        await asyncio.wait_for(ex.sending.wait(), timeout=2)
        pipeline, = sessions
        if first == "shutdown":
            shutdown = asyncio.create_task(main._shutdown(app))
        await asyncio.wait_for(ex.cancelled.wait(), timeout=2)
        await check_protected()
        ex.disconnect.set()
        await asyncio.wait_for(response, timeout=2)
        await check_protected()
        for _ in range(2):
            pipeline.cancel()
            await asyncio.sleep(0)
            await check_protected()
        if shutdown is None:
            shutdown = asyncio.create_task(main._shutdown(app))
        await asyncio.wait_for(shutdown, timeout=2)
        await check_protected()
        assert not app.state.engine_disposed
        assert ex.db.commits == ["running", "cancelled"]
    finally:
        ex.disconnect.set()
        ex.finish.set()
        pending = [task for task in (response, shutdown, child, *sessions) if task is not None]
        await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=2)
        reset_agent_shutdown()

    assert child.done() and pipeline.done() and not sessions
    assert not agent_service.pending_terminal_tasks()
    assert concurrency.get_tracked_agent_task_count() == 0
    await ex.check_closed()
    async with concurrency.acquire_repository_lock(ex.db.repo.id):
        assert child.done()


@pytest.mark.parametrize("stage", ["model", "session_close"])
async def test_disconnect_owns_nested_work_through_shutdown(exchange, monkeypatch, stage):
    from sqlalchemy.ext.asyncio import AsyncSession
    from app import main
    from app.rag.llm_client import OllamaLlmClient
    from app.services import concurrency

    ex = exchange
    waiting = asyncio.Event()
    child = None
    application = SimpleNamespace(state=SimpleNamespace(shutdown_lock=asyncio.Lock(), engine_disposed=False))
    monkeypatch.setattr(main, "engine", Mock(dispose=AsyncMock()))
    monkeypatch.setattr(agent_service, "AGENT_SHUTDOWN_DRAIN_SECONDS", 0.08)
    monkeypatch.setattr(agent_service, "SSE_TASK_DRAIN_TIMEOUT", 0.05)

    if stage == "model":
        async def invoke(messages):
            nonlocal child
            child = asyncio.current_task()
            ex.running.set()
            while not ex.finish.is_set():
                try:
                    await ex.finish.wait()
                except asyncio.CancelledError:
                    waiting.set()
            raise asyncio.CancelledError

        client = OllamaLlmClient(chat_model=SimpleNamespace(ainvoke=invoke), max_concurrent_inferences=1)
        client.timeout = 0.1

        async def question(**kwargs):
            return await client.acomplete([])

        monkeypatch.setattr(ex, "ask_question", question)
    else:
        class ExecutionSession(_Session):
            __aexit__ = AsyncSession.__aexit__

            async def close(self):
                nonlocal child
                child = asyncio.current_task()
                waiting.set()
                await ex.finish.wait()

        session = ExecutionSession()
        session.repo = ex.db.repo
        sessions = iter([ex.db, session])
        monkeypatch.setattr(ex.service, "_session_factory", lambda: next(sessions, ex.db))
        ex.prepared.deadline_monotonic = time.monotonic() + 0.3

    response = asyncio.create_task(ex.response(SCOPE, ex.receive, ex.blocked_send))
    try:
        await asyncio.wait_for(ex.sending.wait(), 2)
        await asyncio.wait_for(waiting.wait(), 2)
        ex.disconnect.set()
        await asyncio.wait_for(response, 2)
        owner, = concurrency._tracked_agent_tasks()
        for _ in range(2):
            owner.cancel()
            await asyncio.sleep(0)
        await asyncio.wait_for(main._shutdown(application), 2)
        assert not child.done() and not owner.done()
        assert concurrency.get_tracked_agent_task_count() == 1
        ex.check_leases(1)
        main.engine.dispose.assert_not_awaited()
        if stage == "model":
            assert concurrency.get_inference_semaphore(1).locked()
        with pytest.raises(concurrency.RepositoryBusyError):
            async with concurrency.acquire_repository_lock(ex.db.repo.id):
                pytest.fail("Exclusive repository access granted during child work")
    finally:
        ex.finish.set()
        ex.disconnect.set()
        await asyncio.gather(response, *concurrency._tracked_agent_tasks(), return_exceptions=True)
        reset_agent_shutdown()

    assert child.done() and owner.done()
    assert not concurrency.get_inference_semaphore(1).locked()
    await ex.check_closed()
    async with concurrency.acquire_repository_lock(ex.db.repo.id) as lock:
        assert lock.locked()
