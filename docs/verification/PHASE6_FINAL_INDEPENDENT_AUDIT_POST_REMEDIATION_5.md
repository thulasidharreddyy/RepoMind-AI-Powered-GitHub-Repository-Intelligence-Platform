# RepoMind Phase 6 independent audit after Remediation 5

**Verdict — NOT READY**

14 December 2026 · Phase 6 remains open. Phase 7 has not started.

**The startup blocker is resolved for the supported single-worker deployment.** FastAPI rejected both agent routes throughout recovery and after every simulated startup failure. The worker admitted requests only after successful reconciliation and session exit.

**Four reproduced defects still prevent closure.** One changes which findings users see as verified. Two allow exclusive repository access while agent work is still live. One can hold capacity and block repository work after an aborted request. All 77 focused unit tests passed. The additional probes below exercised combinations those tests do not cover.

## Findings requiring remediation

### 1. B1 — A disconnect can release both leases while a cancelled child is still running

**Evidence.** I exercised the full `POST /api/v1/agents/stream` route with the existing `_Exchange` test double, a blocked body send and cancellation-resistant `ask_question()`. I set the agent deadline to one second and left the SSE drain at five seconds. I waited for the child to receive cancellation from the deadline, then delivered `http.disconnect` before letting the child finish. Both runs produced the same result. The control used the same response fixture with a disconnect before any deadline.

| Observation | Admission slots | Repository readers | Tracked tasks | Child still live | Exclusive repository lock |
| --- | ---: | ---: | ---: | --- | --- |
| Deadline fired, before disconnect | 1 | 1 | 1 | Yes | Unattempted |
| Response returned after disconnect | 0 | 0 | 0 | Yes | Acquired |
| Control with disconnect alone, before child exit | 1 | 1 | 1 | Yes | Rejected |

The full route recorded `running` then `cancelled` in the in-memory session. A separate response-level run with release spies showed each lease was released exactly once **too early**. In the control each release happened only after the child stopped. Starting the application drain first and then disconnecting also reproduced premature release twice. The engine double was disposed while the child was live and only `running` had been recorded in that ordering. This last sequence exercises the application drain directly. Uvicorn normally waits for requests before lifespan shutdown.

**Cause.** [agent_service.py](../../backend/app/services/agent_service.py) lines 460–461 and 1747–1755 use Python 3.11 `asyncio.wait_for`, which runs the operation in a child task. A deadline starts cancellation and waits for the child. Disconnect can cancel the parent during that wait at lines 1576–1595. The wrapper exits, and its completion callback releases the leases at lines 1597–1608 and 2094–2096. The finalizer at lines 2221–2238 sees a finished wrapper. The child is absent from the active and lingering registries. [concurrency.py](../../backend/app/services/concurrency.py) lines 167–190 therefore allow the exclusive lock. No deletion was attempted.

**Closure check.** Repeat both event orderings. Until the child exits, require a tracked owner, both leases, rejection of the exclusive lock and no disposal of resources it can still use. After exit verify one release per lease and no surviving tasks.

### 2. B1 — Cancelling preflight can leave a vector read outside shutdown tracking

**Evidence.** For both `run_agent()` and `prepare_stream()` I used the real `CodeRetriever.validate_repository_for_rag()` with a ready repository double and a synchronous `count_vectors()` held on a thread event. I cancelled the request after the thread entered the count. The slot, reader and tracked task counts went from `(1, 1, 1)` to `(0, 0, 0)`. An exclusive lock succeeded before the count returned. Lifespan shutdown called the cached store double's `close()` while its count was blocked. I then released and joined the read. No real collection or database was involved.

**Cause.** [retriever.py](../../backend/app/rag/retriever.py) line 335 uses `asyncio.to_thread`. Cancelling the await does not stop a running thread. The service unregisters and releases in [agent_service.py](../../backend/app/services/agent_service.py) lines 931–951, 1390–1446 and 1541–1548. [main.py](../../backend/app/main.py) lines 129–156 then sees an empty drain. [chroma_store.py](../../backend/app/vector_store/chroma_store.py) lines 133–144, 220–224 and 450–456 show the count and cache-close boundaries. The lock is also used by [repository_service.py](../../backend/app/services/repository_service.py) lines 707–740, which checks persisted runs separately. Neither preflight had inserted a run.

**Closure check.** Hold the count across cancellation and shutdown. Keep the read protected and the cached store usable until the actual thread finishes. Confirm both agent entry points release ownership once afterward.

### 3. B1 — FastAPI dependency teardown can strand an unstarted stream

**Evidence.** I sent HTTPX ASGI requests through the real FastAPI route and `get_db` with a session double. In one case `session.close()` raised after preparation. In another I cancelled the request while close was blocked. Neither started a run. Both left one reserved slot, one reader and zero tracked agent tasks after four event-loop turns. Both blocked the exclusive lock. A second run used `raise_app_exceptions=False` and discarded the response. The failed close returned HTTP 500. Counts stayed at `(1, 1, 0)` until an explicit diagnostic garbage collection returned them to zero. After cancellation the same counts also fell to zero on collection. The normal HTTP 200 control completed and released both leases without collection.

**Cause.** [agents.py](../../backend/app/api/v1/endpoints/agents.py) lines 139–171 protect response construction and lines 111–127 protect response invocation. Between those points FastAPI 0.115.5 exits the dependency stack (`fastapi/routing.py` lines 290–309 and 342–355). [session.py](../../backend/app/database/session.py) lines 77–84 await session close. Failure there prevents Starlette from calling the response (`starlette/routing.py` lines 73–74). The only remaining release mechanism is the pair of fallback finalizers at [agent_service.py](../../backend/app/services/agent_service.py) lines 490–494. This is a nondeterministic release delay. The probe did not establish a permanent leak.

**Closure check.** Fail and cancel dependency teardown through the full route. Require immediate release of each unused lease exactly once, with zero runs and no forced collection.

### 4. A4 — A second redirect can falsely verify a claim about a fixed destination

**Evidence.** I evaluated the following synthetic prompt chunk as `app/go.py:1-5` with `evaluate_specialist_finding()` and then `aggregate_specialist_findings_detailed()`.

```python
def go(url, use_local):
    local_target = "/home"
    if use_local:
        return RedirectResponse(local_target)
    return RedirectResponse(url)
```

I tested the following claim and a shorter variant naming the same variable without backticks.

~~~text
- [confirmed_defect] go allows open redirect via `local_target` on line 4 in [app/go.py:1-5].
~~~
The destination on line 4 was always `"/home"`.

| Only change to the chunk | Specialist result for line 4 | Aggregated result for line 4 |
| --- | --- | --- |
| Line 5 uses `"/other"` | `potential_issue`, false | `potential_issue`, false |
| Line 5 uses `url` | `confirmed_defect`, true | `confirmed_defect`, true |

With separate line 4 and line 5 claims sharing the citation, both became verified and the aggregate was `grounded`. The fixed branch gained verification from a different operation.

**Cause.** [specialists.py](../../backend/app/agents/specialists.py) lines 1556–1589 narrow to a function. Lines 999–1009 collect every redirect destination in it. Lines 917–933 confirm on the first qualifying operand without binding that operand to the operation identified by the claim. Lines 2092–2115 promote the result. [aggregator.py](../../backend/app/agents/aggregator.py) lines 88–99 and 212–230 repeat that evaluation. [graph.py](../../backend/app/agents/graph.py) lines 541–575 forward the structured findings. [agent_service.py](../../backend/app/services/agent_service.py) lines 855, 1290–1333, 1931–1968 and 2346 store and return them. The classification and aggregation were observed directly. The database path was inspected only.

**Closure check.** With both calls present, require the fixed claim to remain unverified and the supported dynamic claim to retain its own result. Ambiguity should preserve uncertainty. Repeat through persistence and run detail when an isolated PostgreSQL target is available.

## Startup and recovery verification

[main.py](../../backend/app/main.py) lines 55–60 check for surviving owners before synchronously closing admission. The first database wait is line 82. [session.py](../../backend/app/database/session.py) lines 88–106 turn connection errors into a disconnected result, which now aborts startup. The ingestion and deletion handlers are still best effort. The separate agent recovery handler logs `agent_run_recovery_check_failed` with the exception type and re-raises at lines 98–104. Only after session exit do lines 112–114 reset admission, log `repomind_ready` and yield. The `finally` invokes shutdown on a failed startup too.

[agent_service.py](../../backend/app/services/agent_service.py) lines 2378–2401 update only `running` rows, return their IDs and commit when rows match. Both execution paths reserve synchronously before repository preflight at lines 684–685, 923 and 1474. First stream iteration checks again at line 587. [concurrency.py](../../backend/app/services/concurrency.py) lines 372–435 implement the loop-local gate. [agents.py](../../backend/app/api/v1/endpoints/agents.py) lines 52–59 map a closed gate to HTTP 503 before handling capacity errors.

**Independent ASGI probe.** I drove the registered `main.app` lifespan with ASGI messages, paused the connection check, update, commit and session exit where applicable, and dispatched both agent routes at each pause. The real connection check and recovery method used in-memory session doubles. Both routes returned 503 at every pause, after failed startup and after shutdown. No preflight ran while closed.

| Sequence on the same event loop | Observed server signal and admission |
| --- | --- |
| Commit failure, then successful retry with a matched row | `lifespan.startup.failed`, then `lifespan.startup.complete` on retry. Both routes reached the injected repository lookup, which deliberately returned a 404 sentinel. |
| Database offline, update failure, session-exit failure, cancellation during commit | Each emitted only `lifespan.startup.failed`. No ready log or admission. |
| Successful retry with zero rows | Startup completed without a commit. Both routes reached the sentinel. Both successful lifespans emitted `lifespan.shutdown.complete`. |

The update and commit errors propagated by identity and were logged. A separate double-failure probe made update and engine disposal fail together. The disposal exception became the outer error, the recovery error remained logged and chained, and startup still failed closed. Starlette's installed `routing.py` lines 684–709 and Uvicorn's `lifespan/on.py` lines 54–62, 115–121 and `server.py` lines 94–98 confirm that the failure signal stops the worker before it starts serving. No admission race was observed within the supported single-worker lifespan. This gate is local to its event loop and relies on lifespan being enabled.

## Existing protections and limits

- The focused A4 cases still downgrade fixed redirects and commands, distinguish earlier matching guards from unrelated or late checks, and keep the SQL claim separate from a fixed redirect. These checks cover bounded local AST forms.
- Normal and fallback terminal writes refresh locked rows and guard against overwriting terminal results (`agent_service.py` lines 131–176 and 808–822). Initial commits precede inference at lines 1013–1019 and 2084–2089. Lines 196–324, 368–377 and 703–775 track initial writes and bounded retries. The shared ten-second application drain resamples tasks and writes (`concurrency.py` lines 535–562). It retains resources for known survivors. Its deadline does not bound the server's earlier request drain or force Python work to stop.
- In-memory retries and intended outcomes can be lost at process exit. Only committed markers can be reconciled at a later successful startup. This does not replay work. [Deployment](../DEPLOYMENT.md) and the [entrypoint](../../backend/docker-entrypoint.sh) assume a single worker.
- The original header and body send failures, blocked-send disconnect, repeated close and cancellation cases passed. The response closes the managed iterator on both success and exceptional exit. The direct endpoint fixture in `test_phase6_sse_response.py` lines 109–125 bypasses dependency teardown. Its resistant-child test disconnects first. The integration race at `test_phase6_audit_remediation_integration.py` lines 584–614 schedules disconnect before the deadline. The resistant case at lines 1965–2009 exercises a separate ordering.

## Independent execution record

From `backend/` with Python 3.11.0, FastAPI 0.115.5, Starlette 0.41.3, Uvicorn 0.32.1 and pytest 8.3.4, I ran the following commands.

```powershell
.\venv\Scripts\python.exe -B -c "import os,sys; from dotenv import dotenv_values; from importlib.metadata import version; print(sys.version.split()[0], *(p+'='+version(p) for p in ('fastapi','starlette','uvicorn','pytest'))); print('TEST_DATABASE_URL configured' if os.environ.get('TEST_DATABASE_URL',dotenv_values('.env').get('TEST_DATABASE_URL')) else 'TEST_DATABASE_URL unset')"
.\venv\Scripts\python.exe -B -m pytest -v -p no:cacheprovider --tb=short tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_agents.py
```

| Unit file under `backend/tests/unit/` | Independently passed |
| --- | ---: |
| [test_phase6_shutdown.py](../../backend/tests/unit/test_phase6_shutdown.py) | 9 |
| [test_phase6_sse_response.py](../../backend/tests/unit/test_phase6_sse_response.py) | 8 |
| [test_phase6_audit_remediation_unit.py](../../backend/tests/unit/test_phase6_audit_remediation_unit.py) | 51 |
| [test_phase6_agents.py](../../backend/tests/unit/test_phase6_agents.py) | 9 |
| **Total** | **77 in 11.00 s, exit 0** |

The additional probes ran separately as PowerShell here-strings piped to `.\venv\Scripts\python.exe -B -`. They used `tests.conftest` for isolated settings and in-process doubles. The first response-level harness stopped on the control child's expected `CancelledError` during teardown. I reran it with `asyncio.gather(..., return_exceptions=True)` for that final join. The observations above come from completed runs. No application or test source was edited.

**Unexecuted checks.** The target check returned `TEST_DATABASE_URL unset`. [Root fixtures](../../backend/tests/conftest.py) and [integration fixtures](../../backend/tests/integration/conftest.py) require an explicit test target before migrations. I inspected [restart and row-lock coverage](../../backend/tests/integration/test_phase6_shutdown.py), [recovery and API cases](../../backend/tests/integration/test_agents_integration.py) and [remediation integration cases](../../backend/tests/integration/test_phase6_audit_remediation_integration.py). No database was contacted or migrated. PostgreSQL durability, concurrent terminal winners, stored classifications and API round trips remain unverified here. I did not run a live Ollama benchmark, frontend, migration or full backend suite.

**Historical evidence only.** [Remediation 5](PHASE6_FINAL_REMEDIATION_5.md) reported 77 unit passes in 27.76 s. The [previous independent audit](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_4.md) reported 64 unit passes. [Remediation 4](PHASE6_FINAL_REMEDIATION_4.md) reported 92 focused passes including PostgreSQL and 192 full backend passes on a temporary target. None of these counts were added to this audit's total.

<details>
<summary>Exact full-route reproduction for finding 1</summary>

Run from `backend/` with the same test environment. This invokes FastAPI in process and uses the existing test doubles.

```powershell
@'
import tests.conftest
import asyncio,logging,json,pytest
from unittest.mock import AsyncMock
from tests.unit.test_phase6_sse_response import _Exchange,SCOPE
from tests.unit.test_phase6_shutdown import _mock_startup
from app import main
from app.database import session as database
from app.api.v1.endpoints import agents
from app.services import concurrency as c, agent_service as svc
logging.disable(logging.CRITICAL)
async def probe():
    with pytest.MonkeyPatch.context() as mp:
        _mock_startup(mp)
        async with main.lifespan(main.app):
            ex=_Exchange()
            ex.resist_cancel=True
            ex.db.close=AsyncMock()
            mp.setattr(database,'AsyncSessionLocal',lambda:ex.db)
            mp.setattr(svc.settings,'agent_timeout_seconds',1)
            mp.setitem(main.app.dependency_overrides,agents.get_agent_service,lambda:ex.service)
            first=True
            async def receive():
                nonlocal first
                if first:
                    first=False
                    payload={'repository_id':str(ex.db.repo.id),'query':'Explain the project','requested_agent':'general_rag'}
                    return {'type':'http.request','body':json.dumps(payload).encode(),'more_body':False}
                return await ex.receive()
            scope=dict(SCOPE,asgi={'version':'3.0','spec_version':'2.3'},http_version='1.1',scheme='http',query_string=b'',headers=[(b'content-type',b'application/json')])
            t=asyncio.create_task(main.app(scope,receive,ex.blocked_send))
            try:
                await ex.sending.wait()
                child,=[a for a in asyncio.all_tasks() if a.get_coro().__qualname__=='_Exchange.ask_question']
                def counts(): return c.get_reserved_agent_run_count(), c.get_active_repository_readers(ex.db.repo.id),c.get_tracked_agent_task_count()
                await ex.cancelled.wait()
                print('deadline fired',counts(),'child live',not child.done(),'SSE drain seconds',svc.SSE_TASK_DRAIN_TIMEOUT)
                assert counts()==(1,1,1)
                ex.disconnect.set()
                await asyncio.wait_for(t,7)
                print('response returned',counts(),'child live',not child.done(),'commits',ex.db.commits)
                async with c.acquire_repository_lock(ex.db.repo.id):
                    print('exclusive repository lock acquired with live child',not child.done())
            finally:
                ex.finish.set()
                await asyncio.gather(child,t,return_exceptions=True)
for i in range(2):
    asyncio.run(asyncio.wait_for(probe(),10))
'@ | .\venv\Scripts\python.exe -B -
```

</details>

## Workspace integrity

Audited the existing working tree on `main` at `35f563157c3d7318d80726f13e9e1976ac20864e`, including the uncommitted remediation code and untracked tests. I used `Get-Location`, `git rev-parse HEAD`, `git status --short --branch --untracked-files=all`, `git diff --name-status`, `git diff --cached --name-status` and `git diff --check`. The index was empty. The whitespace check exited 0 with line-ending warnings. SHA-256 checks of the six primary application modules and seven Phase 6 test files matched before and after the audit.

The only file added or changed by this audit is `docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_5.md`. No staging, baseline change, commit, push, reset or revert occurred.
