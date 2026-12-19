"""
RepoMind Services – Phase 6 LangGraph Agent Orchestrator & History Service
==========================================================================
Coordinates repository pre-flight guards, run-wide `AGENT_TIMEOUT_SECONDS` deadline
enforcement across all stages (preflight, routing, evidence gathering, specialists,
follow-up tools, aggregation, and persistence), hybrid routing (`general_rag` bypass
vs. bounded LangGraph specialists), reliable SSE disconnect cancellation, active-run
deletion protection (`409 Conflict`), sanitized public errors, and PostgreSQL history CRUD.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
import uuid
from uuid import UUID
import weakref

from anyio import CancelScope
from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.aggregator import AGENT_ABSTENTION_TEXT
from app.agents.graph import build_agent_graph
from app.agents.router import route_user_request
from app.agents.sanitizer import sanitize_agent_query, sanitize_public_error, sanitize_public_text
from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_EVIDENCE_ONLY,
    GROUNDING_GROUNDED,
    GROUNDING_PARTIAL,
    GROUNDING_UNGROUNDED,
    ROUTE_GENERAL_RAG,
    VALID_REQUESTED_AGENTS,
    AgentState,
    AgentStepTrace,
    SpecialistSourceProvenance,
)
from app.agents.tools import AgentToolkit
from app.core.config import settings
from app.core.logging import get_logger
import app.database.session as db_session_mod
from app.models.agent_run import AgentRun, AgentSourceReference, AgentStepLog
from app.models.conversation import Conversation
from app.models.repository import Repository
from app.rag.llm_client import OllamaLlmClient
from app.rag.prompts import normalize_user_query
from app.rag.retriever import CodeRetriever
from app.rag.tokenizer import ModelTokenCounter
from app.rag.types import LlmServiceError, RagInputError, RetrievedChunk
from app.schemas.agent import normalize_agent_grounding
from app.services.concurrency import (
    DELETING_REPOSITORY_STATUSES,
    AgentAdmissionLease,
    AgentRunBusyError,
    AgentVectorReads,
    RepositoryBusyError,
    RepositoryNotFoundError,
    RepositoryReadLease,
    acquire_repository_read_lease,
    agent_writes_closed,
    ensure_agent_admission_open,
    get_active_agent_run_count,
    is_agent_run_active,
    is_agent_shutdown_in_progress,
    register_active_agent_run,
    register_lingering_agent_task,
    reserve_agent_run_slot,
    unregister_active_agent_run,
)
from app.services.rag_service import ConversationNotFoundError, RagService

logger = get_logger(__name__)


class AgentRunNotFoundError(Exception):
    """Raised when a requested AgentRun UUID does not exist."""


class TerminalTransitionConflictError(Exception):
    """Raised when an AgentRun already transitioned to a terminal state before completion commit."""


class _SseClientDisconnected(Exception):
    """Internal control-flow signal when HTTP client disconnects cleanly during SSE polling."""


TERMINAL_FALLBACK_WRITE_TIMEOUT = 5.0
TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT = 2.0
TERMINAL_RECOVERY_MAX_RETRIES = 4
TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS = 0.25
TERMINAL_RECOVERY_MAX_BACKOFF_SECONDS = 4.0
TERMINAL_RECOVERY_DEADLINE_SECONDS = 30.0
AGENT_SHUTDOWN_DRAIN_SECONDS = 10.0
SSE_TASK_DRAIN_TIMEOUT = 5.0


@dataclass
class PendingTerminalRecovery:
    """In-process retry state for an AgentRun whose initial terminal DB write failed."""

    run_id: UUID
    status: str
    error_message: str
    elapsed_ms: int
    routed_agent: Optional[str]
    routing_reason: Optional[str]
    session_factory: Callable[[], Any]
    attempts: int = 1
    created_monotonic: float = field(default_factory=time.monotonic)
    deadline_monotonic: float = field(
        default_factory=lambda: time.monotonic() + TERMINAL_RECOVERY_DEADLINE_SECONDS
    )
    last_error: Optional[str] = None
    task: Optional["asyncio.Task[None]"] = field(default=None, repr=False, compare=False)
    wake_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)


_PENDING_TERMINAL_RECOVERIES_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[UUID, PendingTerminalRecovery]]" = (
    weakref.WeakKeyDictionary()
)
_TERMINAL_WRITES_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[asyncio.Task]]" = (
    weakref.WeakKeyDictionary()
)
_UNRESOLVED_TERMINAL_RECOVERIES_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[UUID, Dict[str, Any]]]" = (
    weakref.WeakKeyDictionary()
)


async def _execute_terminal_row_write(
    *,
    session_factory: Callable[[], Any],
    run_id: UUID,
    status: str,
    error_message: str,
    elapsed_ms: int,
    routed_agent: Optional[str] = None,
    routing_reason: Optional[str] = None,
) -> bool:
    """
    Atomically transition a single `running` AgentRun to terminal state using a fresh DB
    session and `SELECT ... FOR UPDATE`. Never overwrites an already-terminal run.
    Returns True if the row is now terminal (or absent); raises on DB failure.
    """
    async with _OwnedSession(session_factory()) as cleanup_db:
        row_res = await cleanup_db.execute(
            select(AgentRun).where(AgentRun.id == run_id).with_for_update().execution_options(populate_existing=True)
        )
        run = row_res.scalar_one_or_none()
        if run is None or run.status != "running":
            await cleanup_db.rollback()
            return True
        if routed_agent:
            run.routed_agent = routed_agent
        if routing_reason:
            run.routing_reason = routing_reason
        is_grounded, g_status, is_abstained, ev_avail = normalize_agent_grounding(
            evidence_available=False,
            grounded=False,
            grounding_status=GROUNDING_UNGROUNDED,
            abstained=False,
            status=status,
        )
        run.evidence_available = ev_avail
        run.grounded = is_grounded
        run.grounding_status = g_status
        run.abstained = is_abstained
        run.status = status
        run.error_message = sanitize_public_text(
            error_message, fallback="Agent execution aborted."
        )
        run.total_latency_ms = elapsed_ms
        run.completed_at = datetime.now(timezone.utc)
        await cleanup_db.commit()
    return True


def _record_unresolved_recovery(loop: asyncio.AbstractEventLoop, entry: PendingTerminalRecovery) -> None:
    bucket = _UNRESOLVED_TERMINAL_RECOVERIES_BY_LOOP.get(loop)
    if bucket is None:
        bucket = {}
        _UNRESOLVED_TERMINAL_RECOVERIES_BY_LOOP[loop] = bucket
    if len(bucket) >= 200:
        oldest = next(iter(bucket))
        bucket.pop(oldest, None)
    bucket[entry.run_id] = {
        "run_id": str(entry.run_id),
        "status": entry.status,
        "attempts": entry.attempts,
        "last_error": sanitize_public_text(entry.last_error or "Unknown DB recovery error"),
        "failed_at": datetime.now(timezone.utc).isoformat(),
    }


def _schedule_terminal_write_recovery(
    *,
    run_id: UUID,
    status: str,
    error_message: str,
    elapsed_ms: int,
    session_factory: Callable[[], Any],
    initial_error: str,
    routed_agent: Optional[str] = None,
    routing_reason: Optional[str] = None,
) -> None:
    """
    Register and start an idempotent, deduplicated background recovery task for a failed
    terminal DB write using bounded exponential backoff, retry cap, and deadline.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pending = _PENDING_TERMINAL_RECOVERIES_BY_LOOP.get(loop)
    if pending is None:
        pending = {}
        _PENDING_TERMINAL_RECOVERIES_BY_LOOP[loop] = pending

    if run_id in pending:
        # Deduplicate: a recovery worker is already scheduled/running for this run_id
        return

    entry = PendingTerminalRecovery(
        run_id=run_id,
        status=status,
        error_message=error_message,
        elapsed_ms=elapsed_ms,
        routed_agent=routed_agent,
        routing_reason=routing_reason,
        session_factory=session_factory,
        attempts=1,
        deadline_monotonic=time.monotonic() + float(TERMINAL_RECOVERY_DEADLINE_SECONDS),
        last_error=initial_error,
    )
    pending[run_id] = entry
    if is_agent_shutdown_in_progress():
        # A cancellation handler can schedule its retry after the initial shutdown wakeup.
        entry.wake_event.set()

    async def _worker() -> None:
        try:
            max_retries = max(1, int(TERMINAL_RECOVERY_MAX_RETRIES))
            base_delay = max(0.005, float(TERMINAL_RECOVERY_BASE_BACKOFF_SECONDS))
            max_delay = max(base_delay, float(TERMINAL_RECOVERY_MAX_BACKOFF_SECONDS))

            for retry_idx in range(max_retries):
                remaining = entry.deadline_monotonic - time.monotonic()
                if remaining <= 0.0:
                    break
                delay = min(max_delay, base_delay * (2**retry_idx), remaining)
                if not entry.wake_event.is_set() and delay > 0.0:
                    try:
                        await asyncio.wait_for(entry.wake_event.wait(), timeout=delay)
                    except (asyncio.TimeoutError, TimeoutError):
                        pass

                remaining_after_wait = entry.deadline_monotonic - time.monotonic()
                if remaining_after_wait <= 0.0 and not entry.wake_event.is_set():
                    break

                write_budget = max(
                    0.05,
                    min(float(TERMINAL_FALLBACK_WRITE_TIMEOUT), max(0.25, remaining_after_wait)),
                )
                entry.attempts += 1
                try:
                    await asyncio.wait_for(
                        _execute_terminal_row_write(
                            session_factory=entry.session_factory,
                            run_id=entry.run_id,
                            status=entry.status,
                            error_message=entry.error_message,
                            elapsed_ms=entry.elapsed_ms,
                            routed_agent=entry.routed_agent,
                            routing_reason=entry.routing_reason,
                        ),
                        timeout=write_budget,
                    )
                    logger.info(
                        "agent_terminal_recovery_succeeded",
                        run_id=str(entry.run_id),
                        status=entry.status,
                        attempts=entry.attempts,
                    )
                    return
                except asyncio.CancelledError:
                    entry.last_error = "Recovery worker cancelled before completion."
                    raise
                except Exception as exc:
                    entry.last_error = str(exc)
                    logger.warning(
                        "agent_terminal_recovery_retry_failed",
                        run_id=str(entry.run_id),
                        attempt=entry.attempts,
                        max_attempts=1 + max_retries,
                        error=str(exc),
                    )
                    if entry.wake_event.is_set():
                        # On shutdown wake-flush, clear event so we don't spin without backoff
                        entry.wake_event.clear()

            _record_unresolved_recovery(loop, entry)
            logger.error(
                "agent_terminal_recovery_exhausted",
                run_id=str(entry.run_id),
                target_status=entry.status,
                attempts=entry.attempts,
                last_error=sanitize_public_text(entry.last_error or "Unknown recovery failure"),
            )
        except asyncio.CancelledError:
            _record_unresolved_recovery(loop, entry)
            logger.error(
                "agent_terminal_recovery_cancelled_unresolved",
                run_id=str(entry.run_id),
                target_status=entry.status,
                attempts=entry.attempts,
            )
        finally:
            bucket = _PENDING_TERMINAL_RECOVERIES_BY_LOOP.get(loop)
            if bucket is not None and bucket.get(run_id) is entry:
                bucket.pop(run_id, None)

    entry.task = asyncio.create_task(_worker())


def get_pending_terminal_recovery_count() -> int:
    """Return active count of pending terminal DB write recovery tasks on the current loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    pending = _PENDING_TERMINAL_RECOVERIES_BY_LOOP.get(loop)
    if not pending:
        return 0
    done_ids = [rid for rid, e in pending.items() if e.task is not None and e.task.done()]
    for rid in done_ids:
        pending.pop(rid, None)
    return len(pending)


def get_unresolved_terminal_recoveries() -> List[Dict[str, Any]]:
    """Return copies of unresolved terminal DB recovery records after retry/deadline exhaustion."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return []
    bucket = _UNRESOLVED_TERMINAL_RECOVERIES_BY_LOOP.get(loop)
    if not bucket:
        return []
    return list(bucket.values())


def clear_terminal_recovery_state() -> None:
    """Reset in-memory recovery tracking state cleanly for tests."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pending = _PENDING_TERMINAL_RECOVERIES_BY_LOOP.pop(loop, None)
    if pending:
        for e in pending.values():
            if e.task is not None and not e.task.done() and e.task.cancelling() == 0:
                e.task.cancel()
    _UNRESOLVED_TERMINAL_RECOVERIES_BY_LOOP.pop(loop, None)


def pending_terminal_tasks(*, wake: bool = False) -> set[asyncio.Task]:
    """Include first writes through their handoff to a retry or lingering owner."""
    loop = asyncio.get_running_loop()
    tasks = set(_TERMINAL_WRITES_BY_LOOP.get(loop, ()))
    for entry in _PENDING_TERMINAL_RECOVERIES_BY_LOOP.get(loop, {}).values():
        if wake:
            entry.wake_event.set()
        if entry.task is not None and not entry.task.done():
            tasks.add(entry.task)
    return tasks


async def drain_terminal_recovery_tasks(timeout: float = 5.0) -> int:
    """
    Wake sleeping terminal DB recovery retries to attempt an immediate flush before shutdown
    and wait up to `timeout` seconds. Returns count of recovery tasks STILL unfinished.
    """
    live_tasks = pending_terminal_tasks(wake=True)
    if live_tasks:
        await asyncio.wait(live_tasks, timeout=max(0.0, timeout))
    return len(pending_terminal_tasks())


def _format_sse(event: str, payload: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


def _step_trace_to_dict(step: AgentStepTrace) -> Dict[str, Any]:
    return {
        "id": None,
        "step_index": step.step_index,
        "node_name": step.node_name,
        "agent_name": step.agent_name,
        "tool_name": step.tool_name,
        "tool_args_json": step.tool_args,
        "summary": step.summary,
        "latency_ms": step.latency_ms,
        "status": step.status,
        "created_at": None,
    }


def _provenance_to_agent_source_dict(
    prov: SpecialistSourceProvenance,
    *,
    ref_id: Optional[UUID] = None,
) -> Dict[str, Any]:
    ch = prov.chunk
    return {
        "id": ref_id,
        "code_unit_id": ch.code_unit_id,
        "rank": ch.rank,
        "file_path": ch.file_path,
        "language": ch.language,
        "unit_type": ch.unit_type,
        "symbol_name": ch.symbol_name,
        "start_line": ch.start_line,
        "end_line": ch.end_line,
        "similarity_score": ch.similarity_score,
        "snippet": ch.snippet,
        "cited_in_answer": bool(ch.cited_in_answer),
        "included_in_prompt": bool(ch.included_in_prompt),
        "agent_name": prov.agent_name,
        "source_tool": prov.source_tool,
    }


def _compute_bypass_grounding(
    *,
    abstained: bool,
    chunks: Sequence[RetrievedChunk],
    validated_count: int,
    rejected_citations: Sequence[str],
) -> Tuple[bool, bool, str]:
    """Apply consistent Phase 6 grounding taxonomy to direct `general_rag` bypass outcomes."""
    evidence_avail = (not abstained) and any(bool(c.included_in_prompt) for c in chunks)
    if abstained or not evidence_avail:
        return False, False, GROUNDING_ABSTAINED
    if validated_count == 0:
        return True, False, GROUNDING_UNGROUNDED if rejected_citations else GROUNDING_EVIDENCE_ONLY
    if rejected_citations:
        return True, False, GROUNDING_PARTIAL
    return True, True, GROUNDING_GROUNDED


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        raise asyncio.TimeoutError("Agent run exceeded total deadline.")
    return remaining


async def _join_shielded(cleanup: asyncio.Future[Any]) -> None:
    """Finish cleanup through AnyIO cancellation and repeated native Task.cancel()."""
    cancelled = None
    with CancelScope(shield=True):
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError as exc:
                cancelled = exc
        cleanup.result()
    if cancelled is not None:
        raise cancelled


class _OwnedSession:
    """Keep the owner alive until the session's complete exit protocol returns."""

    def __init__(self, session_context):
        self.context = session_context

    async def __aenter__(self):
        return await self.context.__aenter__()

    async def __aexit__(self, *exc_info):
        cleanup = asyncio.create_task(self.context.__aexit__(*exc_info))
        await _join_shielded(cleanup)
        return cleanup.result()


async def _await_with_deadline(coro: Awaitable[Any], deadline: float) -> Any:
    # wait_for can lose its child when disconnect cancels a timeout's own
    # cancellation wait. Keep the registered owner (and its session) alive
    # until the operation exits. The outer SSE and shutdown drains stay bounded.
    child = asyncio.ensure_future(coro)
    try:
        done, _ = await asyncio.wait({child}, timeout=_remaining_timeout(deadline))
        if not done:
            raise asyncio.TimeoutError("Agent run exceeded total deadline.")
    except (asyncio.CancelledError, asyncio.TimeoutError):
        child.cancel()
        await _join_shielded(asyncio.gather(child, return_exceptions=True))
        raise
    return child.result()


@dataclass
class PreparedAgentStream:
    """
    Pre-validated request inputs plus reserved admission and repository read leases
    with deterministic explicit release (`close()`, `aclose()`, `release_unconsumed()`).
    Weakref finalization serves strictly as a secondary safety fallback if dropped unclosed.
    """

    repository_id: UUID
    repository_full_name: str
    query: str
    requested_agent: str
    conversation_id: Optional[UUID]
    max_steps: int
    max_tool_calls: int
    enable_multi_agent: bool
    deadline_monotonic: float
    run_id: UUID = field(default_factory=uuid.uuid4)
    started_perf: float = field(default_factory=time.perf_counter)
    user_id: Optional[UUID] = None
    _admission_lease: Optional[AgentAdmissionLease] = field(default=None, repr=False, compare=False)
    _read_lease: Optional[RepositoryReadLease] = field(default=None, repr=False, compare=False)
    _admission_consumed: bool = field(default=False, repr=False, compare=False)
    _closed: bool = field(default=False, repr=False, compare=False)
    _finalizer_admission: Optional[weakref.finalize] = field(default=None, init=False, repr=False, compare=False)
    _finalizer_read: Optional[weakref.finalize] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._admission_lease is not None:
            self._finalizer_admission = weakref.finalize(self, self._admission_lease.release_threadsafe)
        if self._read_lease is not None:
            self._finalizer_read = weakref.finalize(self, self._read_lease.release)

    def consume_leases(self) -> Tuple[Optional[AgentAdmissionLease], Optional[RepositoryReadLease]]:
        """Transfer lease ownership into the SSE stream task and detach fallback finalizers."""
        if self._admission_consumed:
            raise AgentRunBusyError("Prepared agent stream has already been consumed.")
        if self._closed:
            raise AgentRunBusyError("Prepared agent stream was closed before execution started.")
        self._admission_consumed = True
        if self._finalizer_admission is not None:
            self._finalizer_admission.detach()
            self._finalizer_admission = None
        if self._finalizer_read is not None:
            self._finalizer_read.detach()
            self._finalizer_read = None
        adm = self._admission_lease
        read = self._read_lease
        self._admission_lease = None
        self._read_lease = None
        return adm, read

    def consume_admission_lease(self) -> Optional[AgentAdmissionLease]:
        """Compatibility helper returning admission lease while releasing/detaching read lease if present."""
        adm, read = self.consume_leases()
        if read is not None:
            read.release()
        return adm

    def close(self) -> None:
        """Deterministically and idempotently release unconsumed admission and repository read leases."""
        self._closed = True
        if self._admission_consumed:
            return
        if self._finalizer_admission is not None:
            self._finalizer_admission.detach()
            self._finalizer_admission = None
        if self._finalizer_read is not None:
            self._finalizer_read.detach()
            self._finalizer_read = None
        if self._read_lease is not None:
            self._read_lease.release()
            self._read_lease = None
        if self._admission_lease is not None:
            self._admission_lease.release()
            self._admission_lease = None

    def release_unconsumed(self) -> None:
        """Explicitly release unconsumed leases (safe no-op if already consumed or closed)."""
        self.close()

    async def aclose(self) -> None:
        self.close()

    def __enter__(self) -> "PreparedAgentStream":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    async def __aenter__(self) -> "PreparedAgentStream":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class _ManagedSseStream:
    """
    Async iterator wrapper around SSE event generation ensuring `await stream.aclose()`
    deterministically releases `PreparedAgentStream` admission & read leases even if the
    stream is closed before its first `__anext__()` advance (without waiting for GC).
    """

    def __init__(
        self,
        prepared: PreparedAgentStream,
        agen_factory: Callable[[], AsyncIterator[str]],
    ) -> None:
        self._prepared = prepared
        self._agen_factory = agen_factory
        self._agen: Optional[AsyncIterator[str]] = None
        self._close_task: Optional[asyncio.Task[None]] = None
        self._closed = False

    def __aiter__(self) -> "_ManagedSseStream":
        return self

    async def __anext__(self) -> str:
        if self._closed:
            raise StopAsyncIteration
        if self._agen is None:
            try:
                # The response can spend time waiting to send its initial headers.
                ensure_agent_admission_open()
                self._agen = self._agen_factory()
            except BaseException:
                self._closed = True
                self._prepared.close()
                raise
        return await self._agen.__anext__()

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            self._prepared.release_unconsumed()
            if self._agen is not None:
                self._close_task = asyncio.create_task(self._agen.aclose())
        if self._close_task is None:
            return

        # All close callers wait for the same bounded generator cleanup.
        await _join_shielded(self._close_task)

    async def athrow(self, typ: Any, val: Any = None, tb: Any = None) -> Any:
        if self._agen is None:
            self._closed = True
            self._prepared.release_unconsumed()
            if isinstance(typ, BaseException):
                raise typ
            raise typ(val)
        return await self._agen.athrow(typ, val, tb)


class AgentService:
    """Orchestrates Phase 6 LangGraph agent runs, cancellation, timeouts, and PostgreSQL history."""

    def __init__(
        self,
        *,
        retriever: Optional[CodeRetriever] = None,
        llm_client: Optional[OllamaLlmClient] = None,
        rag_service: Optional[RagService] = None,
        token_counter: Optional[ModelTokenCounter] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.retriever = retriever or CodeRetriever()
        self.llm_client = llm_client or OllamaLlmClient(
            num_predict=settings.agent_num_predict,
            temperature=settings.agent_temperature,
        )
        self.rag_service = rag_service or RagService(
            retriever=self.retriever,
            llm_client=self.llm_client,
            session_factory=session_factory,
        )
        self.token_counter = token_counter
        self._session_factory = session_factory

    def _get_session_factory(self) -> Callable[[], Any]:
        return self._session_factory or db_session_mod.AsyncSessionLocal

    @staticmethod
    def _validate_request_params(
        *,
        query: str,
        requested_agent: str,
        max_steps: Optional[int],
        max_tool_calls: Optional[int],
    ) -> Tuple[str, str, int, int]:
        clean_query = sanitize_agent_query(normalize_user_query(query))
        req = (requested_agent or "auto").strip().lower()
        if req not in VALID_REQUESTED_AGENTS:
            raise RagInputError(f"requested_agent must be one of {list(VALID_REQUESTED_AGENTS)}.")
        eff_steps = int(settings.agent_max_steps if max_steps is None else max_steps)
        eff_tools = int(settings.agent_max_tool_calls if max_tool_calls is None else max_tool_calls)
        if eff_steps < 1 or eff_steps > 20:
            raise RagInputError("max_steps must be between 1 and 20.")
        if eff_tools < 1 or eff_tools > 12:
            raise RagInputError("max_tool_calls must be between 1 and 12.")
        return clean_query, req, eff_steps, eff_tools

    @staticmethod
    def _enforce_run_admission_limit() -> None:
        max_runs = max(1, int(settings.agent_max_concurrent_runs))
        if get_active_agent_run_count() >= max_runs:
            raise AgentRunBusyError(
                f"Maximum concurrent agent executions ({max_runs}) reached. Retry shortly."
            )

    @staticmethod
    def _reserve_run_slot() -> AgentAdmissionLease:
        return reserve_agent_run_slot(settings.agent_max_concurrent_runs)

    async def _persist_terminal_fallback(
        self,
        *,
        run_id: UUID,
        status: str,
        error_message: str,
        elapsed_ms: int,
        routed_agent: Optional[str] = None,
        routing_reason: Optional[str] = None,
    ) -> bool:
        """
        Persist terminal run state atomically in an isolated session (`SELECT ... FOR UPDATE`),
        updating ONLY if the run is still `running`. Bounds both initial persistence and
        cancellation-drain waits so neither DB stalls nor cleanup cancellations leak tasks or
        silently drop cancellation semantics.
        """
        # A response can be suspended inside ASGI send after its pipeline finished.
        # Once the pool is closing, leave its committed marker for startup recovery.
        if agent_writes_closed():
            logger.warning("agent_terminal_write_after_shutdown", run_id=str(run_id))
            return False
        session_factory = self._get_session_factory()

        async def _write() -> None:
            await _execute_terminal_row_write(
                session_factory=session_factory,
                run_id=run_id,
                status=status,
                error_message=error_message,
                elapsed_ms=elapsed_ms,
                routed_agent=routed_agent,
                routing_reason=routing_reason,
            )

        write_task = asyncio.create_task(_write())
        writes = _TERMINAL_WRITES_BY_LOOP.setdefault(asyncio.get_running_loop(), set())
        writes.add(write_task)
        cleanup_cancelled = False
        try:
            try:
                await asyncio.wait_for(
                    asyncio.shield(write_task), timeout=TERMINAL_FALLBACK_WRITE_TIMEOUT
                )
            except asyncio.CancelledError:
                cleanup_cancelled = True
                if not write_task.done():
                    await asyncio.wait_for(
                        asyncio.shield(write_task), timeout=TERMINAL_FALLBACK_WRITE_TIMEOUT
                    )
        except BaseException as cleanup_exc:
            if isinstance(cleanup_exc, asyncio.CancelledError):
                cleanup_cancelled = True
            if not write_task.done():
                write_task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(write_task, return_exceptions=True)),
                    timeout=TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT,
                )
            except BaseException as drain_exc:
                if isinstance(drain_exc, asyncio.CancelledError):
                    cleanup_cancelled = True
                if not write_task.done():
                    register_lingering_agent_task(write_task)
                    logger.warning(
                        "agent_terminal_fallback_drain_timeout",
                        run_id=str(run_id),
                        timeout=TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT,
                    )
            logger.warning(
                "agent_terminal_fallback_failed",
                run_id=str(run_id),
                error=str(cleanup_exc),
            )
            _schedule_terminal_write_recovery(
                run_id=run_id,
                status=status,
                error_message=error_message,
                elapsed_ms=elapsed_ms,
                session_factory=session_factory,
                initial_error=str(cleanup_exc),
                routed_agent=routed_agent,
                routing_reason=routing_reason,
            )
            if cleanup_cancelled:
                raise asyncio.CancelledError("Agent terminal fallback cleanup was cancelled.") from cleanup_exc
            return False
        finally:
            writes.discard(write_task)

        if cleanup_cancelled:
            raise asyncio.CancelledError("Agent terminal fallback cleanup was cancelled.")
        return True

    async def _persist_completed_run(
        self,
        *,
        db: AsyncSession,
        run_id: UUID,
        routed_agent: str,
        routing_reason: str,
        used_rag_bypass: bool,
        evidence_available: bool,
        grounded: bool,
        grounding_status: str,
        abstained: bool,
        status: str,
        answer: Optional[str],
        error_message: Optional[str],
        steps_executed: int,
        tool_calls_count: int,
        model_name: Optional[str],
        total_latency_ms: int,
        prompt_tokens: Optional[int],
        completion_tokens: Optional[int],
        rejected_citations: Sequence[str],
        findings: Sequence[Dict[str, Any]],
        steps: Sequence[AgentStepTrace],
        provenance_sources: Sequence[SpecialistSourceProvenance],
        conversation_id: Optional[UUID] = None,
    ) -> Tuple[AgentRun, List[AgentStepLog], List[AgentSourceReference]]:
        # The initial insert may still be cached in this non-expiring session. Read
        # the locked row's current status, including a winner from another session.
        row_res = await db.execute(
            select(AgentRun).where(AgentRun.id == run_id).with_for_update().execution_options(populate_existing=True)
        )
        run = row_res.scalar_one_or_none()
        if run is None:
            await db.rollback()
            raise AgentRunNotFoundError(f"Agent run '{run_id}' not found.")
        if run.status != "running":
            current_status = run.status
            await db.rollback()
            raise TerminalTransitionConflictError(
                f"Agent run '{run_id}' already transitioned to '{current_status}'."
            )

        norm_grounded, norm_g_status, norm_abstained, norm_ev = normalize_agent_grounding(
            evidence_available=evidence_available,
            grounded=grounded,
            grounding_status=grounding_status,
            abstained=abstained,
            status=status,
        )

        now = datetime.now(timezone.utc)
        run.routed_agent = routed_agent
        run.routing_reason = routing_reason
        run.used_rag_bypass = used_rag_bypass
        run.conversation_id = conversation_id or run.conversation_id
        run.evidence_available = norm_ev
        run.grounded = norm_grounded
        run.grounding_status = norm_g_status
        run.abstained = norm_abstained
        run.status = status
        run.final_answer = answer
        run.error_message = (
            sanitize_public_text(error_message, fallback="Agent execution error.")
            if error_message
            else None
        )
        run.steps_executed = steps_executed
        run.tool_calls_count = tool_calls_count
        run.model_name = model_name
        run.total_latency_ms = total_latency_ms
        run.prompt_tokens = prompt_tokens
        run.completion_tokens = completion_tokens
        run.rejected_citations_json = list(rejected_citations)
        run.findings_json = list(findings)
        run.completed_at = now

        step_rows: List[AgentStepLog] = []
        for st in steps:
            s_row = AgentStepLog(
                run_id=run.id,
                step_index=st.step_index,
                node_name=st.node_name,
                agent_name=st.agent_name,
                tool_name=st.tool_name,
                tool_args_json=st.tool_args or None,
                summary=st.summary,
                latency_ms=st.latency_ms,
                status=st.status,
            )
            db.add(s_row)
            step_rows.append(s_row)

        ref_rows: List[AgentSourceReference] = []
        for prov in provenance_sources:
            ch = prov.chunk
            r_row = AgentSourceReference(
                run_id=run.id,
                repository_id=run.repository_id,
                code_unit_id=ch.code_unit_id,
                rank=ch.rank,
                file_path=ch.file_path,
                language=ch.language,
                unit_type=ch.unit_type,
                symbol_name=ch.symbol_name,
                start_line=ch.start_line,
                end_line=ch.end_line,
                similarity_score=ch.similarity_score,
                snippet=ch.snippet,
                cited_in_answer=bool(ch.cited_in_answer),
                included_in_prompt=bool(ch.included_in_prompt),
                agent_name=prov.agent_name,
                source_tool=prov.source_tool,
            )
            db.add(r_row)
            ref_rows.append(r_row)

        await db.commit()
        return run, step_rows, ref_rows

    async def run_agent(
        self,
        *,
        repo_id: UUID,
        query: str,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        requested_agent: str = "auto",
        conversation_id: Optional[UUID] = None,
        max_steps: Optional[int] = None,
        max_tool_calls: Optional[int] = None,
        enable_multi_agent: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Execute synchronous LangGraph routing -> (RAG bypass | specialist(s) -> aggregator)."""
        started = time.perf_counter()
        deadline = time.monotonic() + float(settings.agent_timeout_seconds)

        clean_q, req_agent, eff_steps, eff_tools = self._validate_request_params(
            query=query,
            requested_agent=requested_agent,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls,
        )
        admission_lease = self._reserve_run_slot()
        read_lease = None
        reads = AgentVectorReads()
        try:
            eff_multi = bool(
                settings.agent_enable_multi_agent
                if enable_multi_agent is None
                else enable_multi_agent
            )

            read_lease = acquire_repository_read_lease(
                repo_id,
                conflict_message=(
                    "Cannot start agent run while repository ingestion, analysis, "
                    "embedding sync, or deletion is in progress."
                ),
            )
            with reads.track():
                return await self._run_agent_with_lease(
                    repo_id=repo_id,
                    clean_q=clean_q,
                    req_agent=req_agent,
                    eff_steps=eff_steps,
                    eff_tools=eff_tools,
                    eff_multi=eff_multi,
                    db=db,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    started=started,
                    deadline=deadline,
                )
        finally:
            reads.release_when_idle(admission_lease, read_lease)

    async def _run_agent_with_lease(
        self,
        *,
        repo_id: UUID,
        clean_q: str,
        req_agent: str,
        eff_steps: int,
        eff_tools: int,
        eff_multi: bool,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        conversation_id: Optional[UUID],
        started: float,
        deadline: float,
    ) -> Dict[str, Any]:
        run_id = uuid.uuid4()
        run_attempted = False
        terminal_persisted = False
        current_task = asyncio.current_task()
        primary_route = "pending"
        routing_reason = "Pending routing."
        repo_full_name = ""

        try:
            if current_task is not None:
                register_active_agent_run(run_id, current_task, repo_id=repo_id)
            # Pre-flight validation + FOR SHARE repository check + initial run commit bounded by deadline
            ret_kwargs: Dict[str, Any] = {}
            if user_id is not None:
                ret_kwargs["user_id"] = user_id
            repo, _ = await _await_with_deadline(
                self.retriever.validate_repository_for_rag(repo_id, db, **ret_kwargs),
                deadline,
            )
            repo_res = await _await_with_deadline(
                db.execute(
                    select(Repository).where(Repository.id == repo.id).with_for_update(read=True)
                ),
                deadline,
            )
            locked_repo = repo_res.scalar_one_or_none()
            if locked_repo is None or (user_id is not None and locked_repo.user_id != user_id):
                await db.rollback()
                raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")
            if locked_repo.status in DELETING_REPOSITORY_STATUSES:
                await db.rollback()
                raise RepositoryBusyError(
                    "Repository is pending or undergoing deletion and cannot be queried."
                )

            if conversation_id is not None:
                conv = await _await_with_deadline(db.get(Conversation, conversation_id), deadline)
                if conv is None or (user_id is not None and conv.user_id != user_id):
                    await db.rollback()
                    raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")
                if conv.repository_id != locked_repo.id:
                    await db.rollback()
                    raise RagInputError(
                        "Conversation belongs to a different repository than the requested target."
                    )

            repo_full_name = locked_repo.full_name
            run_row = AgentRun(
                id=run_id,
                user_id=user_id,
                repository_id=locked_repo.id,
                conversation_id=conversation_id,
                query=clean_q,
                requested_agent=req_agent,
                routed_agent="pending",
                routing_reason="Execution started.",
                used_rag_bypass=False,
                evidence_available=False,
                grounded=False,
                grounding_status=GROUNDING_UNGROUNDED,
                abstained=False,
                status="running",
                model_name=self.llm_client.model,
            )
            run_attempted = True
            db.add(run_row)
            # This committed running row is the restart record for all subsequent work.
            await _await_with_deadline(db.commit(), deadline)
            # Commit ends any FOR SHARE snapshot on PostgreSQL; keep locked_repo accessible
            repo = locked_repo

            toolkit: Optional[AgentToolkit] = None
            primary_route, selected_agents, routing_reason, use_bypass = await _await_with_deadline(
                route_user_request(
                    query=clean_q,
                    requested_agent=req_agent,
                    enable_multi_agent=eff_multi,
                    max_specialists=settings.agent_max_specialists_per_run,
                    llm_client=self.llm_client,
                ),
                deadline,
            )

            if use_bypass or primary_route == ROUTE_GENERAL_RAG:
                if eff_steps < 2:
                    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                    err_msg = f"Agent step budget exhausted ({eff_steps}/{eff_steps} logical steps)."
                    steps = [
                        AgentStepTrace(
                            step_index=1,
                            node_name="router",
                            agent_name=ROUTE_GENERAL_RAG,
                            summary=routing_reason,
                            latency_ms=elapsed_ms,
                        )
                    ]
                    _, step_rows, _ = await _await_with_deadline(
                        self._persist_completed_run(
                            db=db,
                            run_id=run_id,
                            routed_agent=ROUTE_GENERAL_RAG,
                            routing_reason=routing_reason,
                            used_rag_bypass=True,
                            evidence_available=False,
                            grounded=False,
                            grounding_status=GROUNDING_UNGROUNDED,
                            abstained=False,
                            status="failed",
                            answer="",
                            error_message=err_msg,
                            steps_executed=1,
                            tool_calls_count=0,
                            model_name=None,
                            total_latency_ms=elapsed_ms,
                            prompt_tokens=None,
                            completion_tokens=None,
                            rejected_citations=[],
                            findings=[],
                            steps=steps,
                            provenance_sources=[],
                            conversation_id=conversation_id,
                        ),
                        deadline,
                    )
                    terminal_persisted = True
                    return {
                        "run_id": run_id,
                        "repository_id": repo.id,
                        "repository_full_name": repo.full_name,
                        "conversation_id": conversation_id,
                        "query": clean_q,
                        "requested_agent": req_agent,
                        "routed_agent": ROUTE_GENERAL_RAG,
                        "routing_reason": routing_reason,
                        "used_rag_bypass": True,
                        "evidence_available": False,
                        "grounded": False,
                        "grounding_status": GROUNDING_UNGROUNDED,
                        "abstained": False,
                        "status": "failed",
                        "answer": "",
                        "error_message": err_msg,
                        "model_name": None,
                        "steps_executed": 1,
                        "tool_calls_count": 0,
                        "total_latency_ms": elapsed_ms,
                        "prompt_tokens": None,
                        "completion_tokens": None,
                        "validated_citations_count": 0,
                        "rejected_citations": [],
                        "findings": [],
                        "steps": [
                            {"id": step_rows[0].id, **_step_trace_to_dict(steps[0]), "created_at": step_rows[0].created_at}
                        ],
                        "sources": [],
                    }

                rag_kwargs: Dict[str, Any] = {}
                if user_id is not None:
                    rag_kwargs["user_id"] = user_id
                rag_res = await _await_with_deadline(
                    self.rag_service.ask_question(
                        repo_id=repo.id,
                        query=clean_q,
                        db=db,
                        conversation_id=conversation_id,
                        **rag_kwargs,
                    ),
                    deadline,
                )

                elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                bypass_chunks: List[RetrievedChunk] = []
                for s in rag_res.get("sources") or []:
                    bypass_chunks.append(
                        RetrievedChunk(
                            rank=int(s["rank"]),
                            code_unit_id=s.get("code_unit_id"),
                            file_path=s["file_path"],
                            language=s.get("language") or "text",
                            unit_type=s.get("unit_type") or "code",
                            symbol_name=s.get("symbol_name") or "",
                            start_line=int(s["start_line"]),
                            end_line=int(s["end_line"]),
                            similarity_score=float(s.get("similarity_score", 1.0)),
                            distance=max(0.0, 1.0 - float(s.get("similarity_score", 1.0))),
                            document=s.get("snippet") or "",
                            snippet=s.get("snippet") or "",
                            cited_in_answer=bool(s.get("cited_in_answer", False)),
                            included_in_prompt=bool(s.get("included_in_prompt", False)),
                        )
                    )
                prov_list = [
                    SpecialistSourceProvenance(agent_name=ROUTE_GENERAL_RAG, chunk=c, source_tool="rag_retriever")
                    for c in bypass_chunks
                ]
                steps = [
                    AgentStepTrace(
                        step_index=1,
                        node_name="router",
                        agent_name=ROUTE_GENERAL_RAG,
                        summary=routing_reason,
                        latency_ms=1,
                    ),
                    AgentStepTrace(
                        step_index=2,
                        node_name="rag_bypass",
                        agent_name=ROUTE_GENERAL_RAG,
                        tool_name="rag_ask",
                        summary="Handed off directly to Phase 5 RagService (zero agent overhead).",
                        latency_ms=int(rag_res.get("latency_ms", elapsed_ms)),
                        status="abstained" if rag_res["abstained"] else "completed",
                    ),
                ]
                val_cnt = int(rag_res.get("validated_citations_count", 0))
                rej_list = list(rag_res.get("rejected_citations") or [])
                ev_avail, is_grounded, g_status = _compute_bypass_grounding(
                    abstained=bool(rag_res["abstained"]),
                    chunks=bypass_chunks,
                    validated_count=val_cnt,
                    rejected_citations=rej_list,
                )
                run_status = "abstained" if rag_res["abstained"] else "completed"
                _, step_rows, ref_rows = await _await_with_deadline(
                    self._persist_completed_run(
                        db=db,
                        run_id=run_id,
                        routed_agent=ROUTE_GENERAL_RAG,
                        routing_reason=routing_reason,
                        used_rag_bypass=True,
                        evidence_available=ev_avail,
                        grounded=is_grounded,
                        grounding_status=g_status,
                        abstained=bool(rag_res["abstained"]),
                        status=run_status,
                        answer=rag_res["answer"],
                        error_message=None,
                        steps_executed=2,
                        tool_calls_count=1 if not rag_res["abstained"] else 0,
                        model_name=rag_res.get("model_name"),
                        total_latency_ms=elapsed_ms,
                        prompt_tokens=rag_res.get("prompt_tokens"),
                        completion_tokens=rag_res.get("completion_tokens"),
                        rejected_citations=rej_list,
                        findings=[],
                        steps=steps,
                        provenance_sources=prov_list,
                        conversation_id=rag_res.get("conversation_id"),
                    ),
                    deadline,
                )
                terminal_persisted = True
                return {
                    "run_id": run_id,
                    "repository_id": repo.id,
                    "repository_full_name": repo.full_name,
                    "conversation_id": rag_res.get("conversation_id"),
                    "query": clean_q,
                    "requested_agent": req_agent,
                    "routed_agent": ROUTE_GENERAL_RAG,
                    "routing_reason": routing_reason,
                    "used_rag_bypass": True,
                    "evidence_available": ev_avail,
                    "grounded": is_grounded,
                    "grounding_status": g_status,
                    "abstained": bool(rag_res["abstained"]),
                    "status": run_status,
                    "answer": rag_res["answer"],
                    "error_message": None,
                    "model_name": rag_res.get("model_name"),
                    "steps_executed": 2,
                    "tool_calls_count": 1 if not rag_res["abstained"] else 0,
                    "total_latency_ms": elapsed_ms,
                    "prompt_tokens": rag_res.get("prompt_tokens"),
                    "completion_tokens": rag_res.get("completion_tokens"),
                    "validated_citations_count": val_cnt,
                    "rejected_citations": rej_list,
                    "findings": [],
                    "steps": [
                        {"id": step_rows[i].id, **_step_trace_to_dict(steps[i]), "created_at": step_rows[i].created_at}
                        for i in range(len(steps))
                    ],
                    "sources": [
                        _provenance_to_agent_source_dict(prov_list[i], ref_id=ref_rows[i].id)
                        for i in range(len(prov_list))
                    ],
                }

            toolkit = AgentToolkit(
                repo=repo,
                db=db,
                retriever=self.retriever,
                max_tool_calls=eff_tools,
                max_output_chars=settings.agent_max_tool_output_chars,
            )
            compiled_graph = build_agent_graph(
                toolkit=toolkit,
                llm_client=self.llm_client,
                token_counter=self.token_counter,
            )
            initial_state: AgentState = {
                "repository_id": repo.id,
                "repository_full_name": repo.full_name,
                "query": clean_q,
                "requested_agent": primary_route if len(selected_agents) <= 1 else "auto",
                "conversation_id": conversation_id,
                "max_steps": eff_steps,
                "max_tool_calls": eff_tools,
                "enable_multi_agent": eff_multi,
                "max_specialists": settings.agent_max_specialists_per_run,
                "deadline_monotonic": deadline,
                "route": primary_route,
                "selected_agents": selected_agents,
                "routing_reason": routing_reason,
                "used_rag_bypass": False,
                "steps_executed": 0,
                "tool_calls_count": 0,
                "step_budget_exhausted": False,
                "evidence_chunks": [],
                "chunk_source_tools": {},
                "specialist_findings": [],
                "prompt_visible_chunks": [],
                "source_provenance": [],
                "findings": [],
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "step_traces": [],
            }

            final_state = await _await_with_deadline(
                compiled_graph.ainvoke(
                    initial_state,
                    config={"recursion_limit": eff_steps + 6},
                ),
                deadline,
            )

            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            steps: List[AgentStepTrace] = list(final_state.get("step_traces") or [])
            provenance_list: List[SpecialistSourceProvenance] = list(
                final_state.get("source_provenance") or []
            )
            findings_list: List[Dict[str, Any]] = list(final_state.get("findings") or [])
            abstained = bool(final_state.get("abstained", False))
            budget_exhausted = bool(final_state.get("step_budget_exhausted", False))
            grounded = bool(final_state.get("grounded", False))
            g_status = str(final_state.get("grounding_status") or GROUNDING_UNGROUNDED)
            ev_avail = bool(final_state.get("evidence_available", False))
            err_msg = final_state.get("error_message")

            if budget_exhausted:
                run_status = "failed"
            elif abstained:
                run_status = "abstained"
            else:
                run_status = "completed"

            rej_list = list(final_state.get("rejected_citations") or [])
            val_count = int(final_state.get("validated_citations_count", 0))
            logical_steps = min(
                eff_steps,
                int(final_state.get("steps_executed", len(steps))),
            )

            _, step_rows, ref_rows = await _await_with_deadline(
                self._persist_completed_run(
                    db=db,
                    run_id=run_id,
                    routed_agent=str(final_state.get("route") or primary_route),
                    routing_reason=str(final_state.get("routing_reason") or routing_reason),
                    used_rag_bypass=False,
                    evidence_available=ev_avail,
                    grounded=grounded,
                    grounding_status=g_status,
                    abstained=abstained,
                    status=run_status,
                    answer=str(final_state.get("final_answer") or ""),
                    error_message=err_msg,
                    steps_executed=logical_steps,
                    tool_calls_count=int(final_state.get("tool_calls_count", toolkit.tool_calls_count)),
                    model_name=final_state.get("model_name"),
                    total_latency_ms=elapsed_ms,
                    prompt_tokens=final_state.get("prompt_tokens") or None,
                    completion_tokens=final_state.get("completion_tokens") or None,
                    rejected_citations=rej_list,
                    findings=findings_list,
                    steps=steps,
                    provenance_sources=provenance_list,
                ),
                deadline,
            )
            terminal_persisted = True

            logger.info(
                "phase6_agent_run_completed",
                run_id=str(run_id),
                repo_id=str(repo.id),
                route=str(final_state.get("route") or primary_route),
                status=run_status,
                grounding_status=g_status,
                steps=logical_steps,
                tool_calls=int(final_state.get("tool_calls_count", toolkit.tool_calls_count)),
                validated_citations=val_count,
                rejected_citations=len(rej_list),
                latency_ms=elapsed_ms,
            )

            return {
                "run_id": run_id,
                "repository_id": repo.id,
                "repository_full_name": repo.full_name,
                "conversation_id": conversation_id,
                "query": clean_q,
                "requested_agent": req_agent,
                "routed_agent": str(final_state.get("route") or primary_route),
                "routing_reason": str(final_state.get("routing_reason") or routing_reason),
                "used_rag_bypass": False,
                "evidence_available": ev_avail,
                "grounded": grounded,
                "grounding_status": g_status,
                "abstained": abstained,
                "status": run_status,
                "answer": str(final_state.get("final_answer") or ""),
                "error_message": sanitize_public_text(err_msg) if err_msg else None,
                "model_name": final_state.get("model_name"),
                "steps_executed": logical_steps,
                "tool_calls_count": int(final_state.get("tool_calls_count", toolkit.tool_calls_count)),
                "total_latency_ms": elapsed_ms,
                "prompt_tokens": final_state.get("prompt_tokens") or None,
                "completion_tokens": final_state.get("completion_tokens") or None,
                "validated_citations_count": val_count,
                "rejected_citations": rej_list,
                "findings": findings_list,
                "steps": [
                    {"id": step_rows[i].id, **_step_trace_to_dict(steps[i]), "created_at": step_rows[i].created_at}
                    for i in range(len(steps))
                ],
                "sources": [
                    _provenance_to_agent_source_dict(provenance_list[i], ref_id=ref_rows[i].id)
                    for i in range(len(provenance_list))
                ],
            }
        except (asyncio.CancelledError, GeneratorExit):
            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            try:
                await db.rollback()
            except Exception:
                pass
            if run_attempted and not terminal_persisted:
                await self._persist_terminal_fallback(
                    run_id=run_id,
                    status="cancelled",
                    error_message="Agent execution was cancelled.",
                    elapsed_ms=elapsed_ms,
                    routed_agent=primary_route,
                    routing_reason=routing_reason,
                )
            raise
        except TerminalTransitionConflictError:
            terminal_persisted = True
            raise
        except Exception as exc:
            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or (
                isinstance(exc, LlmServiceError) and exc.is_timeout
            )
            term_status = "timed_out" if is_timeout else "failed"
            safe_msg = sanitize_public_error(exc, is_timeout=is_timeout)
            logger.error(
                "phase6_agent_run_failed",
                run_id=str(run_id),
                repo_id=str(repo_id),
                repo_full_name=repo_full_name,
                status=term_status,
                exc_type=type(exc).__name__,
                error=str(exc),
            )
            try:
                await db.rollback()
            except Exception:
                pass
            if run_attempted and not terminal_persisted:
                await self._persist_terminal_fallback(
                    run_id=run_id,
                    status=term_status,
                    error_message=safe_msg,
                    elapsed_ms=elapsed_ms,
                    routed_agent=primary_route,
                    routing_reason=routing_reason,
                )
            if is_timeout:
                raise LlmServiceError(
                    f"Agent execution timed out after {settings.agent_timeout_seconds}s.",
                    is_timeout=True,
                ) from exc
            raise
        finally:
            if current_task is not None:
                unregister_active_agent_run(run_id, current_task)

    async def prepare_stream(
        self,
        *,
        repo_id: UUID,
        query: str,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        requested_agent: str = "auto",
        conversation_id: Optional[UUID] = None,
        max_steps: Optional[int] = None,
        max_tool_calls: Optional[int] = None,
        enable_multi_agent: Optional[bool] = None,
    ) -> PreparedAgentStream:
        """
        Pre-flight validate inputs, admission limit, and repository state bounded by
        complete-run `deadline` before opening an SSE response.
        """
        started_perf = time.perf_counter()
        deadline = time.monotonic() + float(settings.agent_timeout_seconds)
        clean_q, req_agent, eff_steps, eff_tools = self._validate_request_params(
            query=query,
            requested_agent=requested_agent,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls,
        )
        run_id = uuid.uuid4()
        current_task = asyncio.current_task()
        admission_lease = self._reserve_run_slot()
        read_lease: Optional[RepositoryReadLease] = None
        reads = AgentVectorReads()
        try:
            if current_task is not None:
                register_active_agent_run(run_id, current_task, repo_id=repo_id)
            read_lease = acquire_repository_read_lease(
                repo_id,
                conflict_message=(
                    "Cannot start agent run while repository ingestion, analysis, "
                    "embedding sync, or deletion is in progress."
                ),
            )
            eff_multi = bool(
                settings.agent_enable_multi_agent
                if enable_multi_agent is None
                else enable_multi_agent
            )

            try:
                with reads.track():
                    ret_kwargs: Dict[str, Any] = {}
                    if user_id is not None:
                        ret_kwargs["user_id"] = user_id
                    repo, _ = await _await_with_deadline(
                        self.retriever.validate_repository_for_rag(repo_id, db, **ret_kwargs),
                        deadline,
                    )
                repo_res = await _await_with_deadline(
                    db.execute(
                        select(Repository).where(Repository.id == repo.id).with_for_update(read=True)
                    ),
                    deadline,
                )
                locked_repo = repo_res.scalar_one_or_none()
                if locked_repo is None or (user_id is not None and locked_repo.user_id != user_id):
                    await db.rollback()
                    raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")
                if locked_repo.status in DELETING_REPOSITORY_STATUSES:
                    await db.rollback()
                    raise RepositoryBusyError(
                        "Repository is pending or undergoing deletion and cannot be queried."
                    )
                if conversation_id is not None:
                    conv = await _await_with_deadline(db.get(Conversation, conversation_id), deadline)
                    if conv is None or (user_id is not None and conv.user_id != user_id):
                        await db.rollback()
                        raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")
                    if conv.repository_id != locked_repo.id:
                        await db.rollback()
                        raise RagInputError(
                            "Conversation belongs to a different repository than the requested target."
                        )
                repo_id_val = locked_repo.id
                repo_full_name_val = locked_repo.full_name
                await db.rollback()
            except (asyncio.TimeoutError, TimeoutError) as exc:
                try:
                    await db.rollback()
                except Exception:
                    pass
                logger.error("agent_stream_preflight_timeout", repo_id=str(repo_id), error=str(exc))
                raise LlmServiceError(
                    f"Agent execution timed out after {settings.agent_timeout_seconds}s.",
                    is_timeout=True,
                ) from exc

            return PreparedAgentStream(
                repository_id=repo_id_val,
                repository_full_name=repo_full_name_val,
                query=clean_q,
                requested_agent=req_agent,
                conversation_id=conversation_id,
                max_steps=eff_steps,
                max_tool_calls=eff_tools,
                enable_multi_agent=eff_multi,
                deadline_monotonic=deadline,
                run_id=run_id,
                started_perf=started_perf,
                user_id=user_id,
                _admission_lease=admission_lease,
                _read_lease=read_lease,
            )
        except BaseException:
            reads.release_when_idle(admission_lease, read_lease)
            raise
        finally:
            if current_task is not None:
                unregister_active_agent_run(run_id, current_task)

    def iter_sse_events(
        self,
        prepared: PreparedAgentStream,
        *,
        is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> _ManagedSseStream:
        """
        Return a managed SSE async iterator executing run initialization, routing, LangGraph
        nodes/RAG bypass, and persistence under transferred admission & repository read leases.
        Closing an unstarted iterator releases leases deterministically without GC.
        """
        async def _iter_sse_inner() -> AsyncIterator[str]:
            session_factory = self._get_session_factory()
            started = prepared.started_perf
            run_id = prepared.run_id
            run_attempted = False
            terminal_handled = False
            bg_cancel_sent = False
            task: Optional[asyncio.Task[Any]] = None
            current_sse_task = asyncio.current_task()
            queue: asyncio.Queue[Tuple[str, Any]] = asyncio.Queue()

            admission_lease, read_lease = prepared.consume_leases()
            if admission_lease is None:
                admission_lease = self._reserve_run_slot()
            reads = AgentVectorReads()

            async def _cancel_and_drain_bg_task() -> Tuple[bool, bool]:
                """Cancel (at most once) and bound-drain `task`, returning `(task_finished, drain_was_cancelled)`."""
                nonlocal bg_cancel_sent
                drain_cancelled = False
                if task is None:
                    return True, False
                if not task.done() and not bg_cancel_sent:
                    bg_cancel_sent = True
                    task.cancel()
                try:
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(asyncio.gather(task, return_exceptions=True)),
                            timeout=SSE_TASK_DRAIN_TIMEOUT,
                        )
                    except asyncio.CancelledError:
                        drain_cancelled = True
                except BaseException:
                    pass
                return task.done(), drain_cancelled

            def _release_leases() -> None:
                nonlocal read_lease, admission_lease
                if admission_lease is not None:
                    reads.release_when_idle(admission_lease, read_lease)
                    admission_lease = None
                    read_lease = None

            def _on_bg_task_done(done_task: asyncio.Task[Any]) -> None:
                unregister_active_agent_run(run_id, done_task)
                _release_leases()

            async def _on_step(trace: AgentStepTrace) -> None:
                await queue.put(("step", _step_trace_to_dict(trace)))

            async def _exec_pipeline() -> None:
                async with _OwnedSession(session_factory()) as exec_db:
                    exec_repo_res = await _await_with_deadline(
                        exec_db.execute(
                            select(Repository)
                            .where(Repository.id == prepared.repository_id)
                            .with_for_update(read=True)
                        ),
                        prepared.deadline_monotonic,
                    )
                    exec_repo = exec_repo_res.scalar_one_or_none()
                    if exec_repo is None or (
                        prepared.user_id is not None and exec_repo.user_id != prepared.user_id
                    ):
                        await exec_db.rollback()
                        raise RepositoryNotFoundError("Target repository was not found.")
                    if exec_repo.status in DELETING_REPOSITORY_STATUSES:
                        await exec_db.rollback()
                        raise RepositoryBusyError("Repository is pending or undergoing deletion.")
                    if exec_repo in exec_db:
                        exec_db.expunge(exec_repo)
                    await exec_db.rollback()

                    primary, selected, reason, use_bypass = await _await_with_deadline(
                        route_user_request(
                            query=prepared.query,
                            requested_agent=prepared.requested_agent,
                            enable_multi_agent=prepared.enable_multi_agent,
                            max_specialists=settings.agent_max_specialists_per_run,
                            llm_client=self.llm_client,
                        ),
                        prepared.deadline_monotonic,
                    )

                    await queue.put(
                        (
                            "metadata",
                            {
                                "run_id": str(run_id),
                                "repository_id": str(exec_repo.id),
                                "repository_full_name": exec_repo.full_name,
                                "routed_agent": primary,
                                "routing_reason": reason,
                                "used_rag_bypass": use_bypass,
                            },
                        )
                    )

                    if use_bypass or primary == ROUTE_GENERAL_RAG:
                        if prepared.max_steps < 2:
                            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                            err_msg = f"Agent step budget exhausted ({prepared.max_steps}/{prepared.max_steps} logical steps)."
                            st = AgentStepTrace(
                                step_index=1,
                                node_name="router",
                                agent_name=ROUTE_GENERAL_RAG,
                                summary=reason,
                                latency_ms=elapsed_ms,
                            )
                            _, step_rows, _ = await _await_with_deadline(
                                self._persist_completed_run(
                                    db=exec_db,
                                    run_id=run_id,
                                    routed_agent=ROUTE_GENERAL_RAG,
                                    routing_reason=reason,
                                    used_rag_bypass=True,
                                    evidence_available=False,
                                    grounded=False,
                                    grounding_status=GROUNDING_UNGROUNDED,
                                    abstained=False,
                                    status="failed",
                                    answer="",
                                    error_message=err_msg,
                                    steps_executed=1,
                                    tool_calls_count=0,
                                    model_name=None,
                                    total_latency_ms=elapsed_ms,
                                    prompt_tokens=None,
                                    completion_tokens=None,
                                    rejected_citations=[],
                                    findings=[],
                                    steps=[st],
                                    provenance_sources=[],
                                    conversation_id=prepared.conversation_id,
                                ),
                                prepared.deadline_monotonic,
                            )
                            await queue.put(
                                (
                                    "done",
                                    {
                                        "run_id": str(run_id),
                                        "repository_id": str(exec_repo.id),
                                        "repository_full_name": exec_repo.full_name,
                                        "conversation_id": str(prepared.conversation_id) if prepared.conversation_id else None,
                                        "query": prepared.query,
                                        "requested_agent": prepared.requested_agent,
                                        "routed_agent": ROUTE_GENERAL_RAG,
                                        "routing_reason": reason,
                                        "used_rag_bypass": True,
                                        "evidence_available": False,
                                        "grounded": False,
                                        "grounding_status": GROUNDING_UNGROUNDED,
                                        "abstained": False,
                                        "status": "failed",
                                        "answer": "",
                                        "error_message": err_msg,
                                        "model_name": None,
                                        "steps_executed": 1,
                                        "tool_calls_count": 0,
                                        "total_latency_ms": elapsed_ms,
                                        "prompt_tokens": None,
                                        "completion_tokens": None,
                                        "validated_citations_count": 0,
                                        "rejected_citations": [],
                                        "findings": [],
                                        "steps": [{"id": str(step_rows[0].id), **_step_trace_to_dict(st)}],
                                        "sources": [],
                                    },
                                )
                            )
                            return

                        await queue.put(
                            (
                                "step",
                                {
                                    "step_index": 1,
                                    "node_name": "rag_bypass",
                                    "agent_name": ROUTE_GENERAL_RAG,
                                    "summary": reason,
                                    "latency_ms": 0,
                                    "status": "completed",
                                },
                            )
                        )
                        rag_kwargs: Dict[str, Any] = {}
                        if prepared.user_id is not None:
                            rag_kwargs["user_id"] = prepared.user_id
                        rag_res = await _await_with_deadline(
                            self.rag_service.ask_question(
                                repo_id=exec_repo.id,
                                query=prepared.query,
                                db=exec_db,
                                conversation_id=prepared.conversation_id,
                                **rag_kwargs,
                            ),
                            prepared.deadline_monotonic,
                        )
                        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                        bypass_chunks: List[RetrievedChunk] = []
                        for s in rag_res.get("sources") or []:
                            bypass_chunks.append(
                                RetrievedChunk(
                                    rank=int(s["rank"]),
                                    code_unit_id=s.get("code_unit_id"),
                                    file_path=s["file_path"],
                                    language=s.get("language") or "text",
                                    unit_type=s.get("unit_type") or "code",
                                    symbol_name=s.get("symbol_name") or "",
                                    start_line=int(s["start_line"]),
                                    end_line=int(s["end_line"]),
                                    similarity_score=float(s.get("similarity_score", 1.0)),
                                    distance=max(0.0, 1.0 - float(s.get("similarity_score", 1.0))),
                                    document=s.get("snippet") or "",
                                    snippet=s.get("snippet") or "",
                                    cited_in_answer=bool(s.get("cited_in_answer", False)),
                                    included_in_prompt=bool(s.get("included_in_prompt", False)),
                                )
                            )
                        prov_list = [
                            SpecialistSourceProvenance(agent_name=ROUTE_GENERAL_RAG, chunk=c, source_tool="rag_retriever")
                            for c in bypass_chunks
                        ]
                        steps = [
                            AgentStepTrace(step_index=1, node_name="router", agent_name=ROUTE_GENERAL_RAG, summary=reason, latency_ms=1),
                            AgentStepTrace(
                                step_index=2,
                                node_name="rag_bypass",
                                agent_name=ROUTE_GENERAL_RAG,
                                tool_name="rag_ask",
                                summary="Handed off directly to Phase 5 RagService (zero agent overhead).",
                                latency_ms=int(rag_res.get("latency_ms", elapsed_ms)),
                                status="abstained" if rag_res["abstained"] else "completed",
                            ),
                        ]
                        val_cnt = int(rag_res.get("validated_citations_count", 0))
                        rej_list = list(rag_res.get("rejected_citations") or [])
                        ev_avail, is_grounded, g_status = _compute_bypass_grounding(
                            abstained=bool(rag_res["abstained"]),
                            chunks=bypass_chunks,
                            validated_count=val_cnt,
                            rejected_citations=rej_list,
                        )
                        run_status = "abstained" if rag_res["abstained"] else "completed"
                        _, step_rows, ref_rows = await _await_with_deadline(
                            self._persist_completed_run(
                                db=exec_db,
                                run_id=run_id,
                                routed_agent=ROUTE_GENERAL_RAG,
                                routing_reason=reason,
                                used_rag_bypass=True,
                                evidence_available=ev_avail,
                                grounded=is_grounded,
                                grounding_status=g_status,
                                abstained=bool(rag_res["abstained"]),
                                status=run_status,
                                answer=rag_res["answer"],
                                error_message=None,
                                steps_executed=2,
                                tool_calls_count=1 if not rag_res["abstained"] else 0,
                                model_name=rag_res.get("model_name"),
                                total_latency_ms=elapsed_ms,
                                prompt_tokens=rag_res.get("prompt_tokens"),
                                completion_tokens=rag_res.get("completion_tokens"),
                                rejected_citations=rej_list,
                                findings=[],
                                steps=steps,
                                provenance_sources=prov_list,
                                conversation_id=rag_res.get("conversation_id"),
                            ),
                            prepared.deadline_monotonic,
                        )
                        await queue.put(
                            (
                                "done",
                                {
                                    "run_id": str(run_id),
                                    "repository_id": str(exec_repo.id),
                                    "repository_full_name": exec_repo.full_name,
                                    "conversation_id": str(rag_res.get("conversation_id")) if rag_res.get("conversation_id") else None,
                                    "query": prepared.query,
                                    "requested_agent": prepared.requested_agent,
                                    "routed_agent": ROUTE_GENERAL_RAG,
                                    "routing_reason": reason,
                                    "used_rag_bypass": True,
                                    "evidence_available": ev_avail,
                                    "grounded": is_grounded,
                                    "grounding_status": g_status,
                                    "abstained": bool(rag_res["abstained"]),
                                    "status": run_status,
                                    "answer": rag_res["answer"],
                                    "error_message": None,
                                    "model_name": rag_res.get("model_name"),
                                    "steps_executed": 2,
                                    "tool_calls_count": 1 if not rag_res["abstained"] else 0,
                                    "total_latency_ms": elapsed_ms,
                                    "prompt_tokens": rag_res.get("prompt_tokens"),
                                    "completion_tokens": rag_res.get("completion_tokens"),
                                    "validated_citations_count": val_cnt,
                                    "rejected_citations": rej_list,
                                    "findings": [],
                                    "steps": [
                                        {
                                            "id": str(step_rows[i].id),
                                            **_step_trace_to_dict(steps[i]),
                                            "created_at": step_rows[i].created_at.isoformat() if step_rows[i].created_at else None,
                                        }
                                        for i in range(len(steps))
                                    ],
                                    "sources": [
                                        _provenance_to_agent_source_dict(prov_list[i], ref_id=ref_rows[i].id)
                                        for i in range(len(prov_list))
                                    ],
                                },
                            )
                        )
                        return

                    toolkit = AgentToolkit(
                        repo=exec_repo,
                        db=exec_db,
                        retriever=self.retriever,
                        max_tool_calls=prepared.max_tool_calls,
                        max_output_chars=settings.agent_max_tool_output_chars,
                    )
                    compiled_graph = build_agent_graph(
                        toolkit=toolkit,
                        llm_client=self.llm_client,
                        token_counter=self.token_counter,
                        progress_cb=_on_step,
                    )
                    initial_state: AgentState = {
                        "repository_id": exec_repo.id,
                        "repository_full_name": exec_repo.full_name,
                        "query": prepared.query,
                        "requested_agent": primary if len(selected) <= 1 else "auto",
                        "conversation_id": prepared.conversation_id,
                        "max_steps": prepared.max_steps,
                        "max_tool_calls": prepared.max_tool_calls,
                        "enable_multi_agent": prepared.enable_multi_agent,
                        "max_specialists": settings.agent_max_specialists_per_run,
                        "deadline_monotonic": prepared.deadline_monotonic,
                        "route": primary,
                        "selected_agents": selected,
                        "routing_reason": reason,
                        "used_rag_bypass": False,
                        "steps_executed": 0,
                        "tool_calls_count": 0,
                        "step_budget_exhausted": False,
                        "evidence_chunks": [],
                        "chunk_source_tools": {},
                        "specialist_findings": [],
                        "prompt_visible_chunks": [],
                        "source_provenance": [],
                        "findings": [],
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "step_traces": [],
                    }

                    final_state = await _await_with_deadline(
                        compiled_graph.ainvoke(
                            initial_state,
                            config={"recursion_limit": prepared.max_steps + 6},
                        ),
                        prepared.deadline_monotonic,
                    )

                    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                    steps: List[AgentStepTrace] = list(final_state.get("step_traces") or [])
                    provenance_list: List[SpecialistSourceProvenance] = list(
                        final_state.get("source_provenance") or []
                    )
                    findings_list: List[Dict[str, Any]] = list(final_state.get("findings") or [])
                    abstained = bool(final_state.get("abstained", False))
                    budget_exhausted = bool(final_state.get("step_budget_exhausted", False))
                    grounded = bool(final_state.get("grounded", False))
                    g_status = str(final_state.get("grounding_status") or GROUNDING_UNGROUNDED)
                    ev_avail = bool(final_state.get("evidence_available", False))
                    err_msg = final_state.get("error_message")
                    run_status = "failed" if budget_exhausted else ("abstained" if abstained else "completed")
                    rej_list = list(final_state.get("rejected_citations") or [])
                    val_count = int(final_state.get("validated_citations_count", 0))
                    final_answer = str(final_state.get("final_answer") or "")
                    logical_steps = min(
                        prepared.max_steps,
                        int(final_state.get("steps_executed", len(steps))),
                    )

                    _, step_rows, ref_rows = await _await_with_deadline(
                        self._persist_completed_run(
                            db=exec_db,
                            run_id=run_id,
                            routed_agent=str(final_state.get("route") or primary),
                            routing_reason=str(final_state.get("routing_reason") or reason),
                            used_rag_bypass=False,
                            evidence_available=ev_avail,
                            grounded=grounded,
                            grounding_status=g_status,
                            abstained=abstained,
                            status=run_status,
                            answer=final_answer,
                            error_message=err_msg,
                            steps_executed=logical_steps,
                            tool_calls_count=int(final_state.get("tool_calls_count", toolkit.tool_calls_count)),
                            model_name=final_state.get("model_name"),
                            total_latency_ms=elapsed_ms,
                            prompt_tokens=final_state.get("prompt_tokens") or None,
                            completion_tokens=final_state.get("completion_tokens") or None,
                            rejected_citations=rej_list,
                            findings=findings_list,
                            steps=steps,
                            provenance_sources=provenance_list,
                        ),
                        prepared.deadline_monotonic,
                    )

                    await queue.put(
                        (
                            "done",
                            {
                                "run_id": str(run_id),
                                "repository_id": str(exec_repo.id),
                                "repository_full_name": exec_repo.full_name,
                                "conversation_id": str(prepared.conversation_id) if prepared.conversation_id else None,
                                "query": prepared.query,
                                "requested_agent": prepared.requested_agent,
                                "routed_agent": str(final_state.get("route") or primary),
                                "routing_reason": str(final_state.get("routing_reason") or reason),
                                "used_rag_bypass": False,
                                "evidence_available": ev_avail,
                                "grounded": grounded,
                                "grounding_status": g_status,
                                "abstained": abstained,
                                "status": run_status,
                                "answer": final_answer,
                                "error_message": sanitize_public_text(err_msg) if err_msg else None,
                                "model_name": final_state.get("model_name"),
                                "steps_executed": logical_steps,
                                "tool_calls_count": int(final_state.get("tool_calls_count", toolkit.tool_calls_count)),
                                "total_latency_ms": elapsed_ms,
                                "prompt_tokens": final_state.get("prompt_tokens") or None,
                                "completion_tokens": final_state.get("completion_tokens") or None,
                                "validated_citations_count": val_count,
                                "rejected_citations": rej_list,
                                "findings": findings_list,
                                "steps": [
                                    {
                                        "id": str(step_rows[i].id),
                                        **_step_trace_to_dict(steps[i]),
                                        "created_at": step_rows[i].created_at.isoformat() if step_rows[i].created_at else None,
                                    }
                                    for i in range(len(steps))
                                ],
                                "sources": [
                                    _provenance_to_agent_source_dict(provenance_list[i], ref_id=ref_rows[i].id)
                                    for i in range(len(provenance_list))
                                ],
                            },
                        )
                    )

            async def _task_runner() -> None:
                try:
                    with reads.track():
                        await _exec_pipeline()
                except BaseException as exc:
                    await queue.put(("exc", exc))
                finally:
                    await queue.put(("eof", None))

            try:
                if current_sse_task is not None:
                    register_active_agent_run(run_id, current_sse_task, repo_id=prepared.repository_id)
                if read_lease is None:
                    read_lease = acquire_repository_read_lease(
                        prepared.repository_id,
                        conflict_message=(
                            "Repository is currently locked for ingestion, analysis, embedding sync, or deletion."
                        ),
                    )
                if is_disconnected is not None and await is_disconnected():
                    raise _SseClientDisconnected("SSE client disconnected before initialization.")

                _remaining_timeout(prepared.deadline_monotonic)

                async with _OwnedSession(session_factory()) as init_db:
                    repo_res = await _await_with_deadline(
                        init_db.execute(
                            select(Repository)
                            .where(Repository.id == prepared.repository_id)
                            .with_for_update(read=True)
                        ),
                        prepared.deadline_monotonic,
                    )
                    repo = repo_res.scalar_one_or_none()
                    if repo is None or (
                        prepared.user_id is not None and repo.user_id != prepared.user_id
                    ):
                        await init_db.rollback()
                        terminal_handled = True
                        yield _format_sse("error", {"detail": "Target repository was not found."})
                        return
                    if repo.status in DELETING_REPOSITORY_STATUSES:
                        await init_db.rollback()
                        terminal_handled = True
                        yield _format_sse(
                            "error",
                            {"detail": "Repository is pending or undergoing deletion."},
                        )
                        return

                    if is_disconnected is not None and await is_disconnected():
                        await init_db.rollback()
                        raise _SseClientDisconnected("SSE client disconnected during preflight.")

                    run_row = AgentRun(
                        id=run_id,
                        user_id=prepared.user_id,
                        repository_id=repo.id,
                        conversation_id=prepared.conversation_id,
                        query=prepared.query,
                        requested_agent=prepared.requested_agent,
                        routed_agent="pending",
                        routing_reason="Execution started.",
                        used_rag_bypass=False,
                        evidence_available=False,
                        grounded=False,
                        grounding_status=GROUNDING_UNGROUNDED,
                        abstained=False,
                        status="running",
                        model_name=self.llm_client.model,
                    )
                    run_attempted = True
                    init_db.add(run_row)
                    await _await_with_deadline(init_db.commit(), prepared.deadline_monotonic)

                if is_disconnected is not None and await is_disconnected():
                    raise _SseClientDisconnected("SSE client disconnected after run initialization.")

                task = asyncio.create_task(_task_runner())
                register_active_agent_run(run_id, task, repo_id=prepared.repository_id)
                task.add_done_callback(_on_bg_task_done)

                while True:
                    if is_disconnected is not None and await is_disconnected():
                        raise _SseClientDisconnected("SSE client disconnected.")

                    try:
                        kind, payload = await asyncio.wait_for(queue.get(), timeout=0.05)
                    except asyncio.TimeoutError:
                        if task.done() and queue.empty():
                            break
                        continue

                    if kind == "eof":
                        break
                    if kind == "metadata":
                        yield _format_sse("metadata", payload)
                    elif kind == "step":
                        yield _format_sse("step", payload)
                    elif kind == "done":
                        terminal_handled = True
                        final_answer = str(payload.get("answer") or "")
                        for i in range(0, len(final_answer), 48):
                            if is_disconnected is not None and await is_disconnected():
                                raise _SseClientDisconnected("SSE client disconnected during token emit.")
                            yield _format_sse("token", {"token": final_answer[i : i + 48]})
                        yield _format_sse("done", payload)
                    elif kind == "exc":
                        exc: BaseException = payload
                        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                        is_cancel = isinstance(exc, (asyncio.CancelledError, GeneratorExit))
                        is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or (
                            isinstance(exc, LlmServiceError) and exc.is_timeout
                        )
                        term_status = (
                            "cancelled" if is_cancel else ("timed_out" if is_timeout else "failed")
                        )
                        safe_msg = sanitize_public_error(exc, is_timeout=is_timeout)
                        logger.error(
                            "phase6_sse_agent_error",
                            run_id=str(run_id),
                            repo_id=str(prepared.repository_id),
                            status=term_status,
                            exc_type=type(exc).__name__,
                            error=str(exc),
                        )
                        terminal_handled = True
                        await self._persist_terminal_fallback(
                            run_id=run_id,
                            status=term_status,
                            error_message=safe_msg,
                            elapsed_ms=elapsed_ms,
                        )
                        yield _format_sse(
                            "error",
                            {"detail": safe_msg, "run_id": str(run_id), "status": term_status},
                        )
                        break

                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(task, return_exceptions=True)),
                    timeout=SSE_TASK_DRAIN_TIMEOUT,
                )
                if run_attempted and not terminal_handled:
                    terminal_handled = True
                    await self._persist_terminal_fallback(
                        run_id=run_id,
                        status="failed",
                        error_message="Agent stream exited unexpectedly.",
                        elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    )
            except (_SseClientDisconnected, asyncio.CancelledError, GeneratorExit) as cancel_exc:
                # If disconnect arrives inside __anext__, Starlette's task group
                # will keep cancelling every await until the sender exits.
                with CancelScope(shield=True):
                    drained, drain_cancelled = await _cancel_and_drain_bg_task()
                    if run_attempted and not terminal_handled:
                        terminal_handled = True
                        err_msg = (
                            "Agent execution was cancelled."
                            if drained
                            else "Agent execution cancelled; background cleanup exceeded drain deadline."
                        )
                        await self._persist_terminal_fallback(
                            run_id=run_id,
                            status="cancelled",
                            error_message=err_msg,
                            elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                        )
                if not isinstance(cancel_exc, _SseClientDisconnected):
                    raise
                if drain_cancelled:
                    raise asyncio.CancelledError("SSE request cancelled while draining disconnect cleanup.")
                return
            except Exception as outer_exc:
                drained, drain_cancelled = await _cancel_and_drain_bg_task()
                is_timeout = isinstance(outer_exc, (asyncio.TimeoutError, TimeoutError)) or (
                    isinstance(outer_exc, LlmServiceError) and outer_exc.is_timeout
                )
                term_status = "timed_out" if is_timeout else "failed"
                safe_msg = sanitize_public_error(outer_exc, is_timeout=is_timeout)
                if not drained and not is_timeout:
                    safe_msg = f"{safe_msg} (background cleanup exceeded drain deadline)."
                logger.error(
                    "phase6_sse_outer_error",
                    run_id=str(run_id),
                    repo_id=str(prepared.repository_id),
                    status=term_status,
                    exc_type=type(outer_exc).__name__,
                    error=str(outer_exc),
                )
                if run_attempted and not terminal_handled:
                    terminal_handled = True
                    await self._persist_terminal_fallback(
                        run_id=run_id,
                        status=term_status,
                        error_message=safe_msg,
                        elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    )
                if drain_cancelled:
                    raise asyncio.CancelledError("SSE request cancelled during error cleanup.") from outer_exc
                yield _format_sse(
                    "error",
                    {"detail": safe_msg, "run_id": str(run_id), "status": term_status},
                )
            finally:
                if task is not None and not task.done():
                    if not bg_cancel_sent:
                        bg_cancel_sent = True
                        task.cancel()
                    # Preserve registry, repository read lease, and admission slot until task truly stops!
                    register_lingering_agent_task(task)
                    logger.warning(
                        "phase6_sse_task_still_running_after_drain",
                        run_id=str(run_id),
                        repo_id=str(prepared.repository_id),
                    )
                else:
                    if task is not None:
                        unregister_active_agent_run(run_id, task)
                    if current_sse_task is not None:
                        unregister_active_agent_run(run_id, current_sse_task)
                    _release_leases()


        return _ManagedSseStream(prepared, _iter_sse_inner)

    @staticmethod
    async def list_runs(
        *,
        db: AsyncSession,
        repository_id: Optional[UUID] = None,
        user_id: Optional[UUID] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List stored agent runs ordered newest-first."""
        stmt = select(AgentRun, Repository.full_name).join(
            Repository, AgentRun.repository_id == Repository.id
        )
        if user_id is not None:
            stmt = stmt.where(AgentRun.user_id == user_id)
        if repository_id is not None:
            stmt = stmt.where(AgentRun.repository_id == repository_id)
        stmt = stmt.order_by(desc(AgentRun.created_at), desc(AgentRun.id)).limit(max(1, min(int(limit), 200)))
        rows = (await db.execute(stmt)).all()
        items: List[Dict[str, Any]] = []
        for run, repo_name in rows:
            is_grounded, g_status, is_abstained, ev_avail = normalize_agent_grounding(
                evidence_available=bool(run.evidence_available),
                grounded=bool(run.grounded),
                grounding_status=run.grounding_status,
                abstained=bool(run.abstained),
                status=run.status,
            )
            items.append(
                {
                    "id": run.id,
                    "repository_id": run.repository_id,
                    "repository_full_name": repo_name,
                    "query": run.query,
                    "requested_agent": run.requested_agent,
                    "routed_agent": run.routed_agent,
                    "used_rag_bypass": run.used_rag_bypass,
                    "evidence_available": ev_avail,
                    "grounded": is_grounded,
                    "grounding_status": g_status,
                    "abstained": is_abstained,
                    "status": run.status,
                    "steps_executed": run.steps_executed,
                    "tool_calls_count": run.tool_calls_count,
                    "model_name": run.model_name,
                    "total_latency_ms": run.total_latency_ms,
                    "created_at": run.created_at,
                    "completed_at": run.completed_at,
                }
            )
        return items

    @staticmethod
    async def get_run_detail(
        run_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        """Return full stored AgentRun detail including steps, findings, and source references."""
        run = await db.get(AgentRun, run_id)
        if run is None or (user_id is not None and run.user_id != user_id):
            raise AgentRunNotFoundError(f"Agent run '{run_id}' not found.")

        repo = await db.get(Repository, run.repository_id)
        step_rows = (
            await db.execute(
                select(AgentStepLog)
                .where(AgentStepLog.run_id == run.id)
                .order_by(AgentStepLog.step_index.asc())
            )
        ).scalars().all()

        ref_rows = (
            await db.execute(
                select(AgentSourceReference)
                .where(AgentSourceReference.run_id == run.id)
                .order_by(AgentSourceReference.rank.asc())
            )
        ).scalars().all()

        is_grounded, g_status, is_abstained, ev_avail = normalize_agent_grounding(
            evidence_available=bool(run.evidence_available),
            grounded=bool(run.grounded),
            grounding_status=run.grounding_status,
            abstained=bool(run.abstained),
            status=run.status,
        )

        return {
            "id": run.id,
            "repository_id": run.repository_id,
            "repository_full_name": repo.full_name if repo is not None else None,
            "query": run.query,
            "requested_agent": run.requested_agent,
            "routed_agent": run.routed_agent,
            "routing_reason": run.routing_reason,
            "used_rag_bypass": run.used_rag_bypass,
            "evidence_available": ev_avail,
            "grounded": is_grounded,
            "grounding_status": g_status,
            "abstained": is_abstained,
            "status": run.status,
            "final_answer": run.final_answer,
            "error_message": sanitize_public_text(run.error_message) if run.error_message else None,
            "steps_executed": run.steps_executed,
            "tool_calls_count": run.tool_calls_count,
            "model_name": run.model_name,
            "total_latency_ms": run.total_latency_ms,
            "prompt_tokens": run.prompt_tokens,
            "completion_tokens": run.completion_tokens,
            "rejected_citations": list(run.rejected_citations_json or []),
            "findings": list(run.findings_json or []),
            "created_at": run.created_at,
            "completed_at": run.completed_at,
            "steps": step_rows,
            "sources": ref_rows,
        }

    @staticmethod
    async def delete_run(
        run_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> None:
        """
        Safely delete a non-active `AgentRun` owned by `user_id` when supplied.
        When `user_id` is provided, verifies existence and ownership BEFORE checking active-run
        conflict so cross-user requests cannot probe active runs via HTTP 409.
        """
        if user_id is None and is_agent_run_active(run_id):
            raise AgentRunBusyError("Cannot delete an active agent run while execution is in progress.")

        run = (
            await db.execute(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
        ).scalar_one_or_none()
        if run is None or (user_id is not None and run.user_id != user_id):
            await db.rollback()
            raise AgentRunNotFoundError(f"Agent run '{run_id}' not found.")
        if run.status == "running" or is_agent_run_active(run_id):
            await db.rollback()
            raise AgentRunBusyError("Cannot delete an active agent run while execution is in progress.")

        await db.delete(run)
        await db.commit()

    @staticmethod
    async def recover_interrupted_runs(session: AsyncSession) -> int:
        """Reconcile durable execution markers before accepting work on a fresh worker.

        Both execution paths commit 'running' before starting inference. Process exit
        loses in-memory retries and their intended outcome. PostgreSQL rechecks the
        predicate after lock contention so recovery cannot replace a terminal winner.
        """
        result = await session.execute(
            update(AgentRun)
            .where(AgentRun.status == "running")
            .values(
                status="failed",
                grounded=False,
                grounding_status=GROUNDING_UNGROUNDED,
                abstained=False,
                error_message="Agent execution interrupted by server restart.",
                completed_at=datetime.now(timezone.utc),
            )
            .returning(AgentRun.id)
        )
        recovered = result.scalars().all()
        if recovered:
            await session.commit()
        return len(recovered)
