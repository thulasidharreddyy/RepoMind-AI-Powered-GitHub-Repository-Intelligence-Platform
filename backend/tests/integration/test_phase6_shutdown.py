"""PostgreSQL restart reconciliation and concurrent terminal ownership."""

import asyncio
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

import app.main as main
from app.database import session as database
from app.models.agent_run import AgentRun
from app.models.repository import Repository
from app.services import agent_service
from app.services.agent_service import AgentService
from tests.integration.conftest import TestSessionLocal, test_engine


pytestmark = pytest.mark.integration


async def _interrupted_worker(repo_id):
    """Run in a child process. Use a real first commit and simulate losing terminal writes."""
    database.engine = main.engine = test_engine
    database.AsyncSessionLocal = TestSessionLocal
    agent_service.AGENT_SHUTDOWN_DRAIN_SECONDS = 0.5
    processing, retrying = asyncio.Event(), asyncio.Event()

    async def route(**kwargs):
        processing.set()
        await asyncio.Event().wait()

    async def terminal_write(**kwargs):
        if agent_service.get_pending_terminal_recovery_count() == 0:
            raise RuntimeError("simulated terminal DB outage")
        retrying.set()
        await asyncio.Event().wait()

    agent_service.route_user_request = route
    agent_service._execute_terminal_row_write = terminal_write
    async with TestSessionLocal() as db:
        repo = await db.get(Repository, repo_id)
        svc = AgentService(
            retriever=Mock(validate_repository_for_rag=AsyncMock(return_value=(repo, 1))),
            llm_client=Mock(model="test"), rag_service=Mock(), session_factory=TestSessionLocal,
        )
        async with main.lifespan(main.app):
            task = asyncio.create_task(svc.run_agent(repo_id=repo_id, query="interrupted run", db=db))
            await asyncio.wait_for(processing.wait(), timeout=5)
        assert task.cancelled() and retrying.is_set()
        assert not main.app.state.engine_disposed
        assert agent_service.get_pending_terminal_recovery_count() == 1
    # asyncio.run now tears down this loop, including the outstanding retry.


async def test_startup_recovers_only_running_markers_after_concurrent_completion(db_session, monkeypatch):
    """A completion committed while startup waits on its row must survive recovery."""
    monkeypatch.setattr(main, "engine", test_engine)
    repo_id = uuid4()
    repo = Repository(
        id=repo_id, owner="shutdown", name="test", full_name=f"shutdown/{repo_id}",
        url=f"https://github.com/shutdown/{repo_id}", status="ready",
    )
    db_session.add(repo)
    await db_session.commit()
    child = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", (
            "import asyncio, sys, uuid; "
            "from tests.integration.test_phase6_shutdown import _interrupted_worker; "
            "asyncio.run(_interrupted_worker(uuid.UUID(sys.argv[1])))"
        ), str(repo_id)],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=30,
    )
    assert child.returncode == 0
    interrupted = (await db_session.execute(
        select(AgentRun.id).where(AgentRun.repository_id == repo_id, AgentRun.status == "running")
    )).scalar_one()
    racing, terminal = uuid4(), uuid4()
    for run_id, status in ((racing, "running"), (terminal, "cancelled")):
        db_session.add(AgentRun(
            id=run_id, repository_id=repo_id, query="test", routed_agent="security", status=status,
        ))
    await db_session.commit()

    started = asyncio.Event()
    recover = AgentService.recover_interrupted_runs

    async def observe_startup(session):
        started.set()
        return await recover(session)

    async def restart():
        async with main.lifespan(main.app):
            async with TestSessionLocal() as check:
                failed = await check.get(AgentRun, interrupted)
                assert failed.status == "failed" and failed.completed_at is not None
                assert "restart" in failed.error_message
                assert not failed.grounded and failed.grounding_status == "ungrounded"
                winner = await check.get(AgentRun, racing)
                assert winner.status == "completed" and winner.final_answer == "committed answer"
                assert (await check.get(AgentRun, terminal)).status == "cancelled"
                assert await recover(check) == 0

    monkeypatch.setattr(AgentService, "recover_interrupted_runs", staticmethod(observe_startup))
    startup = None
    try:
        async with TestSessionLocal() as writer:
            row = await writer.scalar(select(AgentRun).where(AgentRun.id == racing).with_for_update())
            row.status = "completed"
            row.final_answer = "committed answer"
            await writer.flush()
            startup = asyncio.create_task(restart())
            await asyncio.wait_for(started.wait(), timeout=5)
            done, _ = await asyncio.wait({startup}, timeout=0.1)
            assert not done, "Recovery must wait for the in-flight terminal transaction"
            await writer.commit()
        await asyncio.wait_for(startup, timeout=5)
    finally:
        if startup is not None and not startup.done():
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
        await db_session.delete(repo)
        await db_session.commit()
