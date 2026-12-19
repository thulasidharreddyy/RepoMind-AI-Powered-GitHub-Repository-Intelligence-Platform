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
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Callable, Coroutine, Iterator, Optional, Sequence, Set, Tuple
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
_ACTIVE_COMPARISONS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[UUID, Tuple[asyncio.Task[Any], UUID, UUID]]]" = (
    weakref.WeakKeyDictionary()
)
_ADMISSION_SLOTS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, int]" = (
    weakref.WeakKeyDictionary()
)
_LINGERING_AGENT_TASKS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Set[asyncio.Task[Any]]]" = (
    weakref.WeakKeyDictionary()
)
# Cancelling a task awaiting a worker thread would hide the still-running read.
_DRAIN_ONLY_TASKS: "weakref.WeakSet[asyncio.Task[Any]]" = weakref.WeakSet()
_AGENT_VECTOR_READS: ContextVar[Optional["AgentVectorReads"]] = ContextVar(
    "agent_vector_reads", default=None
)
_SHUTTING_DOWN_LOOPS: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()
_CLOSED_AGENT_WRITES: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()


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


def acquire_dual_repository_read_leases(
    repo_a_id: UUID,
    repo_b_id: UUID,
    conflict_message: str = (
        "One of the target repositories is currently locked for ingestion, analysis, embedding sync, or deletion."
    ),
) -> Tuple[RepositoryReadLease, RepositoryReadLease]:
    """
    Atomically acquire read leases for both distinct repositories in canonical UUID order,
    releasing the first lease immediately if the second repository is locked/busy.
    Returned tuple order matches `(repo_a_id, repo_b_id)`.
    """
    ordered = sorted([repo_a_id, repo_b_id], key=str)
    first_lease = acquire_repository_read_lease(ordered[0], conflict_message=conflict_message)
    try:
        second_lease = acquire_repository_read_lease(ordered[1], conflict_message=conflict_message)
    except Exception:
        first_lease.release()
        raise
    if ordered[0] == repo_a_id:
        return first_lease, second_lease
    return second_lease, first_lease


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


def register_active_comparison(
    comparison_id: UUID,
    task: "asyncio.Task[Any]",
    *,
    repo_a_id: UUID,
    repo_b_id: UUID,
) -> None:
    """Track an active two-repository comparison background task on the current loop."""
    loop = asyncio.get_running_loop()
    comps = _ACTIVE_COMPARISONS_BY_LOOP.get(loop)
    if comps is None:
        comps = {}
        _ACTIVE_COMPARISONS_BY_LOOP[loop] = comps
    comps[comparison_id] = (task, repo_a_id, repo_b_id)


def unregister_active_comparison(
    comparison_id: UUID, task: Optional["asyncio.Task[Any]"] = None
) -> None:
    """Remove an active comparison task from tracking only if caller owns it (or omitted)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    comps = _ACTIVE_COMPARISONS_BY_LOOP.get(loop)
    if not comps:
        return
    entry = comps.get(comparison_id)
    if entry is None:
        return
    if task is None or entry[0] is task:
        comps.pop(comparison_id, None)


def is_comparison_active(comparison_id: UUID) -> bool:
    """Return True if `comparison_id` currently has an unfinished execution task."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    comps = _ACTIVE_COMPARISONS_BY_LOOP.get(loop)
    if not comps:
        return False
    entry = comps.get(comparison_id)
    if entry is None:
        return False
    if entry[0].done():
        comps.pop(comparison_id, None)
        return False
    return True


def has_active_agent_runs_for_repo(repo_id: UUID) -> bool:
    """Return True if any unfinished AgentRun or Comparison task references `repo_id`."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if runs:
        _prune_done_agent_runs(runs)
        if any(entry_repo_id == repo_id for (_task, entry_repo_id) in runs.values()):
            return True
    comps = _ACTIVE_COMPARISONS_BY_LOOP.get(loop)
    if comps:
        done_ids = [cid for cid, (task, _a, _b) in comps.items() if task.done()]
        for cid in done_ids:
            comps.pop(cid, None)
        if any(repo_id in (ra, rb) for (_t, ra, rb) in comps.values()):
            return True
    return False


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
    _CLOSED_AGENT_WRITES.discard(loop)


def close_agent_writes() -> None:
    """Seal late stream cleanup after the last live writer exits, before disposal."""
    _CLOSED_AGENT_WRITES.add(asyncio.get_running_loop())


def agent_writes_closed() -> bool:
    return asyncio.get_running_loop() in _CLOSED_AGENT_WRITES


def is_agent_shutdown_in_progress() -> bool:
    """Return True if application shutdown has started on the active loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return loop in _SHUTTING_DOWN_LOOPS


def ensure_agent_admission_open() -> None:
    """Reject both new reservations and first use of a stream prepared before shutdown."""
    if is_agent_shutdown_in_progress():
        raise ApplicationShuttingDownError(
            "Service is shutting down and not accepting new agent executions."
        )


def reserve_agent_run_slot(max_concurrent: Optional[int] = None) -> AgentAdmissionLease:
    """
    Atomically reserve one agent execution admission slot before yielding to any `await`.
    Rejects immediately during shutdown and respects both reserved slots and active tasks.
    """
    ensure_agent_admission_open()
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


def register_lingering_agent_task(task: "asyncio.Task[Any]", *, cancel_on_shutdown: bool = True) -> None:
    """Keep work that outlives its caller visible to the bounded shutdown drain."""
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
    if not cancel_on_shutdown:
        _DRAIN_ONLY_TASKS.add(task)
    if task in tasks:
        return
    tasks.add(task)

    def _discard(done: "asyncio.Task[Any]") -> None:
        bucket = _LINGERING_AGENT_TASKS_BY_LOOP.get(loop)
        if bucket is not None:
            bucket.discard(done)

    task.add_done_callback(_discard)


class AgentVectorReads:
    """Keep a run's leases until its last offloaded vector operation returns."""

    def __init__(self) -> None:
        self._pending: Set[asyncio.Task[Any]] = set()
        self._on_idle: Optional[Callable[[], None]] = None

    @contextmanager
    def track(self) -> Iterator[None]:
        # Child tasks inherit this run's owner, including calls through RAG or tools.
        token = _AGENT_VECTOR_READS.set(self)
        try:
            yield
        finally:
            _AGENT_VECTOR_READS.reset(token)

    def release_when_idle(
        self,
        admission: AgentAdmissionLease,
        reader: Optional[RepositoryReadLease],
        *,
        extra_readers: Sequence[RepositoryReadLease] = (),
    ) -> None:
        def release() -> None:
            for extra in extra_readers:
                extra.release()
            if reader is not None:
                reader.release()
            admission.release()

        if not self._pending:
            release()
            return
        # The caller can finish immediately. Shutdown must wait for these tasks
        # without cancelling the futures that signal actual thread completion.
        for task in self._pending:
            register_lingering_agent_task(task, cancel_on_shutdown=False)
        self._on_idle = release

    async def run(self, operation: Coroutine[Any, Any, Any]) -> Any:
        async def read():
            try:
                return await operation
            finally:
                # Release synchronously before the last task becomes done.
                # A drain can see task.done() before a done callback runs.
                self._pending.discard(task)
                if not self._pending and self._on_idle is not None:
                    release, self._on_idle = self._on_idle, None
                    release()

        task = asyncio.create_task(read())
        self._pending.add(task)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Hand off before the pipeline can finish, even if its own lease
            # release callback has not run yet.
            register_lingering_agent_task(task, cancel_on_shutdown=False)
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            raise


async def run_vector_read(operation: Coroutine[Any, Any, Any]) -> Any:
    """Shield offloaded work only inside an agent's repository read scope."""
    owner = _AGENT_VECTOR_READS.get()
    if owner is None:
        return await operation
    return await owner.run(operation)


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
        if t not in _DRAIN_ONLY_TASKS and t.cancelling() == 0:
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


def _tracked_agent_tasks() -> Set[asyncio.Task[Any]]:
    """Snapshot active and lingering tasks, counting a pipeline only once."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return set()
    unique_live: Set[asyncio.Task[Any]] = set()
    runs = _ACTIVE_AGENT_RUNS_BY_LOOP.get(loop)
    if runs:
        _prune_done_agent_runs(runs)
        for t, _ in runs.values():
            if not t.done():
                unique_live.add(t)
    comps = _ACTIVE_COMPARISONS_BY_LOOP.get(loop)
    if comps:
        done_ids = [cid for cid, (t, _a, _b) in comps.items() if t.done()]
        for cid in done_ids:
            comps.pop(cid, None)
        for t, _a, _b in comps.values():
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
    return unique_live


def get_tracked_agent_task_count() -> int:
    return len(_tracked_agent_tasks())


async def drain_all_agent_tasks(
    timeout: float = 10.0,
    *,
    pending_writes: Optional[Callable[[], Set[asyncio.Task[Any]]]] = None,
) -> int:
    """Cancel execution once and let terminal writes flush under one shared deadline.

    A cancelled request can register another task or schedule a database retry while
    unwinding. Refresh both registries until quiescent. asyncio.wait never cancels a
    write or waits beyond the deadline for a child that ignores cancellation.
    """
    begin_agent_shutdown()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, timeout)
    current = asyncio.current_task()
    cancelled = set()
    while True:
        tasks = _tracked_agent_tasks()
        for task in tasks:
            if task is current or task in cancelled or task in _DRAIN_ONLY_TASKS or task.cancelling():
                continue
            task.cancel()
            cancelled.add(task)
        if pending_writes is not None:
            tasks.update(pending_writes())
        remaining = deadline - loop.time()
        if not tasks or remaining <= 0 or current in tasks:
            return len(tasks)
        await asyncio.wait(tasks, timeout=min(remaining, 0.1), return_when=asyncio.FIRST_COMPLETED)
