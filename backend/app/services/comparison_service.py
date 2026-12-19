"""
RepoMind Services – Phase 7 Multi-Repository Comparison Orchestrator
====================================================================
Coordinates dual-repository preflight checks, sorted dual `RepositoryReadLease`
acquisition, parallel isolated-session retrieval (`asyncio.gather`), balanced
`ModelTokenCounter` prompt assembly, shared `OLLAMA_MAX_CONCURRENT_INFERENCES=1`
synthesis, strict `[A:...]` / `[B:...]` citation verification, SSE disconnect
cancellation ownership, bounded terminal-write retry recovery, and PostgreSQL CRUD.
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
from sqlalchemy import desc, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.sanitizer import sanitize_public_error, sanitize_public_text
from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_UNGROUNDED,
)
from app.comparison.citations import (
    ComparisonCitationResult,
    parse_comparison_llm_output,
    validate_comparison_citations,
)
from app.comparison.metrics import collect_repo_comparison_metrics
from app.comparison.prompts import (
    build_comparison_messages,
    normalize_comparison_focus_areas,
    normalize_comparison_query,
)
from app.core.config import settings
from app.core.logging import get_logger
import app.database.session as db_session_mod
from app.models.comparison import Comparison, ComparisonSourceReference
from app.models.repository import Repository
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.rag.tokenizer import ModelTokenCounter
from app.rag.types import LlmServiceError, RagInputError, RetrievedChunk
from app.schemas.comparison import normalize_comparison_grounding
from app.services.agent_service import (
    _OwnedSession,
    _await_with_deadline,
    _join_shielded,
)
from app.services.concurrency import (
    DELETING_REPOSITORY_STATUSES,
    AgentAdmissionLease,
    AgentVectorReads,
    RepositoryBusyError,
    RepositoryNotFoundError,
    RepositoryReadLease,
    acquire_dual_repository_read_leases,
    agent_writes_closed,
    ensure_agent_admission_open,
    is_agent_shutdown_in_progress,
    is_comparison_active,
    register_active_comparison,
    register_lingering_agent_task,
    reserve_agent_run_slot,
    unregister_active_comparison,
)

logger = get_logger(__name__)

COMPARISON_ABSTENTION_TEXT = (
    "Neither repository yielded indexed code snippets with relevant evidence to ground a "
    "comparison. Deterministic structural metrics are attached, and no speculative analysis "
    "was generated."
)

TERMINAL_WRITE_TIMEOUT = 5.0
RECOVERY_MAX_RETRIES = 4
RECOVERY_BASE_BACKOFF = 0.25
RECOVERY_MAX_BACKOFF = 4.0
RECOVERY_DEADLINE_SECONDS = 30.0
SSE_DRAIN_TIMEOUT = 5.0


class ComparisonNotFoundError(Exception):
    """Raised when a requested Comparison UUID does not exist."""


class ComparisonBusyError(Exception):
    """Raised when attempting to delete a Comparison that is still running."""


class ComparisonTerminalConflictError(Exception):
    """Raised when a Comparison already transitioned to a terminal status before commit."""


class _ComparisonSseDisconnected(Exception):
    """Internal control-flow signal when SSE client disconnects."""


@dataclass
class PendingComparisonTerminalRecovery:
    """In-process retry state for a Comparison whose initial terminal DB write failed."""

    comparison_id: UUID
    status: str
    error_message: str
    elapsed_ms: int
    session_factory: Callable[[], Any]
    attempts: int = 1
    created_monotonic: float = field(default_factory=time.monotonic)
    deadline_monotonic: float = field(
        default_factory=lambda: time.monotonic() + RECOVERY_DEADLINE_SECONDS
    )
    last_error: Optional[str] = None
    task: Optional["asyncio.Task[None]"] = field(default=None, repr=False, compare=False)
    wake_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)


_PENDING_CMP_RECOVERIES_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[UUID, PendingComparisonTerminalRecovery]]" = (
    weakref.WeakKeyDictionary()
)
_CMP_TERMINAL_WRITES_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[asyncio.Task]]" = (
    weakref.WeakKeyDictionary()
)


def _format_sse(event: str, payload: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


def _sanitize_comparison_error(exc: BaseException, *, is_timeout: Optional[bool] = None) -> str:
    if isinstance(exc, ComparisonNotFoundError):
        return "Requested comparison was not found."
    if isinstance(exc, ComparisonBusyError):
        return "Cannot delete an active comparison while execution is still running."
    if isinstance(exc, ComparisonTerminalConflictError):
        return "Comparison already finished before terminal update could apply."
    return sanitize_public_error(exc, is_timeout=is_timeout)


async def _execute_comparison_terminal_row_write(
    *,
    session_factory: Callable[[], Any],
    comparison_id: UUID,
    status: str,
    error_message: str,
    elapsed_ms: int,
) -> bool:
    """Atomically transition a single `running` Comparison row via `SELECT ... FOR UPDATE`."""
    async with _OwnedSession(session_factory()) as cleanup_db:
        row_res = await cleanup_db.execute(
            select(Comparison)
            .where(Comparison.id == comparison_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        comp = row_res.scalar_one_or_none()
        if comp is None or comp.status != "running":
            await cleanup_db.rollback()
            return True

        is_grounded, g_status, is_abstained, ev_avail = normalize_comparison_grounding(
            evidence_available=False,
            grounded=False,
            grounding_status=GROUNDING_UNGROUNDED,
            abstained=False,
            status=status,
        )
        comp.evidence_available = ev_avail
        comp.grounded = is_grounded
        comp.grounding_status = g_status
        comp.abstained = is_abstained
        comp.status = status
        comp.error_message = sanitize_public_text(
            error_message, fallback="Comparison execution aborted."
        )
        comp.total_latency_ms = elapsed_ms
        comp.completed_at = datetime.now(timezone.utc)
        await cleanup_db.commit()
    return True


def _schedule_comparison_terminal_recovery(
    *,
    comparison_id: UUID,
    status: str,
    error_message: str,
    elapsed_ms: int,
    session_factory: Callable[[], Any],
    initial_error: str,
) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pending = _PENDING_CMP_RECOVERIES_BY_LOOP.get(loop)
    if pending is None:
        pending = {}
        _PENDING_CMP_RECOVERIES_BY_LOOP[loop] = pending
    if comparison_id in pending:
        return

    entry = PendingComparisonTerminalRecovery(
        comparison_id=comparison_id,
        status=status,
        error_message=error_message,
        elapsed_ms=elapsed_ms,
        session_factory=session_factory,
        attempts=1,
        deadline_monotonic=time.monotonic() + float(RECOVERY_DEADLINE_SECONDS),
        last_error=initial_error,
    )
    pending[comparison_id] = entry
    if is_agent_shutdown_in_progress():
        entry.wake_event.set()

    async def _worker() -> None:
        try:
            max_retries = max(1, int(RECOVERY_MAX_RETRIES))
            base_delay = max(0.005, float(RECOVERY_BASE_BACKOFF))
            max_delay = max(base_delay, float(RECOVERY_MAX_BACKOFF))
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
                    min(float(TERMINAL_WRITE_TIMEOUT), max(0.25, remaining_after_wait)),
                )
                entry.attempts += 1
                try:
                    await asyncio.wait_for(
                        _execute_comparison_terminal_row_write(
                            session_factory=entry.session_factory,
                            comparison_id=entry.comparison_id,
                            status=entry.status,
                            error_message=entry.error_message,
                            elapsed_ms=entry.elapsed_ms,
                        ),
                        timeout=write_budget,
                    )
                    return
                except asyncio.CancelledError:
                    entry.last_error = "Comparison recovery worker cancelled."
                    raise
                except Exception as exc:
                    entry.last_error = str(exc)
                    logger.warning(
                        "comparison_terminal_recovery_retry_failed",
                        comparison_id=str(entry.comparison_id),
                        attempt=entry.attempts,
                        error=str(exc),
                    )
                    if entry.wake_event.is_set():
                        entry.wake_event.clear()

            logger.error(
                "comparison_terminal_recovery_exhausted",
                comparison_id=str(entry.comparison_id),
                target_status=entry.status,
                attempts=entry.attempts,
            )
        except asyncio.CancelledError:
            logger.error(
                "comparison_terminal_recovery_cancelled_unresolved",
                comparison_id=str(entry.comparison_id),
                target_status=entry.status,
            )
        finally:
            bucket = _PENDING_CMP_RECOVERIES_BY_LOOP.get(loop)
            if bucket is not None and bucket.get(comparison_id) is entry:
                bucket.pop(comparison_id, None)

    entry.task = asyncio.create_task(_worker())


def pending_comparison_terminal_tasks(*, wake: bool = False) -> set[asyncio.Task]:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return set()
    tasks = set(_CMP_TERMINAL_WRITES_BY_LOOP.get(loop, ()))
    for entry in _PENDING_CMP_RECOVERIES_BY_LOOP.get(loop, {}).values():
        if wake:
            entry.wake_event.set()
        if entry.task is not None and not entry.task.done():
            tasks.add(entry.task)
    return tasks


def clear_comparison_recovery_state() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pending = _PENDING_CMP_RECOVERIES_BY_LOOP.pop(loop, None)
    if pending:
        for e in pending.values():
            if e.task is not None and not e.task.done() and e.task.cancelling() == 0:
                e.task.cancel()


def _remaining_timeout(deadline: float) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0.0:
        raise asyncio.TimeoutError("Comparison execution exceeded total deadline.")
    return rem


def _chunk_to_source_dict(
    chunk: RetrievedChunk,
    *,
    repository_side: str,
    repository_id: Optional[UUID],
    ref_id: Optional[UUID] = None,
) -> Dict[str, Any]:
    return {
        "id": ref_id,
        "repository_id": repository_id,
        "code_unit_id": chunk.code_unit_id,
        "repository_side": repository_side,
        "rank": chunk.rank,
        "file_path": chunk.file_path,
        "language": chunk.language,
        "unit_type": chunk.unit_type,
        "symbol_name": chunk.symbol_name,
        "start_line": chunk.start_line,
        "end_line": chunk.end_line,
        "similarity_score": chunk.similarity_score,
        "snippet": chunk.snippet,
        "included_in_prompt": bool(chunk.included_in_prompt),
        "cited_in_answer": bool(chunk.cited_in_answer),
    }


@dataclass
class PreparedComparisonStream:
    """
    Pre-validated request inputs plus shared admission lease and both sorted repository
    read leases with deterministic explicit cleanup (`close()`, `aclose()`, `release_unconsumed()`).
    """

    repository_a_id: UUID
    repository_b_id: UUID
    repository_a_full_name: str
    repository_b_full_name: str
    query: str
    focus_areas: List[str]
    top_k_per_repo: int
    deadline_monotonic: float
    comparison_id: UUID = field(default_factory=uuid.uuid4)
    started_perf: float = field(default_factory=time.perf_counter)
    user_id: Optional[UUID] = None
    _admission_lease: Optional[AgentAdmissionLease] = field(default=None, repr=False, compare=False)
    _read_lease_a: Optional[RepositoryReadLease] = field(default=None, repr=False, compare=False)
    _read_lease_b: Optional[RepositoryReadLease] = field(default=None, repr=False, compare=False)
    _consumed: bool = field(default=False, repr=False, compare=False)
    _closed: bool = field(default=False, repr=False, compare=False)
    _fin_adm: Optional[weakref.finalize] = field(default=None, init=False, repr=False, compare=False)
    _fin_a: Optional[weakref.finalize] = field(default=None, init=False, repr=False, compare=False)
    _fin_b: Optional[weakref.finalize] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._admission_lease is not None:
            self._fin_adm = weakref.finalize(self, self._admission_lease.release_threadsafe)
        if self._read_lease_a is not None:
            self._fin_a = weakref.finalize(self, self._read_lease_a.release)
        if self._read_lease_b is not None:
            self._fin_b = weakref.finalize(self, self._read_lease_b.release)

    def consume_leases(
        self,
    ) -> Tuple[
        Optional[AgentAdmissionLease],
        Optional[RepositoryReadLease],
        Optional[RepositoryReadLease],
    ]:
        if self._consumed:
            raise ComparisonBusyError("Prepared comparison stream has already been consumed.")
        if self._closed:
            raise ComparisonBusyError("Prepared comparison stream was closed before execution started.")
        self._consumed = True
        for fin in (self._fin_adm, self._fin_a, self._fin_b):
            if fin is not None:
                fin.detach()
        self._fin_adm = self._fin_a = self._fin_b = None
        adm, ra, rb = self._admission_lease, self._read_lease_a, self._read_lease_b
        self._admission_lease = self._read_lease_a = self._read_lease_b = None
        return adm, ra, rb

    def close(self) -> None:
        self._closed = True
        if self._consumed:
            return
        for fin in (self._fin_adm, self._fin_a, self._fin_b):
            if fin is not None:
                fin.detach()
        self._fin_adm = self._fin_a = self._fin_b = None
        if self._read_lease_b is not None:
            self._read_lease_b.release()
            self._read_lease_b = None
        if self._read_lease_a is not None:
            self._read_lease_a.release()
            self._read_lease_a = None
        if self._admission_lease is not None:
            self._admission_lease.release()
            self._admission_lease = None

    def release_unconsumed(self) -> None:
        self.close()

    async def aclose(self) -> None:
        self.close()


class _ManagedComparisonSseStream:
    """Async iterator wrapper guaranteeing deterministic lease release and shielded teardown."""

    def __init__(
        self,
        prepared: PreparedComparisonStream,
        agen_factory: Callable[[], AsyncIterator[str]],
    ) -> None:
        self._prepared = prepared
        self._agen_factory = agen_factory
        self._agen: Optional[AsyncIterator[str]] = None
        self._close_task: Optional[asyncio.Task[None]] = None
        self._closed = False

    def __aiter__(self) -> "_ManagedComparisonSseStream":
        return self

    async def __anext__(self) -> str:
        if self._closed:
            raise StopAsyncIteration
        if self._agen is None:
            try:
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
        await _join_shielded(self._close_task)

    async def athrow(self, typ: Any, val: Any = None, tb: Any = None) -> Any:
        if self._agen is None:
            self._closed = True
            self._prepared.release_unconsumed()
            if isinstance(typ, BaseException):
                raise typ
            raise typ(val)
        return await self._agen.athrow(typ, val, tb)


def _merge_unique_chunks(
    groups: Sequence[Sequence[RetrievedChunk]],
    *,
    limit: int,
) -> List[RetrievedChunk]:
    merged: List[RetrievedChunk] = []
    seen: set[Tuple[str, int, int, str]] = set()
    for grp in groups:
        for ch in grp:
            key = (ch.file_path, int(ch.start_line), int(ch.end_line), ch.symbol_name)
            if key in seen:
                continue
            seen.add(key)
            merged.append(
                RetrievedChunk(
                    rank=len(merged) + 1,
                    code_unit_id=ch.code_unit_id,
                    file_path=ch.file_path,
                    language=ch.language,
                    unit_type=ch.unit_type,
                    symbol_name=ch.symbol_name,
                    start_line=ch.start_line,
                    end_line=ch.end_line,
                    similarity_score=ch.similarity_score,
                    distance=ch.distance,
                    document=ch.document,
                    snippet=ch.snippet,
                    cited_in_answer=False,
                    included_in_prompt=False,
                )
            )
            if len(merged) >= limit:
                return merged
    return merged


def _build_retrieval_queries(query: str, focus_areas: Sequence[str]) -> List[str]:
    """Generate 1–2 concise semantic queries covering the requested comparison axes."""
    focus_terms: List[str] = []
    if "architecture" in focus_areas:
        focus_terms.append("application architecture router service database entrypoint")
    if "tech_stack" in focus_areas:
        focus_terms.append("dependencies configuration framework setup models")
    if "conventions" in focus_areas:
        focus_terms.append("error handling exceptions validation tests conventions")
    if "file_structure" in focus_areas:
        focus_terms.append("module initialization core utilities exports")

    queries = [query]
    if focus_terms:
        combined = " ".join(focus_terms[:2]).strip()
        if combined and combined.lower() != query.lower():
            queries.append(combined)
    return queries[:2]


class ComparisonService:
    """Orchestrates Phase 7 parallel dual-repository comparison runs, SSE streaming, and CRUD."""

    def __init__(
        self,
        *,
        retriever: Optional[CodeRetriever] = None,
        llm_client: Optional[OllamaLlmClient] = None,
        token_counter: Optional[ModelTokenCounter] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.retriever = retriever or CodeRetriever()
        self.llm_client = llm_client or OllamaLlmClient(
            num_predict=settings.comparison_num_predict,
            temperature=settings.agent_temperature,
        )
        self.token_counter = token_counter
        self._session_factory = session_factory

    def _get_session_factory(self) -> Callable[[], Any]:
        return self._session_factory or db_session_mod.AsyncSessionLocal

    async def _gather_side_evidence(
        self,
        *,
        repo_id: UUID,
        repository_side: str,
        retrieval_queries: Sequence[str],
        top_k: int,
    ) -> Tuple[Repository, Dict[str, Any], List[RetrievedChunk]]:
        """
        Execute deterministic metrics extraction + semantic vector retrieval for ONE repository
        inside its own isolated PostgreSQL session (`_OwnedSession`) for safe parallel execution.
        """
        session_factory = self._get_session_factory()
        async with _OwnedSession(session_factory()) as side_db:
            repo, vec_count = await self.retriever.validate_repository_for_rag(repo_id, side_db)
            metrics = await collect_repo_comparison_metrics(
                repo=repo,
                repository_side=repository_side,
                db=side_db,
            )

            retrieved_batches: List[List[RetrievedChunk]] = []
            if vec_count > 0:
                per_query_k = max(2, min(top_k, 10))
                for rq in retrieval_queries:
                    _, hits, _ = await self.retriever.retrieve(
                        repo_id=repo_id,
                        query=rq,
                        db=side_db,
                        top_k=per_query_k,
                    )
                    retrieved_batches.append(hits)

            chunks = _merge_unique_chunks(retrieved_batches, limit=top_k)

            if callable(getattr(side_db, "__contains__", None)) and repo in side_db:
                side_db.expunge(repo)
            try:
                rollback_fn = getattr(side_db, "rollback", None)
                if callable(rollback_fn):
                    await rollback_fn()
            except Exception:
                pass
            return repo, metrics, chunks

    async def _gather_dual_repo_evidence(
        self,
        *,
        repo_a_id: UUID,
        repo_b_id: UUID,
        query: str,
        focus_areas: Sequence[str],
        top_k_per_repo: int,
        deadline: float,
    ) -> Tuple[
        Dict[str, Any],
        Dict[str, Any],
        List[RetrievedChunk],
        List[RetrievedChunk],
    ]:
        queries = _build_retrieval_queries(query, focus_areas)

        async def _both() -> Tuple[Any, Any]:
            return await asyncio.gather(
                self._gather_side_evidence(
                    repo_id=repo_a_id,
                    repository_side="A",
                    retrieval_queries=queries,
                    top_k=top_k_per_repo,
                ),
                self._gather_side_evidence(
                    repo_id=repo_b_id,
                    repository_side="B",
                    retrieval_queries=queries,
                    top_k=top_k_per_repo,
                ),
            )

        (_repo_a, metrics_a, chunks_a), (_repo_b, metrics_b, chunks_b) = await _await_with_deadline(
            _both(), deadline
        )
        return metrics_a, metrics_b, chunks_a, chunks_b

    @staticmethod
    def _build_all_source_dicts(
        *,
        repo_a_id: UUID,
        repo_b_id: UUID,
        all_chunks_a: Sequence[RetrievedChunk],
        all_chunks_b: Sequence[RetrievedChunk],
        cit_result: ComparisonCitationResult,
    ) -> List[Dict[str, Any]]:
        prompt_map_a = {
            (c.file_path, int(c.start_line), int(c.end_line), c.symbol_name): c
            for c in cit_result.chunks_a
        }
        prompt_map_b = {
            (c.file_path, int(c.start_line), int(c.end_line), c.symbol_name): c
            for c in cit_result.chunks_b
        }
        sources_out: List[Dict[str, Any]] = []

        for ch in all_chunks_a:
            key = (ch.file_path, int(ch.start_line), int(ch.end_line), ch.symbol_name)
            matched = prompt_map_a.get(key)
            final_ch = matched if matched is not None else RetrievedChunk(
                rank=ch.rank,
                code_unit_id=ch.code_unit_id,
                file_path=ch.file_path,
                language=ch.language,
                unit_type=ch.unit_type,
                symbol_name=ch.symbol_name,
                start_line=ch.start_line,
                end_line=ch.end_line,
                similarity_score=ch.similarity_score,
                distance=ch.distance,
                document=ch.document,
                snippet=ch.snippet,
                cited_in_answer=False,
                included_in_prompt=False,
            )
            sources_out.append(
                _chunk_to_source_dict(final_ch, repository_side="A", repository_id=repo_a_id)
            )

        for ch in all_chunks_b:
            key = (ch.file_path, int(ch.start_line), int(ch.end_line), ch.symbol_name)
            matched = prompt_map_b.get(key)
            final_ch = matched if matched is not None else RetrievedChunk(
                rank=ch.rank,
                code_unit_id=ch.code_unit_id,
                file_path=ch.file_path,
                language=ch.language,
                unit_type=ch.unit_type,
                symbol_name=ch.symbol_name,
                start_line=ch.start_line,
                end_line=ch.end_line,
                similarity_score=ch.similarity_score,
                distance=ch.distance,
                document=ch.document,
                snippet=ch.snippet,
                cited_in_answer=False,
                included_in_prompt=False,
            )
            sources_out.append(
                _chunk_to_source_dict(final_ch, repository_side="B", repository_id=repo_b_id)
            )

        return sources_out

    async def _persist_completed_comparison(
        self,
        *,
        db: AsyncSession,
        comparison_id: UUID,
        repo_a_id: UUID,
        repo_b_id: UUID,
        repo_a_full_name: str,
        repo_b_full_name: str,
        query: str,
        focus_areas: Sequence[str],
        metrics_a: Dict[str, Any],
        metrics_b: Dict[str, Any],
        structured_result: Dict[str, Any],
        summary_markdown: str,
        cit_result: ComparisonCitationResult,
        all_chunks_a: Sequence[RetrievedChunk],
        all_chunks_b: Sequence[RetrievedChunk],
        status: str,
        error_message: Optional[str],
        model_name: str,
        prompt_tokens: Optional[int],
        completion_tokens: Optional[int],
        total_latency_ms: int,
    ) -> Dict[str, Any]:
        row_res = await db.execute(
            select(Comparison).where(Comparison.id == comparison_id).with_for_update()
        )
        comp = row_res.scalar_one_or_none()
        if comp is None:
            await db.rollback()
            raise ComparisonNotFoundError(f"Comparison '{comparison_id}' no longer exists.")
        if comp.status != "running":
            await db.rollback()
            raise ComparisonTerminalConflictError(
                f"Comparison '{comparison_id}' already transitioned to '{comp.status}'."
            )

        is_grounded, g_status, is_abstained, ev_avail = normalize_comparison_grounding(
            grounded=cit_result.grounded,
            grounding_status=cit_result.grounding_status,
            abstained=cit_result.abstained,
            evidence_available=cit_result.evidence_available,
            status=status,
        )

        rejected_raws = [r.raw_text for r in cit_result.rejected_citations]
        comp.repository_a_full_name = repo_a_full_name
        comp.repository_b_full_name = repo_b_full_name
        comp.query = query
        comp.focus_areas_json = list(focus_areas)
        comp.status = status
        comp.evidence_available = ev_avail
        comp.grounded = is_grounded
        comp.grounding_status = g_status
        comp.abstained = is_abstained
        comp.repo_a_metrics_json = metrics_a
        comp.repo_b_metrics_json = metrics_b
        comp.comparison_result_json = structured_result
        comp.summary_markdown = summary_markdown
        comp.rejected_citations_json = rejected_raws
        comp.error_message = error_message
        comp.model_name = model_name
        comp.embedding_model = settings.embedding_model
        comp.prompt_tokens = prompt_tokens
        comp.completion_tokens = completion_tokens
        comp.total_latency_ms = total_latency_ms
        comp.completed_at = datetime.now(timezone.utc)

        source_dicts = self._build_all_source_dicts(
            repo_a_id=repo_a_id,
            repo_b_id=repo_b_id,
            all_chunks_a=all_chunks_a,
            all_chunks_b=all_chunks_b,
            cit_result=cit_result,
        )
        ref_models = [
            ComparisonSourceReference(
                comparison_id=comp.id,
                repository_id=s["repository_id"],
                code_unit_id=s["code_unit_id"],
                repository_side=s["repository_side"],
                rank=s["rank"],
                file_path=s["file_path"],
                language=s["language"],
                unit_type=s["unit_type"],
                symbol_name=s["symbol_name"],
                start_line=s["start_line"],
                end_line=s["end_line"],
                similarity_score=s["similarity_score"],
                snippet=s["snippet"],
                included_in_prompt=s["included_in_prompt"],
                cited_in_answer=s["cited_in_answer"],
            )
            for s in source_dicts
        ]
        if ref_models:
            db.add_all(ref_models)

        await db.commit()
        await db.refresh(comp)
        out_sources: List[Dict[str, Any]] = []
        for idx, sd in enumerate(source_dicts):
            item = dict(sd)
            item["id"] = ref_models[idx].id if idx < len(ref_models) else None
            out_sources.append(item)

        return {
            "id": comp.id,
            "repository_a_id": comp.repository_a_id,
            "repository_b_id": comp.repository_b_id,
            "repository_a_full_name": comp.repository_a_full_name,
            "repository_b_full_name": comp.repository_b_full_name,
            "query": comp.query,
            "focus_areas": list(focus_areas),
            "status": comp.status,
            "evidence_available": ev_avail,
            "grounded": is_grounded,
            "grounding_status": g_status,
            "abstained": is_abstained,
            "model_name": comp.model_name,
            "embedding_model": comp.embedding_model,
            "total_latency_ms": comp.total_latency_ms,
            "created_at": comp.created_at,
            "completed_at": comp.completed_at,
            "summary_markdown": comp.summary_markdown,
            "error_message": comp.error_message,
            "prompt_tokens": comp.prompt_tokens,
            "completion_tokens": comp.completion_tokens,
            "repo_a_metrics": metrics_a,
            "repo_b_metrics": metrics_b,
            "comparison_result": structured_result,
            "repo_a_validated_citations_count": len(cit_result.validated_a),
            "repo_b_validated_citations_count": len(cit_result.validated_b),
            "rejected_citations": rejected_raws,
            "sources": out_sources,
        }

    async def _persist_terminal_fallback(
        self,
        *,
        comparison_id: UUID,
        status: str,
        error_message: str,
        elapsed_ms: int,
    ) -> bool:
        if agent_writes_closed():
            return False

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        async def _attempt_write() -> bool:
            return await _execute_comparison_terminal_row_write(
                session_factory=self._get_session_factory(),
                comparison_id=comparison_id,
                status=status,
                error_message=error_message,
                elapsed_ms=elapsed_ms,
            )

        write_task = asyncio.create_task(_attempt_write())
        bucket = None
        if loop is not None:
            bucket = _CMP_TERMINAL_WRITES_BY_LOOP.get(loop)
            if bucket is None:
                bucket = set()
                _CMP_TERMINAL_WRITES_BY_LOOP[loop] = bucket
            bucket.add(write_task)

        try:
            await asyncio.wait_for(asyncio.shield(write_task), timeout=TERMINAL_WRITE_TIMEOUT)
            return True
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError) and not write_task.done():
                write_task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(write_task), timeout=1.5)
                except BaseException:
                    pass
                raise
            logger.error(
                "comparison_terminal_fallback_failed",
                comparison_id=str(comparison_id),
                target_status=status,
                error=str(exc),
            )
            _schedule_comparison_terminal_recovery(
                comparison_id=comparison_id,
                status=status,
                error_message=error_message,
                elapsed_ms=elapsed_ms,
                session_factory=self._get_session_factory(),
                initial_error=str(exc),
            )
            return False
        finally:
            if bucket is not None:
                bucket.discard(write_task)

    async def _validate_initial_pair(
        self,
        *,
        repo_a_id: UUID,
        repo_b_id: UUID,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
    ) -> Tuple[Repository, Repository]:
        ret_kwargs: Dict[str, Any] = {}
        if user_id is not None:
            ret_kwargs["user_id"] = user_id
        repo_a, _ = await self.retriever.validate_repository_for_rag(repo_a_id, db, **ret_kwargs)
        repo_b, _ = await self.retriever.validate_repository_for_rag(repo_b_id, db, **ret_kwargs)
        if callable(getattr(db, "__contains__", None)):
            if repo_a in db:
                db.expunge(repo_a)
            if repo_b in db:
                db.expunge(repo_b)
        return repo_a, repo_b

    async def run_comparison(
        self,
        *,
        repo_a_id: UUID,
        repo_b_id: UUID,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        query: Optional[str] = None,
        focus_areas: Optional[Sequence[str]] = None,
        top_k_per_repo: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Execute a complete synchronous multi-repository comparison and persist to PostgreSQL."""
        if repo_a_id == repo_b_id:
            raise RagInputError("Select two different repositories to compare.")

        started = time.perf_counter()
        deadline = time.monotonic() + float(settings.comparison_timeout_seconds)
        clean_q = normalize_comparison_query(query)
        clean_focus = normalize_comparison_focus_areas(focus_areas)
        top_k = int(
            settings.comparison_top_k_per_repo if top_k_per_repo is None else top_k_per_repo
        )

        admission_lease = reserve_agent_run_slot()
        lease_a: Optional[RepositoryReadLease] = None
        lease_b: Optional[RepositoryReadLease] = None
        try:
            lease_a, lease_b = acquire_dual_repository_read_leases(repo_a_id, repo_b_id)
        except Exception:
            admission_lease.release()
            raise

        reads = AgentVectorReads()
        comp_id = uuid.uuid4()
        current_task = asyncio.current_task()
        if current_task is not None:
            register_active_comparison(
                comp_id, current_task, repo_a_id=repo_a_id, repo_b_id=repo_b_id
            )

        persisted_initial = False
        try:
            with reads.track():
                repo_a, repo_b = await _await_with_deadline(
                    self._validate_initial_pair(
                        repo_a_id=repo_a_id, repo_b_id=repo_b_id, db=db, user_id=user_id
                    ),
                    deadline,
                )

                comp_row = Comparison(
                    id=comp_id,
                    user_id=user_id,
                    repository_a_id=repo_a.id,
                    repository_b_id=repo_b.id,
                    repository_a_full_name=repo_a.full_name,
                    repository_b_full_name=repo_b.full_name,
                    query=clean_q,
                    focus_areas_json=list(clean_focus),
                    status="running",
                    evidence_available=False,
                    grounded=False,
                    grounding_status=GROUNDING_UNGROUNDED,
                    abstained=False,
                    model_name=self.llm_client.model,
                    embedding_model=settings.embedding_model,
                )
                db.add(comp_row)
                await _await_with_deadline(db.commit(), deadline)
                persisted_initial = True

                metrics_a, metrics_b, chunks_a, chunks_b = await self._gather_dual_repo_evidence(
                    repo_a_id=repo_a.id,
                    repo_b_id=repo_b.id,
                    query=clean_q,
                    focus_areas=clean_focus,
                    top_k_per_repo=top_k,
                    deadline=deadline,
                )

                if not chunks_a and not chunks_b:
                    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                    abst_cit = ComparisonCitationResult(
                        chunks_a=[],
                        chunks_b=[],
                        evidence_available=False,
                        grounded=False,
                        grounding_status=GROUNDING_ABSTAINED,
                        abstained=True,
                    )
                    abst_struct = {
                        "overview": COMPARISON_ABSTENTION_TEXT,
                        "axes": [],
                        "similarities": [],
                        "differences": [],
                        "tradeoffs": [],
                    }
                    return await _await_with_deadline(
                        self._persist_completed_comparison(
                            db=db,
                            comparison_id=comp_id,
                            repo_a_id=repo_a.id,
                            repo_b_id=repo_b.id,
                            repo_a_full_name=repo_a.full_name,
                            repo_b_full_name=repo_b.full_name,
                            query=clean_q,
                            focus_areas=clean_focus,
                            metrics_a=metrics_a,
                            metrics_b=metrics_b,
                            structured_result=abst_struct,
                            summary_markdown=COMPARISON_ABSTENTION_TEXT,
                            cit_result=abst_cit,
                            all_chunks_a=[],
                            all_chunks_b=[],
                            status="abstained",
                            error_message=None,
                            model_name=self.llm_client.model,
                            prompt_tokens=0,
                            completion_tokens=0,
                            total_latency_ms=elapsed_ms,
                        ),
                        deadline,
                    )

                messages, inc_a, inc_b = build_comparison_messages(
                    query=clean_q,
                    focus_areas=clean_focus,
                    metrics_a=metrics_a,
                    metrics_b=metrics_b,
                    chunks_a=chunks_a,
                    chunks_b=chunks_b,
                    token_counter=self.token_counter,
                )

                llm_resp = await _await_with_deadline(
                    self.llm_client.acomplete(messages),
                    deadline,
                )

                cit_res = validate_comparison_citations(
                    answer_text=llm_resp.content,
                    prompt_chunks_a=inc_a,
                    prompt_chunks_b=inc_b,
                    abstained=False,
                )
                structured, markdown = parse_comparison_llm_output(
                    raw_text=llm_resp.content,
                    validated_a=cit_res.validated_a,
                    validated_b=cit_res.validated_b,
                    focus_areas=clean_focus,
                )
                elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))

                return await _await_with_deadline(
                    self._persist_completed_comparison(
                        db=db,
                        comparison_id=comp_id,
                        repo_a_id=repo_a.id,
                        repo_b_id=repo_b.id,
                        repo_a_full_name=repo_a.full_name,
                        repo_b_full_name=repo_b.full_name,
                        query=clean_q,
                        focus_areas=clean_focus,
                        metrics_a=metrics_a,
                        metrics_b=metrics_b,
                        structured_result=structured,
                        summary_markdown=markdown,
                        cit_result=cit_res,
                        all_chunks_a=chunks_a,
                        all_chunks_b=chunks_b,
                        status="completed",
                        error_message=None,
                        model_name=llm_resp.model_name,
                        prompt_tokens=llm_resp.prompt_tokens,
                        completion_tokens=llm_resp.completion_tokens,
                        total_latency_ms=elapsed_ms,
                    ),
                    deadline,
                )

        except (asyncio.CancelledError, GeneratorExit) as cancel_exc:
            if persisted_initial:
                with CancelScope(shield=True):
                    try:
                        await db.rollback()
                    except Exception:
                        pass
                    await self._persist_terminal_fallback(
                        comparison_id=comp_id,
                        status="cancelled",
                        error_message="Comparison execution was cancelled.",
                        elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    )
            raise cancel_exc

        except Exception as exc:
            try:
                await db.rollback()
            except Exception:
                pass
            if persisted_initial:
                is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or (
                    isinstance(exc, LlmServiceError) and exc.is_timeout
                )
                term_status = "timed_out" if is_timeout else "failed"
                with CancelScope(shield=True):
                    await self._persist_terminal_fallback(
                        comparison_id=comp_id,
                        status=term_status,
                        error_message=_sanitize_comparison_error(exc, is_timeout=is_timeout),
                        elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    )
            if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                raise LlmServiceError(
                    f"Comparison execution timed out after {settings.comparison_timeout_seconds}s.",
                    is_timeout=True,
                ) from exc
            raise

        finally:
            if current_task is not None:
                unregister_active_comparison(comp_id, current_task)
            reads.release_when_idle(
                admission_lease,
                lease_a,
                extra_readers=(lease_b,) if lease_b is not None else (),
            )

    async def prepare_stream(
        self,
        *,
        repo_a_id: UUID,
        repo_b_id: UUID,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        query: Optional[str] = None,
        focus_areas: Optional[Sequence[str]] = None,
        top_k_per_repo: Optional[int] = None,
    ) -> PreparedComparisonStream:
        """Preflight both repositories atomically and reserve leases before returning StreamingResponse."""
        if repo_a_id == repo_b_id:
            raise RagInputError("Select two different repositories to compare.")

        started_perf = time.perf_counter()
        deadline = time.monotonic() + float(settings.comparison_timeout_seconds)
        clean_q = normalize_comparison_query(query)
        clean_focus = normalize_comparison_focus_areas(focus_areas)
        top_k = int(
            settings.comparison_top_k_per_repo if top_k_per_repo is None else top_k_per_repo
        )

        admission_lease = reserve_agent_run_slot()
        try:
            lease_a, lease_b = acquire_dual_repository_read_leases(repo_a_id, repo_b_id)
        except Exception:
            admission_lease.release()
            raise

        reads = AgentVectorReads()
        comp_id = uuid.uuid4()
        current_task = asyncio.current_task()
        if current_task is not None:
            register_active_comparison(
                comp_id, current_task, repo_a_id=repo_a_id, repo_b_id=repo_b_id
            )

        try:
            with reads.track():
                repo_a, repo_b = await _await_with_deadline(
                    self._validate_initial_pair(
                        repo_a_id=repo_a_id, repo_b_id=repo_b_id, db=db, user_id=user_id
                    ),
                    deadline,
                )
                repo_a_id_val, repo_b_id_val = repo_a.id, repo_b.id
                repo_a_name, repo_b_name = repo_a.full_name, repo_b.full_name
                await db.rollback()
            return PreparedComparisonStream(
                repository_a_id=repo_a_id_val,
                repository_b_id=repo_b_id_val,
                repository_a_full_name=repo_a_name,
                repository_b_full_name=repo_b_name,
                query=clean_q,
                focus_areas=clean_focus,
                top_k_per_repo=top_k,
                deadline_monotonic=deadline,
                comparison_id=comp_id,
                started_perf=started_perf,
                user_id=user_id,
                _admission_lease=admission_lease,
                _read_lease_a=lease_a,
                _read_lease_b=lease_b,
            )
        except BaseException:
            reads.release_when_idle(
                admission_lease,
                lease_a,
                extra_readers=(lease_b,) if lease_b is not None else (),
            )
            raise
        finally:
            if current_task is not None:
                unregister_active_comparison(comp_id, current_task)

    def iter_sse_events(
        self,
        prepared: PreparedComparisonStream,
        *,
        is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> _ManagedComparisonSseStream:
        """Return a managed SSE stream with explicit cleanup, disconnect cancellation, and safe recovery."""

        async def _iter_inner() -> AsyncIterator[str]:
            session_factory = self._get_session_factory()
            started = prepared.started_perf
            comp_id = prepared.comparison_id
            run_attempted = False
            terminal_handled = False
            bg_cancel_sent = False
            task: Optional[asyncio.Task[Any]] = None
            current_sse_task = asyncio.current_task()
            queue: asyncio.Queue[Tuple[str, Any]] = asyncio.Queue()

            adm_lease, lease_a, lease_b = prepared.consume_leases()
            if adm_lease is None:
                adm_lease = reserve_agent_run_slot()
            reads = AgentVectorReads()

            async def _cancel_and_drain() -> Tuple[bool, bool]:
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
                            timeout=SSE_DRAIN_TIMEOUT,
                        )
                    except asyncio.CancelledError:
                        drain_cancelled = True
                except BaseException:
                    pass
                return task.done(), drain_cancelled

            def _release_leases() -> None:
                nonlocal adm_lease, lease_a, lease_b
                if adm_lease is not None:
                    reads.release_when_idle(
                        adm_lease,
                        lease_a,
                        extra_readers=(lease_b,) if lease_b is not None else (),
                    )
                    adm_lease = lease_a = lease_b = None

            def _on_bg_done(done_task: asyncio.Task[Any]) -> None:
                unregister_active_comparison(comp_id, done_task)
                _release_leases()

            async def _pipeline() -> None:
                async with _OwnedSession(session_factory()) as exec_db:
                    await queue.put(
                        (
                            "metadata",
                            {
                                "comparison_id": str(comp_id),
                                "repository_a_id": str(prepared.repository_a_id),
                                "repository_b_id": str(prepared.repository_b_id),
                                "repository_a_full_name": prepared.repository_a_full_name,
                                "repository_b_full_name": prepared.repository_b_full_name,
                                "focus_areas": prepared.focus_areas,
                            },
                        )
                    )

                    await queue.put(
                        (
                            "stage",
                            {
                                "stage": "retrieving",
                                "message": "Gathering metrics and code evidence in parallel across both repositories...",
                            },
                        )
                    )

                    metrics_a, metrics_b, chunks_a, chunks_b = await self._gather_dual_repo_evidence(
                        repo_a_id=prepared.repository_a_id,
                        repo_b_id=prepared.repository_b_id,
                        query=prepared.query,
                        focus_areas=prepared.focus_areas,
                        top_k_per_repo=prepared.top_k_per_repo,
                        deadline=prepared.deadline_monotonic,
                    )

                    await queue.put(
                        (
                            "metrics",
                            {
                                "repo_a_metrics": metrics_a,
                                "repo_b_metrics": metrics_b,
                                "chunks_a_count": len(chunks_a),
                                "chunks_b_count": len(chunks_b),
                            },
                        )
                    )

                    if not chunks_a and not chunks_b:
                        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
                        abst_cit = ComparisonCitationResult(
                            chunks_a=[],
                            chunks_b=[],
                            evidence_available=False,
                            grounded=False,
                            grounding_status=GROUNDING_ABSTAINED,
                            abstained=True,
                        )
                        abst_struct = {
                            "overview": COMPARISON_ABSTENTION_TEXT,
                            "axes": [],
                            "similarities": [],
                            "differences": [],
                            "tradeoffs": [],
                        }
                        detail = await _await_with_deadline(
                            self._persist_completed_comparison(
                                db=exec_db,
                                comparison_id=comp_id,
                                repo_a_id=prepared.repository_a_id,
                                repo_b_id=prepared.repository_b_id,
                                repo_a_full_name=prepared.repository_a_full_name,
                                repo_b_full_name=prepared.repository_b_full_name,
                                query=prepared.query,
                                focus_areas=prepared.focus_areas,
                                metrics_a=metrics_a,
                                metrics_b=metrics_b,
                                structured_result=abst_struct,
                                summary_markdown=COMPARISON_ABSTENTION_TEXT,
                                cit_result=abst_cit,
                                all_chunks_a=[],
                                all_chunks_b=[],
                                status="abstained",
                                error_message=None,
                                model_name=self.llm_client.model,
                                prompt_tokens=0,
                                completion_tokens=0,
                                total_latency_ms=elapsed_ms,
                            ),
                            prepared.deadline_monotonic,
                        )
                        await queue.put(("done", detail))
                        return

                    messages, inc_a, inc_b = build_comparison_messages(
                        query=prepared.query,
                        focus_areas=prepared.focus_areas,
                        metrics_a=metrics_a,
                        metrics_b=metrics_b,
                        chunks_a=chunks_a,
                        chunks_b=chunks_b,
                        token_counter=self.token_counter,
                    )

                    await queue.put(
                        (
                            "stage",
                            {
                                "stage": "synthesizing",
                                "message": "Generating grounded side-by-side comparison...",
                            },
                        )
                    )

                    raw_chunks: List[str] = []
                    prompt_tok: Optional[int] = None
                    comp_tok: Optional[int] = None
                    model_used = self.llm_client.model

                    async def _stream_llm() -> None:
                        nonlocal prompt_tok, comp_tok, model_used
                        async for delta in self.llm_client.astream(messages):
                            if delta.model_name:
                                model_used = delta.model_name
                            if delta.token:
                                raw_chunks.append(delta.token)
                                await queue.put(("token", {"token": delta.token}))
                            if delta.done:
                                prompt_tok = delta.prompt_tokens
                                comp_tok = delta.completion_tokens

                    await _await_with_deadline(_stream_llm(), prepared.deadline_monotonic)

                    full_text = "".join(raw_chunks).strip()
                    cit_res = validate_comparison_citations(
                        answer_text=full_text,
                        prompt_chunks_a=inc_a,
                        prompt_chunks_b=inc_b,
                        abstained=False,
                    )
                    structured, markdown = parse_comparison_llm_output(
                        raw_text=full_text,
                        validated_a=cit_res.validated_a,
                        validated_b=cit_res.validated_b,
                        focus_areas=prepared.focus_areas,
                    )
                    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))

                    detail = await _await_with_deadline(
                        self._persist_completed_comparison(
                            db=exec_db,
                            comparison_id=comp_id,
                            repo_a_id=prepared.repository_a_id,
                            repo_b_id=prepared.repository_b_id,
                            repo_a_full_name=prepared.repository_a_full_name,
                            repo_b_full_name=prepared.repository_b_full_name,
                            query=prepared.query,
                            focus_areas=prepared.focus_areas,
                            metrics_a=metrics_a,
                            metrics_b=metrics_b,
                            structured_result=structured,
                            summary_markdown=markdown,
                            cit_result=cit_res,
                            all_chunks_a=chunks_a,
                            all_chunks_b=chunks_b,
                            status="completed",
                            error_message=None,
                            model_name=model_used,
                            prompt_tokens=prompt_tok,
                            completion_tokens=comp_tok,
                            total_latency_ms=elapsed_ms,
                        ),
                        prepared.deadline_monotonic,
                    )
                    await queue.put(("done", detail))

            async def _run_guarded() -> None:
                nonlocal terminal_handled
                try:
                    with reads.track():
                        await _pipeline()
                except ComparisonTerminalConflictError as conflict_exc:
                    terminal_handled = True
                    await queue.put(
                        (
                            "error",
                            {
                                "detail": _sanitize_comparison_error(conflict_exc),
                                "comparison_id": str(comp_id),
                                "status": "failed",
                            },
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or (
                        isinstance(exc, LlmServiceError) and exc.is_timeout
                    )
                    term_status = "timed_out" if is_timeout else "failed"
                    safe_msg = _sanitize_comparison_error(exc, is_timeout=is_timeout)
                    if not terminal_handled:
                        terminal_handled = True
                        with CancelScope(shield=True):
                            await self._persist_terminal_fallback(
                                comparison_id=comp_id,
                                status=term_status,
                                error_message=safe_msg,
                                elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                            )
                    await queue.put(
                        (
                            "error",
                            {
                                "detail": safe_msg,
                                "comparison_id": str(comp_id),
                                "status": term_status,
                            },
                        )
                    )
                finally:
                    await queue.put(("__eof__", None))

            try:
                if current_sse_task is not None:
                    register_active_comparison(
                        comp_id,
                        current_sse_task,
                        repo_a_id=prepared.repository_a_id,
                        repo_b_id=prepared.repository_b_id,
                    )

                async def _init_row() -> None:
                    async with _OwnedSession(session_factory()) as init_db:
                        row_a = await init_db.get(Repository, prepared.repository_a_id)
                        row_b = await init_db.get(Repository, prepared.repository_b_id)
                        if (
                            row_a is None
                            or row_b is None
                            or (
                                prepared.user_id is not None
                                and (
                                    row_a.user_id != prepared.user_id
                                    or row_b.user_id != prepared.user_id
                                )
                            )
                        ):
                            raise RepositoryNotFoundError("Target repository was not found.")
                        if (
                            row_a.status in DELETING_REPOSITORY_STATUSES
                            or row_b.status in DELETING_REPOSITORY_STATUSES
                        ):
                            raise RepositoryBusyError("Target repository is unavailable or deleting.")
                        comp_row = Comparison(
                            id=comp_id,
                            user_id=prepared.user_id,
                            repository_a_id=prepared.repository_a_id,
                            repository_b_id=prepared.repository_b_id,
                            repository_a_full_name=prepared.repository_a_full_name,
                            repository_b_full_name=prepared.repository_b_full_name,
                            query=prepared.query,
                            focus_areas_json=list(prepared.focus_areas),
                            status="running",
                            evidence_available=False,
                            grounded=False,
                            grounding_status=GROUNDING_UNGROUNDED,
                            abstained=False,
                            model_name=self.llm_client.model,
                            embedding_model=settings.embedding_model,
                        )
                        init_db.add(comp_row)
                        await init_db.commit()

                await _await_with_deadline(_init_row(), prepared.deadline_monotonic)
                run_attempted = True

                task = asyncio.create_task(_run_guarded())
                register_active_comparison(
                    comp_id,
                    task,
                    repo_a_id=prepared.repository_a_id,
                    repo_b_id=prepared.repository_b_id,
                )
                task.add_done_callback(_on_bg_done)

                while True:
                    if is_disconnected is not None and await is_disconnected():
                        raise _ComparisonSseDisconnected()
                    try:
                        rem = _remaining_timeout(prepared.deadline_monotonic)
                    except (asyncio.TimeoutError, TimeoutError):
                        drained, drain_cancelled = await _cancel_and_drain()
                        err_msg = f"Comparison execution timed out after {settings.comparison_timeout_seconds}s."
                        if run_attempted and not terminal_handled:
                            terminal_handled = True
                            await self._persist_terminal_fallback(
                                comparison_id=comp_id,
                                status="timed_out",
                                error_message=err_msg,
                                elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                            )
                        if drain_cancelled:
                            raise asyncio.CancelledError("SSE request cancelled while draining timeout.")
                        yield _format_sse(
                            "error",
                            {"detail": err_msg, "comparison_id": str(comp_id), "status": "timed_out"},
                        )
                        break

                    try:
                        ev_name, ev_payload = await asyncio.wait_for(
                            queue.get(), timeout=min(0.25, rem)
                        )
                    except asyncio.TimeoutError:
                        continue

                    if ev_name == "__eof__":
                        await asyncio.gather(task, return_exceptions=True)
                        break
                    yield _format_sse(ev_name, ev_payload)
                    if ev_name in {"done", "error"}:
                        terminal_handled = True

            except (_ComparisonSseDisconnected, asyncio.CancelledError, GeneratorExit) as cancel_exc:
                with CancelScope(shield=True):
                    drained, drain_cancelled = await _cancel_and_drain()
                    if run_attempted and not terminal_handled:
                        terminal_handled = True
                        err_msg = (
                            "Comparison execution was cancelled."
                            if drained
                            else "Comparison execution cancelled; cleanup exceeded drain deadline."
                        )
                        await self._persist_terminal_fallback(
                            comparison_id=comp_id,
                            status="cancelled",
                            error_message=err_msg,
                            elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                        )
                if not isinstance(cancel_exc, _ComparisonSseDisconnected):
                    raise
                if drain_cancelled:
                    raise asyncio.CancelledError("SSE disconnected during drain.")
                return
            except Exception as outer_exc:
                drained, drain_cancelled = await _cancel_and_drain()
                is_timeout = isinstance(outer_exc, (asyncio.TimeoutError, TimeoutError)) or (
                    isinstance(outer_exc, LlmServiceError) and outer_exc.is_timeout
                )
                term_status = "timed_out" if is_timeout else "failed"
                safe_msg = _sanitize_comparison_error(outer_exc, is_timeout=is_timeout)
                if run_attempted and not terminal_handled:
                    terminal_handled = True
                    await self._persist_terminal_fallback(
                        comparison_id=comp_id,
                        status=term_status,
                        error_message=safe_msg,
                        elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
                    )
                if drain_cancelled:
                    raise asyncio.CancelledError("SSE error drain interrupted.") from outer_exc
                yield _format_sse(
                    "error",
                    {"detail": safe_msg, "comparison_id": str(comp_id), "status": term_status},
                )
            finally:
                if task is not None and not task.done():
                    if not bg_cancel_sent:
                        bg_cancel_sent = True
                        task.cancel()
                    register_lingering_agent_task(task)
                    logger.warning(
                        "comparison_sse_task_still_running_after_drain",
                        comparison_id=str(comp_id),
                    )
                else:
                    if task is not None:
                        unregister_active_comparison(comp_id, task)
                    if current_sse_task is not None:
                        unregister_active_comparison(comp_id, current_sse_task)
                    _release_leases()

        return _ManagedComparisonSseStream(prepared, _iter_inner)

    @staticmethod
    async def list_comparisons(
        *,
        db: AsyncSession,
        repository_id: Optional[UUID] = None,
        user_id: Optional[UUID] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        stmt = select(Comparison)
        if user_id is not None:
            stmt = stmt.where(Comparison.user_id == user_id)
        if repository_id is not None:
            stmt = stmt.where(
                or_(
                    Comparison.repository_a_id == repository_id,
                    Comparison.repository_b_id == repository_id,
                )
            )
        stmt = stmt.order_by(desc(Comparison.created_at), desc(Comparison.id)).limit(
            max(1, min(int(limit), 200))
        )
        rows = (await db.execute(stmt)).scalars().all()
        items: List[Dict[str, Any]] = []
        for comp in rows:
            is_g, g_stat, is_ab, ev_av = normalize_comparison_grounding(
                evidence_available=bool(comp.evidence_available),
                grounded=bool(comp.grounded),
                grounding_status=comp.grounding_status,
                abstained=bool(comp.abstained),
                status=comp.status,
            )
            items.append(
                {
                    "id": comp.id,
                    "repository_a_id": comp.repository_a_id,
                    "repository_b_id": comp.repository_b_id,
                    "repository_a_full_name": comp.repository_a_full_name,
                    "repository_b_full_name": comp.repository_b_full_name,
                    "query": comp.query,
                    "focus_areas": list(comp.focus_areas_json or []),
                    "status": comp.status,
                    "evidence_available": ev_av,
                    "grounded": is_g,
                    "grounding_status": g_stat,
                    "abstained": is_ab,
                    "model_name": comp.model_name,
                    "total_latency_ms": comp.total_latency_ms,
                    "created_at": comp.created_at,
                    "completed_at": comp.completed_at,
                }
            )
        return items

    @staticmethod
    async def get_comparison_detail(
        comparison_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        comp = await db.get(Comparison, comparison_id)
        if comp is None or (user_id is not None and comp.user_id != user_id):
            raise ComparisonNotFoundError(f"Comparison '{comparison_id}' not found.")

        ref_rows = (
            await db.execute(
                select(ComparisonSourceReference)
                .where(ComparisonSourceReference.comparison_id == comp.id)
                .order_by(
                    ComparisonSourceReference.repository_side.asc(),
                    ComparisonSourceReference.rank.asc(),
                )
            )
        ).scalars().all()

        is_g, g_stat, is_ab, ev_av = normalize_comparison_grounding(
            evidence_available=bool(comp.evidence_available),
            grounded=bool(comp.grounded),
            grounding_status=comp.grounding_status,
            abstained=bool(comp.abstained),
            status=comp.status,
        )
        cited_a = sum(1 for r in ref_rows if r.repository_side == "A" and r.cited_in_answer)
        cited_b = sum(1 for r in ref_rows if r.repository_side == "B" and r.cited_in_answer)

        return {
            "id": comp.id,
            "repository_a_id": comp.repository_a_id,
            "repository_b_id": comp.repository_b_id,
            "repository_a_full_name": comp.repository_a_full_name,
            "repository_b_full_name": comp.repository_b_full_name,
            "query": comp.query,
            "focus_areas": list(comp.focus_areas_json or []),
            "status": comp.status,
            "evidence_available": ev_av,
            "grounded": is_g,
            "grounding_status": g_stat,
            "abstained": is_ab,
            "model_name": comp.model_name,
            "embedding_model": comp.embedding_model,
            "total_latency_ms": comp.total_latency_ms,
            "created_at": comp.created_at,
            "completed_at": comp.completed_at,
            "summary_markdown": comp.summary_markdown,
            "error_message": sanitize_public_text(comp.error_message) if comp.error_message else None,
            "prompt_tokens": comp.prompt_tokens,
            "completion_tokens": comp.completion_tokens,
            "repo_a_metrics": comp.repo_a_metrics_json,
            "repo_b_metrics": comp.repo_b_metrics_json,
            "comparison_result": comp.comparison_result_json,
            "repo_a_validated_citations_count": cited_a,
            "repo_b_validated_citations_count": cited_b,
            "rejected_citations": list(comp.rejected_citations_json or []),
            "sources": ref_rows,
        }

    @staticmethod
    async def delete_comparison(
        comparison_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> None:
        if user_id is None and is_comparison_active(comparison_id):
            raise ComparisonBusyError(
                "Cannot delete an active comparison while execution is still in progress."
            )
        comp = (
            await db.execute(
                select(Comparison).where(Comparison.id == comparison_id).with_for_update()
            )
        ).scalar_one_or_none()
        if comp is None or (user_id is not None and comp.user_id != user_id):
            await db.rollback()
            raise ComparisonNotFoundError(f"Comparison '{comparison_id}' not found.")
        if comp.status == "running" or is_comparison_active(comparison_id):
            await db.rollback()
            raise ComparisonBusyError(
                "Cannot delete an active comparison while execution is still in progress."
            )
        await db.delete(comp)
        await db.commit()

    @staticmethod
    async def recover_interrupted_comparisons(
        session: AsyncSession,
        *,
        commit: bool = True,
    ) -> int:
        result = await session.execute(
            update(Comparison)
            .where(Comparison.status == "running")
            .values(
                status="failed",
                grounded=False,
                grounding_status=GROUNDING_UNGROUNDED,
                abstained=False,
                error_message="Comparison execution interrupted by server restart.",
                completed_at=datetime.now(timezone.utc),
            )
            .returning(Comparison.id)
        )
        recovered = result.scalars().all()
        if recovered and commit:
            await session.commit()
        return len(recovered)
