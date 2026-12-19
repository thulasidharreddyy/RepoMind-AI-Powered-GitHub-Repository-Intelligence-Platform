# RepoMind Phase 6 independent audit after Remediation 6

**Verdict — NOT READY**

15 December 2026 · Phase 6 remains open. Phase 7 has not started.

All **117 focused unit tests passed**. Each of the four original reproductions from the [previous independent audit](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_5.md) now gives the intended result. Two release blockers remain in the same areas. After disconnect the SSE pipeline can release both leases while inference or session cleanup is still running. The evidence evaluator can also confirm an open redirect that the cited operation does not support.

| Area | Independent result |
| --- | --- |
| B1 · SSE timeout | A resistant direct child kept both leases. A nested inference task and an execution-session close task each outlived both leases in separate reproductions. |
| B1 · Vector reads | Both preflights retained ownership across cancellation and the application drain. Final Python loop teardown has a narrower tracking limit described below. |
| B1 · FastAPI dependency teardown | Failure and cancellation released both unused leases exactly once with collection disabled and strong references retained. |
| A4 · Redirect evidence | The original fixed and dynamic pair was classified correctly. Conflicting operation names and a reassigned parameter still produced false confirmations. |
| Remediation 5 · Startup | Both agent routes stayed closed until successful reconciliation and session exit. Recovery failure prevented readiness. |

## 1. B1 blocker — Nested work can outlive both SSE leases

I drove the registered `POST /api/v1/agents/stream` route in process, blocked a body send and delivered `http.disconnect` at controlled points. I measured actual lease counters, live tasks, release calls and the repository lock. The normal five-second SSE drain was in effect. The session and engine were doubles. The model was a coroutine that held the real inference permit until released by the probe.

Counts below are **admission slots / repository readers / tracked agent tasks**. Each case started at `1 / 1 / 1`. At the response boundary the indicated task was still alive.

| Ordering | Counts after response | Releases per lease | Exclusive lock | Other evidence |
| --- | --- | ---: | --- | --- |
| One-second agent deadline, resistant `ask_question`, then disconnect | 1 / 1 / 1 | 0 | Rejected | Original reproduction passed twice. Lock succeeded after the child stopped. |
| One-second model timeout, resistant `ainvoke`, then disconnect | 0 / 0 / 0 | 1 | Acquired | `_guarded_invoke` was live and the sole inference permit remained occupied. |
| One-second agent deadline, execution session closing, then disconnect | 0 / 0 / 0 | 1 | Acquired | The `close` task was still blocked inside the installed SQLAlchemy exit protocol. |
| Disconnect before either model or agent timeout | 1 / 1 / 1 | 0 | Rejected | The same model double retained the permit and both leases until it exited. |

Both failing cases recorded `running` then `cancelled` in memory. Lifespan called the engine double's `dispose()` while the child was still alive. Releasing the model allowed its permit to return. The session-close task also finished when released. Neither case released the leases a second time. The model case reproduced twice before the combined replay below. The close case reproduced twice at the Starlette response level and again through FastAPI. The control released its child before lifespan exit. No deletion or real connection disposal was attempted. The probe acquired the same [repository lock](../../backend/app/services/repository_service.py) used by deletion at lines 707–722. It does not establish that a live model used the database or that a deletion would pass independent persisted-state checks.

**Why the direct case passes.** In [agent_service.py](../../backend/app/services/agent_service.py) lines 460–487, `_await_with_deadline` cancels and joins its immediate child through repeated cancellation. Lines 1596–1626, 2038–2045, 2113–2115 and 2240–2257 tie tracking and both leases to the pipeline. When that pipeline is still waiting for a direct child, the bounded response drain leaves a tracked owner. Separate response probes also passed twice each with deadline-first and shutdown-first cancellation, plus a disconnect-only control. Both release counts went from zero to one after child exit.

**Where ownership breaks.**

- **Inference.** The general RAG path at `agent_service.py` lines 1765–1773 awaits [RagService.ask_question](../../backend/app/services/rag_service.py) lines 402–449. [OllamaLlmClient.acomplete](../../backend/app/rag/llm_client.py) lines 146–159 wraps `_guarded_invoke` in its own `asyncio.wait_for`. Python 3.11.0 `asyncio/tasks.py` lines 478–492 await cancellation of the timed-out inner task. Disconnect cancels the outer RAG operation during that wait. Joining the RAG operation then succeeds while its inner task still runs. The order is possible with the defaults of 120 seconds for Ollama and 240 for the agent in [config.py](../../backend/app/core/config.py) lines 85 and 116.
- **Execution session.** The pipeline enters `async with session_factory()` at `agent_service.py` line 1632. SQLAlchemy 2.0.36 `ext/asyncio/session.py` lines 1078–1080 start a separate `close()` task and shield it. Cancelling its waiter can finish the pipeline while close continues. I used that installed `__aexit__` with a blocked close double. This case occurs after stream consumption, independently of the request dependency tested in section 4.

[concurrency.py](../../backend/app/services/concurrency.py) lines 173–195, 235–248 and 579–635 explain the observations. The repository lock sees no reader or active run, and the drain sees neither nested task. [main.py](../../backend/app/main.py) lines 119–156 consequently reaches disposal.

**Closure check.** Keep an owner visible until each real child finishes, including during repeated cancellation. Require a rejected exclusive lock, zero early releases and deferred disposal while it is live. After exit require one release per lease, a free inference permit and zero surviving owners. Keep both outer drains bounded.

## 2. A4 blocker — Unsupported redirect claims can still be verified

I passed synthetic chunks and separate claims through `evaluate_specialist_finding` and `aggregate_specialist_findings_detailed`. Both stages agreed in each example. The [aggregator](../../backend/app/agents/aggregator.py) re-evaluates findings at lines 88–99 and derives grounding at lines 212–230.

In the original two-`RedirectResponse` example, the fixed `local_target` on line 4 stayed `potential_issue` with `evidence_verified=false`. The dynamic `url` on line 5 was `confirmed_defect` with `evidence_verified=true`. Sharing `[app/go.py:1-5]` yielded `partially_grounded`. Generic wording about an arbitrary URL, conflicting lines and an operand pointing to the wrong line also remained unverified in the controls.

### An explicit operation can be ignored

~~~python
def go(url, use_local):
    local_target = "/home"
    if use_local:
        return redirect(local_target)
    return RedirectResponse(url)
~~~

~~~text
- [confirmed_defect] go allows open redirect in `redirect` via `url` in [app/go.py:1-5].
~~~

Only line 4 calls `redirect`. Only line 5 uses `url`. No single operation supports both hints. The claim became **`confirmed_defect`, true, `grounded`**. Replacing only the line 5 operand with `"/other"` downgraded the same claim. Changing only the wording to “via `redirect` using `url`” also downgraded it. With the dynamic line present, “in `redirect` on line 5” falsely verified too. Pairing the first false claim with a valid claim about `RedirectResponse` produced two confirmations and `grounded=true`.

[specialists.py](../../backend/app/agents/specialists.py) lines 1034–1055 exclude `redirect` from the general sink-name match, recognize it only in selected phrases and exclude it again as a possible operand. Even the explicit backticked name can therefore disappear. Lines 1060–1077 see a single match for the remaining operand or line and select the other call.

### A reassigned parameter can be mistaken for external input

~~~python
def go(url, use_local):
    external = url
    url, status = "/home", 302
    if use_local:
        return RedirectResponse(url, status_code=status)
    return RedirectResponse(external)
~~~

The two claims named `url` on line 5 and `external` on line 6, each citing `[app/go.py:1-6]`. Both became **`confirmed_defect`, true**, with `grounded=true`. The line 5 claim alone also verified. Splitting the tuple assignment into two ordinary assignments on the same line restored the correct fixed/dynamic pair and `partially_grounded`.

`specialists.py` lines 605–643 store the assignment target as the whole text `url, status`. Exact-name lookup at lines 741–745 misses that write. Lines 764–765 treat `url` as the original input parameter. Lines 924–940 and 2165–2179 then promote a fixed destination. This is a separate operand-resolution failure even when the operation is unambiguous.

**Closure check.** Respect every explicit sink, destination and location constraint together. A conflicting match or unresolved reassignment must stay unverified. Preserve the true dynamic result and check both stages, including aggregate grounding.

## 3. B1 — Vector reads during cancellation and shutdown

[CodeRetriever](../../backend/app/rag/retriever.py) lines 336 and 408–423 route the vector count, query embedding and similarity query through `run_vector_read`. [EmbeddingService](../../backend/app/embeddings/embedding_service.py) lines 262–264 offload the synchronous embedding. [AgentService](../../backend/app/services/agent_service.py) lines 939–970, 1493–1517, 1562–1567, 1591–1626 and 2038–2045 establish the run or preflight scope. [AgentVectorReads](../../backend/app/services/concurrency.py) lines 446–533 shield the operation, transfer surviving tasks to the lingering registry and release deferred leases in the last wrapper's `finally`. Both drains skip cancellation of those tasks at lines 566 and 626.

I blocked a synchronous `count_vectors` on a thread event in the real retriever. For **both `run_agent` and `prepare_stream`**, cancelling the request left `1 / 1 / 1` and rejected the exclusive lock. Four probes used the normal ten-second application drain.

- With a 0.2-second read, the worker finished before the cached store closed. Counts were zero and the engine double was disposed at lifespan exit.
- With a read held past the deadline, counts stayed `1 / 1 / 1`. Neither the store nor the engine was closed. Releasing the worker returned all counts to zero, enabled the exclusive lock and allowed a subsequent shutdown to dispose resources. [chroma_store.py](../../backend/app/vector_store/chroma_store.py) lines 220–224 and 450–456 define the count and cache-close boundaries.

**Final loop teardown limit.** I also let `asyncio.run` exit with the thread still blocked after a shortened 0.1-second lifespan drain. For both entry points a done callback on the sole surviving owner observed a cancelled wrapper, `0 / 0 / 0` and a still-running thread before it signalled the thread to finish. No cache close or engine disposal occurred. Python 3.11 `asyncio/runners.py` lines 65–77 cancel pending tasks before joining the default executor. Uvicorn `server.py` line 65 uses this runner. Thus the application protects survivors through its own drain, but its counters cease to represent live threads during final runner teardown. Admission was closed and no concurrent request or premature store disposal was demonstrated at that boundary. The application deadline cannot guarantee process exit for a stuck thread.

## 4. B1 — FastAPI releases unconsumed streams explicitly

[agents.py](../../backend/app/api/v1/endpoints/agents.py) lines 131–143 and 170–186 enter an exit stack before [get_db](../../backend/app/database/session.py) lines 77–84. The stack registers `prepared.close` and disarms it only on normal unwind. Construction failure calls close directly. Installed FastAPI `routing.py` lines 290–309 and 342–355 unwind dependencies before Starlette `routing.py` line 74 invokes the response. The response then owns iterator cleanup at `agents.py` lines 112–128. `PreparedAgentStream.close` detaches fallback finalizers and releases unused leases at `agent_service.py` lines 548–564.

I disabled cyclic GC, retained the prepared object, iterator and both lease objects, and posted through HTTPX's ASGI transport. During a blocked session close, counts were `1 / 1 / 0`. On a close exception and on cancellation, counts were immediately `0 / 0 / 0`, with one release per lease, no run and no commits. Repeated close did not increment either count. The exclusive lock succeeded. The HTTP 200 control recorded `running` then `completed` with the same final counts. The focused suite also exercised a returned 500, dependency override failure, response construction failure and send errors.

## 5. Remediation 5 — Startup remains gated

[main.py](../../backend/app/main.py) lines 55–116 close admission before the first database wait, reject a disconnected result, log and propagate agent recovery failures, and open admission only after session exit. [session.py](../../backend/app/database/session.py) lines 88–106 implement the health check. [agent_service.py](../../backend/app/services/agent_service.py) lines 2397–2420 update only `running` rows and commit matches. The service reserves at lines 939 and 1493 and checks again on first iteration at line 613. [concurrency.py](../../backend/app/services/concurrency.py) lines 378–436 enforce the loop-local gate. [agents.py](../../backend/app/api/v1/endpoints/agents.py) lines 53–60 map closure to HTTP 503.

I sent ASGI lifespan messages to the registered app in seven successive scenarios on one event loop. In-memory sessions paused the real health and recovery methods at the connection check, update, commit and session exit where applicable. Both agent endpoints returned **503 with zero preflight calls** at each pause, after failed startup and after shutdown.

- Offline database, update failure, commit failure, cancellation during commit and session-exit failure emitted `lifespan.startup.failed` without a ready log. The update and commit exceptions propagated by identity and logged `agent_run_recovery_check_failed`.
- Successful retries with one row and zero rows emitted startup and shutdown completion. Both endpoints reached a deliberate 404 repository sentinel only after startup. The zero-row case skipped commit.
- In a separate simultaneous update and disposal failure, disposal became the outer error. The update error remained logged and chained. Admission stayed closed.

These results apply to a single worker with ASGI lifespan enabled. Restart recovery reconciles committed markers. It cannot reconstruct an interrupted result or restore process-local retries.

## Independent execution and verification gaps

From `backend/` I ran the following commands using Python 3.11.0, FastAPI 0.115.5, Starlette 0.41.3, Uvicorn 0.32.1 and pytest 8.3.4.

~~~powershell
.\venv\Scripts\python.exe -B -c "import os,sys; from dotenv import dotenv_values; from importlib.metadata import version; print(sys.version.split()[0], *(p+'='+version(p) for p in ('fastapi','starlette','uvicorn','pytest'))); print('TEST_DATABASE_URL configured' if os.environ.get('TEST_DATABASE_URL',dotenv_values('.env').get('TEST_DATABASE_URL')) else 'TEST_DATABASE_URL unset')"
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/unit/test_phase6_agents.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_stream_teardown.py tests/unit/test_phase6_vector_ownership.py
~~~

**Observed in this audit.** The target check printed `TEST_DATABASE_URL unset`. The six-file unit selection passed **117 tests in 43.24 seconds, exit 0**. I inspected the tests listed in the command, particularly `test_phase6_sse_response.py` lines 274–356, `test_phase6_vector_ownership.py` lines 21–158, `test_phase6_stream_teardown.py` lines 19–149, `test_phase6_audit_remediation_unit.py` lines 202–303 and `test_phase6_shutdown.py` lines 23–95 and 170–226. The supplementary probes used PowerShell here-strings piped to `.\venv\Scripts\python.exe -B -` with `tests.conftest` imported first. The probes are separate from the pytest total. A probe that prints a reproduced failure may exit normally.

**Historical only.** [Remediation 6](PHASE6_FINAL_REMEDIATION_6.md) reported 117 passes in 12.51 seconds on its final run. The [audit after Remediation 5](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_5.md) reported 77 in 11.00 seconds. Neither result contributes to the independent count.

**Unexecuted.** I checked [unit configuration](../../backend/tests/conftest.py) and [integration safeguards](../../backend/tests/integration/conftest.py). With no explicit test target, I did not contact PostgreSQL, run migrations or execute `tests/integration/test_agents_integration.py`, `test_phase6_shutdown.py` or `test_phase6_audit_remediation_integration.py`. Durable recovery, row-lock contention, persisted classifications and database-backed API results remain unverified here. No live Ollama inference, benchmark, real Chroma collection, frontend or broad backend suite was used.

## Workspace integrity

I audited the existing working tree on `main` at `35f563157c3d7318d80726f13e9e1976ac20864e`. I used `Get-Location`, `git rev-parse HEAD`, `git status --short --branch --untracked-files=all`, `git diff --name-status`, `git diff --cached --name-status` and `git diff --check`. The index was empty. The whitespace check exited 0 with line-ending warnings. SHA-256 comparisons using `Get-FileHash` matched all 93 Python files under `backend/app` and `backend/tests` before and after execution.

The only file added by this audit is `docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_6.md`. All pre-existing changes remain in place. No source or test edits, staging, commit, push, reset, revert or baseline change occurred.

<details>
<summary>Reproduce SSE timeouts, disconnect and the passing control</summary>

Run from `backend/` with the test virtual environment.

~~~powershell
@'
import tests.conftest
import asyncio, json, logging, pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from sqlalchemy.ext.asyncio import AsyncSession
from tests.unit.test_phase6_sse_response import _Exchange, _Session, SCOPE
from tests.unit.test_phase6_shutdown import _mock_startup
from app import main
from app.database import session as db
from app.api.v1.endpoints import agents
from app.services import concurrency as c, agent_service as svc, rag_service as rag
from app.rag.llm_client import OllamaLlmClient
logging.disable(logging.CRITICAL)

async def probe(case):
    with pytest.MonkeyPatch.context() as mp:
        _mock_startup(mp)
        ex, waiting = _Exchange(), asyncio.Event()
        mp.setattr(svc.settings, 'agent_timeout_seconds', 1 if case == 'close' else 60)
        if case == 'close':
            class Execution(_Session):
                __aexit__ = AsyncSession.__aexit__
                async def close(self):
                    ex.child = asyncio.current_task()
                    waiting.set()
                    await ex.finish.wait()
            execution = Execution()
            execution.repo = ex.db.repo
            sessions = iter([ex.db, execution])
            ex.service._session_factory = lambda: next(sessions, ex.db)
        else:
            async def invoke(messages):
                ex.child = asyncio.current_task()
                ex.running.set()
                while not ex.finish.is_set():
                    try: await ex.finish.wait()
                    except asyncio.CancelledError: waiting.set()
                raise asyncio.CancelledError
            client = OllamaLlmClient(chat_model=SimpleNamespace(ainvoke=invoke),
                timeout=1 if case == 'model' else 60, max_concurrent_inferences=1)
            lookup = AsyncMock(return_value=(ex.db.repo, [object()], 'test'))
            mp.setattr(rag, 'build_langchain_messages_with_budget', lambda *a, **kw: ([], a[1], 0))
            ex.service.rag_service = rag.RagService(
                retriever=SimpleNamespace(retrieve=lookup), llm_client=client)
        ex.db.close = AsyncMock()
        mp.setitem(main.app.dependency_overrides, agents.get_agent_service, lambda: ex.service)
        make_stream = ex.service.iter_sse_events
        def capture(prepared, **kw):
            ex.leases = (prepared._admission_lease, prepared._read_lease)
            for lease in ex.leases: lease.release = Mock(wraps=lease.release)
            return make_stream(prepared, **kw)
        ex.service.iter_sse_events = capture
        def snapshot():
            return (c.get_reserved_agent_run_count(), c.get_active_repository_readers(ex.db.repo.id),
                c.get_tracked_agent_task_count(), not ex.child.done(), c.get_inference_semaphore(1).locked(),
                tuple(l.release.call_count for l in ex.leases))
        first = True
        async def receive():
            nonlocal first
            if first:
                first = False
                data = dict(repository_id=str(ex.db.repo.id), query='Explain the project',
                            requested_agent='general_rag')
                return dict(type='http.request', body=json.dumps(data).encode(), more_body=False)
            return await ex.receive()
        scope = dict(SCOPE, asgi=dict(version='3.0', spec_version='2.3'), http_version='1.1',
                     scheme='http', query_string=b'', headers=[(b'content-type', b'application/json')])
        try:
            async with main.lifespan(main.app):
                mp.setattr(db, 'AsyncSessionLocal', lambda: ex.db)
                response = asyncio.create_task(main.app(scope, receive, ex.blocked_send))
                await asyncio.wait_for(ex.sending.wait(), 3)
                if case != 'control': await asyncio.wait_for(waiting.wait(), 3)
                if case == 'close': assert ex.cancelled.is_set()
                print(case, 'before disconnect', snapshot(), ex.child.get_coro().__qualname__)
                ex.disconnect.set()
                await asyncio.wait_for(response, 8)
                try:
                    async with c.acquire_repository_lock(ex.db.repo.id): writer = True
                except c.RepositoryBusyError: writer = False
                print('response returned', snapshot(), 'writer', writer, 'commits', ex.db.commits)
                if case == 'control': ex.finish.set()
            print('shutdown', snapshot(), 'disposed', main.app.state.engine_disposed)
        finally:
            ex.finish.set()
            await asyncio.gather(ex.child, response, return_exceptions=True)
        print('finished', snapshot())
for case in ('model', 'close', 'control'):
    asyncio.run(probe(case))
'@ | .\venv\Scripts\python.exe -B -
~~~

</details>

<details>
<summary>Reproduce redirect classifications and controls</summary>

Run from `backend/` with the test virtual environment.

~~~powershell
@'
import tests.conftest
from tests.unit.test_phase6_audit_remediation_unit import (
    _chunk, ROUTE_SECURITY, evaluate_specialist_finding, aggregate_specialist_findings_detailed)
def evaluate(source, *hints):
    end = len(source.splitlines())
    chunk = _chunk('app/go.py', symbol='go', start=1, end=end, text=source)
    summary = '\n'.join(f'- [confirmed_defect] go allows open redirect {h} in [app/go.py:1-{end}].' for h in hints)
    f = evaluate_specialist_finding(agent_name=ROUTE_SECURITY, summary_markdown=summary, prompt_chunks=[chunk])
    a = aggregate_specialist_findings_detailed(findings=[f], all_evidence_chunks=[chunk], prompt_visible_chunks=[chunk])
    def results(stage):
        return [(item['category'], item['evidence_verified']) for item in stage.structured_findings]
    assert results(f)==results(a) and len(results(a))==len(hints)
    print(hints, results(a), f.grounding_status, a.grounding_status, a.grounded)
source = '''def go(url, use_local):
    local_target = "/home"
    if use_local:
        return redirect(local_target)
    return RedirectResponse(url)'''
for end in ('"/other"', 'url'):
    print('line 5 operand', end)
    code=source.replace('RedirectResponse(url)',f'RedirectResponse({end})')
    for h in ('in `redirect` via `url`','via `redirect` using `url`','in `redirect` on line 5',
              'in `redirect`','via `url`', 'on lines 4 and 5', 'on line 5 to "/home"'):
        evaluate(code, h)
    evaluate(code, 'in `redirect` via `local_target`', 'in `RedirectResponse` via `url`')
    evaluate(code, 'in `redirect` via `url`', 'in `RedirectResponse` via `url`')
source = '''def go(url, use_local):
    external = url
    url, status = "/home", 302
    if use_local:
        return RedirectResponse(url, status_code=status)
    return RedirectResponse(external)'''
for code in (source,source.replace('url, status = "/home", 302','url = "/home"; status = 302')):
    print(code.splitlines()[2])
    evaluate(code, 'via `url` on line 5','via `external` on line 6')
    evaluate(code, 'via `url` on line 5')
'@ | .\venv\Scripts\python.exe -B -
~~~

</details>
