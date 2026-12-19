# RepoMind Phase 6 final remediation 6

**PHASE 6 REMEDIATION 6 COMPLETE – PENDING FINAL INDEPENDENT AUDIT**

14 December 2026 · Phase 6 remains open. Phase 7 has not started.

All four cases in the [independent audit after Remediation 5](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_5.md) have targeted fixes and regression coverage. The final focused run passed **117 tests in 12.51 seconds**. PostgreSQL integration verification remains outstanding.

## Root causes, corrections and observations

### A. B1 — Cancellation during an SSE deadline

A second cancellation could interrupt Python 3.11 `asyncio.wait_for` while it waited for a resistant child to stop. The tracked pipeline then exited, closed its session and released both leases even though the child was still using its resources.

`_await_with_deadline()` now owns an explicit child and waits for it with a deadline. On timeout or cancellation it requests cancellation and shields the join through further cancellations. The registered pipeline keeps its session, admission slot and repository reader until the child exits. Response and application drains retain their existing time limits. If the pipeline survives, the existing lingering-task registry continues to own it.

The deadline-first and shutdown-first tests held the child open across disconnect and repeated pipeline cancellation. An exclusive repository lock was rejected while it ran. Each lease was released once after exit. In the full FastAPI replay with a one-second deadline and the normal five-second SSE drain, the response returned with one slot, one reader and one tracked task. The session double recorded `running` then `cancelled`. After child exit all three counts were zero and the exclusive lock succeeded.

### B. B1 — Vector reads that outlive a request

Cancelling the coroutine awaiting `asyncio.to_thread` did not stop a running worker. Preflight could unregister the agent and free both leases while `count_vectors()` was still running. Query embedding and similarity search have the same boundary.

An agent-scoped `AgentVectorReads` owner follows calls through preflight, RAG and tools. The protected operations are `count_vectors`, `aembed_query`, which offloads `embed_query`, and `query_similar`. Each runs in a shielded task. A cancelled wait hands ongoing work to the existing lingering-task registry. Shutdown waits for these tasks without cancelling their completion signals. A surviving read keeps the original admission and read leases. The final worker releases deferred leases in its `finally` before the drain can observe completion. Calls outside an agent scope still await the original operation directly.

Both `run_agent()` and `prepare_stream()` rejected an exclusive lock after request cancellation while the read remained active. With the normal ten-second application drain, a short read finished before cache closure. A read held past the deadline retained its slot, reader and tracked owner, with the engine and store still available. After release, the counts returned to zero, the lock succeeded and a subsequent shutdown completed disposal. The regression suite also covers cancellation during embedding, ordinary similarity search and streamed similarity search.

### C. B1 — Failure between preparation and response invocation

FastAPI 0.115.5 tears down the database dependency after the endpoint returns and before Starlette calls the response. If teardown failed there, the response never got to close its unused stream.

A stream-only dependency enters before `get_db` and unwinds last. It registers synchronous, idempotent prepared-stream cleanup on an exit stack. Successful dependency teardown disarms that callback and leaves ownership with the response. Construction errors retain their direct close path. Teardown errors and cancellation release both unused leases without waiting for garbage collection.

Full-route tests kept strong references to the prepared stream. Close exceptions, a returned HTTP 500, an overridden dependency failure, cancellation during close and response construction failure each left no run, slot, reader or tracked task. The lock was immediately available. The HTTP 200 control streamed to completion. Repeated close kept each lease's release count at one.

### D. A4 — Redirect evidence must identify one operation

The evaluator collected all destinations in a function and accepted the first one with a supported input path. A dynamic redirect could therefore verify a claim naming a different fixed destination.

Redirect evaluation now intersects the cited scope, explicit operation, operand and source-line hints before checking input flow and guards. It accounts for chunk offsets, multiline calls and Location header assignments. Missing, conflicting or ambiguous matches stay unverified. Generic prose about an arbitrary URL cannot identify a variable solely by spelling. The SQL, shell and SSRF checks retain their own behavior.

With both claims citing `app/go.py:1-5` from the audit, the fixed `local_target` remained `potential_issue` with `evidence_verified=false`. The separate dynamic `url` claim remained `confirmed_defect` with `evidence_verified=true`. The specialist and aggregator both returned `partially_grounded` for the pair.

## Exact files changed in this round

| File | Change |
| --- | --- |
| [backend/app/services/agent_service.py](../../backend/app/services/agent_service.py) | Own deadline children through cancellation and couple lease release to vector completion. |
| [backend/app/services/concurrency.py](../../backend/app/services/concurrency.py) | Track vector work by agent and retain surviving reads in the bounded drain. |
| [backend/app/rag/retriever.py](../../backend/app/rag/retriever.py) | Protect the three vector read operations inside agent scopes. |
| [backend/app/api/v1/endpoints/agents.py](../../backend/app/api/v1/endpoints/agents.py) | Guard the prepared stream through dependency teardown. |
| [backend/app/agents/specialists.py](../../backend/app/agents/specialists.py) | Match a redirect claim to a unique AST operation and destination. |
| [backend/tests/unit/test_phase6_sse_response.py](../../backend/tests/unit/test_phase6_sse_response.py) | Add two resistant-child cancellation orderings. |
| [backend/tests/unit/test_phase6_vector_ownership.py](../../backend/tests/unit/test_phase6_vector_ownership.py) | Add six cases for threaded reads and shutdown. |
| [backend/tests/unit/test_phase6_stream_teardown.py](../../backend/tests/unit/test_phase6_stream_teardown.py) | Add six full-route handoff cases. |
| [backend/tests/unit/test_phase6_audit_remediation_unit.py](../../backend/tests/unit/test_phase6_audit_remediation_unit.py) | Add 26 redirect association cases. |
| [docs/verification/PHASE6_FINAL_REMEDIATION_6.md](PHASE6_FINAL_REMEDIATION_6.md) | Record this work and its verification. |

The existing working tree contained earlier remediation changes. SHA-256 comparisons against the prior audit confirmed that `backend/app/main.py` and `backend/tests/unit/test_phase6_shutdown.py` were unchanged. The Remediation 5 startup regressions ran in the final selection. No tests were removed or relaxed.

## Commands and results

Commands ran from `backend/` using Python 3.11.0, FastAPI 0.115.5, Starlette 0.41.3, Uvicorn 0.32.1 and pytest 8.3.4. The configuration check printed no connection details.

```powershell
.\venv\Scripts\python.exe -B -c "import os,sys; from dotenv import dotenv_values; from importlib.metadata import version; print(sys.version.split()[0], *(p+'='+version(p) for p in ('fastapi','starlette','uvicorn','pytest'))); print('TEST_DATABASE_URL configured' if os.environ.get('TEST_DATABASE_URL',dotenv_values('.env').get('TEST_DATABASE_URL')) else 'TEST_DATABASE_URL unset')"
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/unit/test_phase6_agents.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_stream_teardown.py tests/unit/test_phase6_vector_ownership.py
```

The configuration check returned `TEST_DATABASE_URL unset`. The six-file selection above passed 117 tests in 12.42 s, then **117 in 12.51 s** after tightening the final vector release ordering. Both exited 0. The total includes 40 additional cases across the four areas.

For the narrower runs below, the exact prefix was `.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short`. Each selection overlaps the final total. Runs with failures exited 1 and passing runs exited 0.

| Arguments | Results observed during development |
| --- | --- |
| `tests/unit/test_phase6_sse_response.py::test_disconnect_during_resistant_child_cancellation` | Before correction, both cases failed in 4.55 s with zero slots while the child remained live. |
| `tests/unit/test_phase6_sse_response.py` | 10 passed in 4.98 s. |
| `tests/unit/test_phase6_vector_ownership.py` | Before correction, all 5 initial cases failed in 3.67 s with no tracked owner. |
| `tests/unit/test_phase6_vector_ownership.py tests/unit/test_phase6_sse_response.py` | 15 passed in 5.50 s. The sixth vector case was added afterward. |
| `tests/unit/test_phase6_stream_teardown.py` | 3 failed and 2 passed in 3.98 s before correction. Then 5 passed in 3.13 s and 6 passed in 3.57 s after including the dependency override. |
| `tests/unit/test_phase6_stream_teardown.py tests/unit/test_phase6_sse_response.py` | 16 passed in 4.70 s. |
| `tests/unit/test_phase6_audit_remediation_unit.py -k a4` | Initial reproduction had 11 failures and 45 passes. As coverage grew the successive pass/fail counts were 56/0, 60/3, 63/0, 63/2, 64/1, 65/0 and 66/3. These exposed conflicting references, header matching, descriptive wording and multiple line hints. Final result was 69 passed, 8 deselected in 3.17 s. |

**Additional checks.** I piped in-memory Python probes to `.\venv\Scripts\python.exe -B -` using the audit fixtures and isolated test settings. The audit's full-route deadline reproduction was repeated with assertions for lock rejection before release and lock acquisition afterward. The session teardown and shared-citation probes were also replayed. A first vector diagnostic used the release event as a proxy for completion even when its timed wait expired. Checking actual completion instead exposed an intermittent `(1, 1, 0)` immediately after shutdown for slots, readers and tracked tasks. The deferred release callback could run after shutdown returned. Moving the release into the final worker corrected this ordering. All four final probes combining both entry points with short and over-budget reads passed.

At repository root, `git diff --check` exited 0 with line-ending warnings. `git status --short --branch --untracked-files=all`, `git diff --cached --name-status` and `git rev-parse HEAD` confirmed the existing work on `main`, an empty index and unchanged baseline `35f563157c3d7318d80726f13e9e1976ac20864e`. Nothing was staged, committed, pushed, reset or reverted.

## Limitations and remaining verification

- No database was contacted. PostgreSQL integration tests, persistent state and row-lock races were not rerun without a configured isolated target. The lifecycle probes used in-memory sessions, blocking worker doubles and a mock engine. No live Ollama benchmark, frontend or unrelated suite ran.
- The single-worker process tracks ownership while the loop is alive. A resistant child or blocking thread can outlive the bounded drain and keep capacity reserved. Forced exit loses in-memory work. Startup reconciliation still applies only to committed running rows and cannot replay the interrupted result.
- Redirect matching is limited to supported local AST forms and recognizable claim wording. Explicit line references in truncated snippets remain unverified. The dependency handoff was verified with the installed FastAPI and Starlette versions.
- A final independent audit is still required before Phase 6 closure. Phase 7 remains unstarted.
