"""
RepoMind Services – Process-Local Concurrency & Inference Coordination
======================================================================
Provides:
  1. Per-repository `asyncio.Lock` coordination preventing concurrent ingestion,
     Code Intelligence `/analyze`, embedding sync/deletion, and repository deletion.
  2. Application-wide asynchronous inference semaphore (`acquire_inference_permit`)
     shared across Phase 5 RAG and Phase 6 LangGraph agents to prevent overlapping CPU
     Ollama inferences from overloading local workstation RAM/CPU.
  3. Process-local active `AgentRun` task registry to coordinate SSE disconnect
     cancellation and prevent concurrent active-run deletion (HTTP 409).

Scope note: Coordination is process-local (suited for single-worker Uvicorn `--workers 1`
while Redis/Celery remain deferred). Multi-worker deployments require distributed coordination.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional, Set, Tuple
from uuid import UUID
import weakref

from app.core.config import settings

BUSY_REPOSITORY_STATUSES = ("connected", "fetching_tree", "fetching_files", "parsing")
DELETING_REPOSITORY_STATUSES = ("deleting", "delete_failed")

_LOCKS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[UUID, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)
_REPO_READERS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[UUID, int]]" = (
    weakref.WeakKeyDictionary()
)
_INFERENCE_SEMS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)
_ACTIVE_AGENT_RUNS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[UUID, Tuple[asyncio.Task[Any], Optional[UUID]]]]" = (
    weakref.WeakKeyDictionary()
)
_ADMISSION_SLOTS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, int]" = (
    weakref.WeakKeyDictionary()
)
_LINGERING_AGENT_TASKS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Set[asyncio.Task[Any]]]" = (
    weakref.WeakKeyDictionary()
)
_SHUTTING_DOWN_LOOPS: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()


class RepositoryBusyError(Exception):
    """Raised when an operation conflicts with an active repository ingestion, analysis, embedding, or deletion task."""


class RepositoryNotFoundError(Exception):
    """Raised when a target repository does not exist inside a locked critical section."""


class RepositoryInvalidStateError(Exception):
    """Raised when a repository is not in a valid state for the requested lifecycle step."""


class AgentRunBusyError(Exception):
    """Raised when attempting to delete an AgentRun that is actively executing."""


class ApplicationShuttingDownError(AgentRunBusyError):
    """Raised when new agent executions or admission reservations arrive during application shutdown."""


def get_repository_lock(repo_id: UUID) -> asyncio.Lock:
    """
    Return the process-local `asyncio.Lock` associated with `repo_id` for the
    currently running event loop.
    """
    loop = asyncio.get_running_loop()
    repo_locks = _LOCKS_BY_LOOP.get(loop)
    if repo_locks is None:
        repo_locks = {}
        _LOCKS_BY_LOOP[loop] = repo_locks

    lock = repo_locks.get(repo_id)
    if lock is None:
        lock = asyncio.Lock()
        repo_locks[repo_id] = lock
    return lock


def get_active_repository_readers(repo_id: UUID) -> int:
    """Return the count of active process-local read leases (e.g., running agents) for `repo_id`."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    readers = _REPO_READERS_BY_LOOP.get(loop)
    if not readers:
        return 0
    return int(readers.get(repo_id, 0))


class RepositoryReadLease:
    """Explicit, idempotent handle owning one non-exclusive repository read lease."""

    def __init__(self, loop: asyncio.AbstractEventLoop, repo_id: UUID) -> None:
        self.loop = loop
        self.repo_id = repo_id
        self._released = False

    def is_active(self) -> bool:
        return not self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        readers = _REPO_READERS_BY_LOOP.get(self.loop)
        if not readers:
            return
        current = int(readers.get(self.repo_id, 0))
        if current <= 1:
            readers.pop(self.repo_id, None)
        else:
            readers[self.repo_id] = current - 1


def acquire_repository_read_lease(
    repo_id: UUID,
    conflict_message: str = (
        "Repository is currently locked for ingestion, analysis, embedding sync, or deletion."
    ),
) -> RepositoryReadLease:
    """
    Atomically verify no exclusive write lock is held and return an explicit read lease
    whose lifetime can be tied directly to background task completion.
    """
    lock = get_repository_lock(repo_id)
    if lock.locked():
        raise RepositoryBusyError(conflict_message)

    loop = asyncio.get_running_loop()
    readers = _REPO_READERS_BY_LOOP.get(loop)
    if readers is None:
        readers = {}
        _REPO_READERS_BY_LOOP[loop] = readers
    readers[repo_id] = int(readers.get(repo_id, 0)) + 1
    return RepositoryReadLease(loop, repo_id)


@asynccontextmanager
async def acquire_repository_read(
    repo_id: UUID,
    conflict_message: str = (
        "Repository is currently locked for ingestion, analysis, embedding sync, or deletion."
    ),
) -> AsyncIterator[None]:
    """
    Atomically verify no exclusive repository write lock is held and acquire a
    non-exclusive process-local read lease without yielding between check and registration.
    """
    lease = acquire_repository_read_lease(repo_id, conflict_message=conflict_message)
    try:
        yield
    finally:
        lease.release()


@asynccontextmanager
async def acquire_repository_lock(
    repo_id: UUID,
    conflict_message: str = (
        "Repository ingestion, analysis, embedding sync, deletion, or an active agent run is already in progress for this repository."
    ),
) -> AsyncIterator[asyncio.Lock]:
    """
    Atomically verify neither an exclusive repository write lock nor any active read
    leases / running agent tasks exist for `repo_id`, then acquire the exclusive lock
    without yielding to the event loop between check and acquisition.
    """
    lock = get_repository_lock(repo_id)
    if lock.locked():
        raise RepositoryBusyError(conflict_message)
    if get_active_repository_readers(repo_id) > 0 or has_active_agent_runs_for_repo(repo_id):
        raise RepositoryBusyError(conflict_message)

    await lock.acquire()
    try:
        if get_active_repository_readers(repo_id) > 0 or has_active_agent_runs_for_repo(repo_id):
            raise RepositoryBusyError(conflict_message)
        yield lock
    finally:
        lock.release()


def get_inference_semaphore(max_concurrent: Optional[int] = None) -> asyncio.Semaphore:
    """
    Return the loop-scoped application-wide Ollama inference semaphore.
    Defaults to `settings.ollama_max_concurrent_inferences` (1 on CPU-only deployments).
    """
    limit = max(
        1,
        int(
            settings.ollama_max_concurrent_inferences
            if max_concurrent is None
            else max_concurrent
        ),
    )
    loop = asyncio.get_running_loop()
    sems = _INFERENCE_SEMS_BY_LOOP.get(loop)
    if sems is None:
        sems = {}
        _INFERENCE_SEMS_BY_LOOP[loop] = sems

    sem = sems.get(limit)
    if sem is None:
        sem = asyncio.Semaphore(limit)
        sems[limit] = sem
    return sem


def reset_inference_semaphores() -> None:
    """Reset inference semaphores cleanly for the current event loop (testing helper)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _INFERENCE_SEMS_BY_LOOP.pop(loop, None)


@asynccontextmanager
async def acquire_inference_permit(max_concurrent: Optional[int] = None) -> AsyncIterator[None]:
    """
    Acquire an application-wide Ollama inference permit shared across RAG and Agents.

    If cancelled while waiting in `await sem.acquire()`, no permit is leaked or over-released.
    Once acquired, `finally: sem.release()` executes reliably on normal completion,
    exceptions, timeouts, and post-acquire `asyncio.CancelledError`.
    """
    sem = get_inference_semaphore(max_concurrent)
    await sem.acquire()
    try:
        yield
    finally:
        sem.release()


def register_active_agent_run(
    run_id: UUID,
    task: "asyncio.Task[Any]",
    *,
    repo_id: Optional[UUID] = None,
) -> None:
    """Track an in-flight AgentRun background task (and repository association) on the current loop."""
    loop = asyncio.get_running_loop()
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if runs is None:
        runs = {}
        _ACTIVE_AGENT_RUNS_BY_LOOP[loop] = runs
    runs[run_id] = (task, repo_id)


def unregister_active_agent_run(run_id: UUID, task: Optional["asyncio.Task[Any]"] = None) -> None:
    """Remove an AgentRun from active task tracking only if caller owns it (or no task specified)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if not runs:
        return
    entry = runs.get(run_id)
    if entry is None:
        return
    if task is None or entry[0] is task:
        runs.pop(run_id, None)


def _prune_done_agent_runs(runs: "dict[UUID, Tuple[asyncio.Task[Any], Optional[UUID]]]") -> None:
    done_ids = [rid for rid, (task, _repo_id) in runs.items() if task.done()]
    for rid in done_ids:
        runs.pop(rid, None)


def is_agent_run_active(run_id: UUID) -> bool:
    """Return True if `run_id` has a live unfinished execution task on the current loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if not runs:
        return False
    entry = runs.get(run_id)
    if entry is None:
        return False
    if entry[0].done():
        runs.pop(run_id, None)
        return False
    return True


def has_active_agent_runs_for_repo(repo_id: UUID) -> bool:
    """Return True if any unfinished AgentRun task is associated with `repo_id`."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if not runs:
        return False
    _prune_done_agent_runs(runs)
    return any(entry_repo_id == repo_id for (_task, entry_repo_id) in runs.values())


def get_active_agent_run_count() -> int:
    """Return total active unfinished AgentRun tasks on the current event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if not runs:
        return 0
    _prune_done_agent_runs(runs)
    return len(runs)


class AgentAdmissionLease:
    """Atomic, idempotent admission slot handle preventing check-then-act burst races."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        current = int(_ADMISSION_SLOTS_BY_LOOP.get(self.loop, 0))
        if current <= 1:
            _ADMISSION_SLOTS_BY_LOOP.pop(self.loop, None)
        else:
            _ADMISSION_SLOTS_BY_LOOP[self.loop] = current - 1

    def release_threadsafe(self) -> None:
        if self._released:
            return
        try:
            if not self.loop.is_closed():
                running = None
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                if running is self.loop:
                    self.release()
                else:
                    self.loop.call_soon_threadsafe(self.release)
                return
        except RuntimeError:
            pass
        self.release()


def get_reserved_agent_run_count() -> int:
    """Return count of reserved/in-flight AgentRun admission slots on the current loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    return int(_ADMISSION_SLOTS_BY_LOOP.get(loop, 0))


def begin_agent_shutdown() -> None:
    """Stop accepting new agent executions and admission reservations on the current loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _SHUTTING_DOWN_LOOPS.add(loop)


def reset_agent_shutdown() -> None:
    """Clear shutdown rejection state on fresh startup/testing lifecycle."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _SHUTTING_DOWN_LOOPS.discard(loop)


def is_agent_shutdown_in_progress() -> bool:
    """Return True if application shutdown has started on the active loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return loop in _SHUTTING_DOWN_LOOPS


def reserve_agent_run_slot(max_concurrent: Optional[int] = None) -> AgentAdmissionLease:
    """
    Atomically reserve one agent execution admission slot before yielding to any `await`.
    Rejects immediately during shutdown and respects both reserved slots and active tasks.
    """
    if is_agent_shutdown_in_progress():
        raise ApplicationShuttingDownError(
            "Service is shutting down and not accepting new agent executions."
        )
    limit = max(
        1,
        int(settings.agent_max_concurrent_runs if max_concurrent is None else max_concurrent),
    )
    loop = asyncio.get_running_loop()
    reserved = int(_ADMISSION_SLOTS_BY_LOOP.get(loop, 0))
    active = get_active_agent_run_count()
    in_flight = max(reserved, active)
    if in_flight >= limit:
        raise AgentRunBusyError(
            f"Maximum concurrent agent executions ({limit}) reached. Retry shortly."
        )
    _ADMISSION_SLOTS_BY_LOOP[loop] = reserved + 1
    return AgentAdmissionLease(loop)


def register_lingering_agent_task(task: "asyncio.Task[Any]") -> None:
    """
    Track a background SSE/cleanup task that exceeded its bounded drain timeout so
    ownership is never lost and server shutdown/tests can observe or drain it cleanly.
    """
    if task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    tasks = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
    if tasks is None:
        tasks = set()
        _LINGERING_AGENT_TASKS_BY_LOOP[loop] = tasks
    tasks.add(task)

    def _discard(done: "asyncio.Task[Any]") -> None:
        bucket = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
        if bucket is not None:
            bucket.discard(done)

    task.add_done_callback(_discard)


def get_lingering_agent_task_count() -> int:
    """Return count of live background agent/cleanup tasks still winding down after timeout."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    tasks = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
    if not tasks:
        return 0
    done = [t for t in tasks if t.done()]
    for t in done:
        tasks.discard(t)
    return len(tasks)


async def drain_lingering_agent_tasks(timeout: float = 5.0) -> int:
    """
    Cancel and await any lingering background agent/cleanup tasks up to `timeout` seconds.
    Returns count of tasks still unfinished after the deadline.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    tasks = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
    if not tasks:
        return 0
    live = [t for t in list(tasks) if not t.done()]
    for t in live:
        # Avoid re-cancelling tasks already unwinding inside `asyncio.wait_for` on Python 3.11
        if t.cancelling() == 0:
            t.cancel()
    if live:
        try:
            await asyncio.wait_for(
                asyncio.shield(asyncio.gather(*live, return_exceptions=True)),
                timeout=max(0.05, float(timeout)),
            )
        except (asyncio.TimeoutError, TimeoutError):
            pass
    return get_lingering_agent_task_count()


def get_tracked_agent_task_count() -> int:
    """Return total unfinished tracked tasks (active runs + lingering background tasks)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    unique_live: Set[asyncio.Task[Any]] = set()
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if runs:
        _prune_done_agent_runs(runs)
        for t, _ in runs.values():
            if not t.done():
                unique_live.add(t)
    ling = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
    if ling:
        done = [t for t in ling if t.done()]
        for t in done:
            ling.discard(t)
        for t in ling:
            if not t.done():
                unique_live.add(t)
    return len(unique_live)


async def drain_all_agent_tasks(timeout: float = 10.0) -> int:
    """
    Enter shutdown gate, cancel all active & lingering agent tasks safely, and wait up to `timeout`.
    Returns count of tracked tasks still running after the deadline expires.
    """
    begin_agent_shutdown()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0

    candidates: Set[asyncio.Task[Any]] = set()
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if runs:
        _prune_done_agent_runs(runs)
        for t, _ in runs.values():
            if not t.done():
                candidates.add(t)
    ling = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
    if ling:
        for t in list(ling):
            if not t.done():
                candidates.add(t)

    current_task = asyncio.current_task()
    if current_task is not None:
        candidates.discard(current_task)

    for t in candidates:
        if t.cancelling() == 0:
            t.cancel()

    if candidates:
        try:
            await asyncio.wait_for(
                asyncio.shield(asyncio.gather(*list(candidates), return_exceptions=True)),
                timeout=max(0.05, float(timeout)),
            )
        except (asyncio.TimeoutError, TimeoutError):
            pass

    return get_tracked_agent_task_count()
