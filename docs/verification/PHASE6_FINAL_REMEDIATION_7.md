# RepoMind Phase 6 remediation 7

**PHASE 6 REMEDIATION 7 COMPLETE – PENDING FINAL INDEPENDENT AUDIT**

15 December 2026 · Phase 6 remains open. Phase 7 remains unstarted.

Eight new regression cases passed. The final selection passed **142 tests in 17.27 seconds**, covering the Phase 6 suites and existing RAG engine tests for the shared model client.

## B1 — Ownership of inference and session cleanup

Before editing, I ran both reproduction scripts from the [independent audit](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_6.md). The model deadline cancelled an inner `asyncio.wait_for` task. Disconnect then interrupted its waiter while the inner task still held the inference permit. In the other reproduction, SQLAlchemy's session exit started a shielded close task. Disconnect interrupted the execution pipeline's wait for session exit. In both cases the response returned with zero admission slots, repository readers and tracked tasks, the exclusive lock succeeded, and the mock engine was disposed while the child was alive.

- **Inference.** The model timeout now applies to the task that acquires the permit and awaits the invocation. The per-chunk timeout likewise applies directly to the task advancing the stream. This removes the extra task created by each model-client timeout. The service still joins its immediate deadline child through repeated cancellation.
- **Sessions.** The service now runs the complete session exit protocol under a shielded join for initialization, pipeline execution and terminal writes. A second cancellation cannot interrupt the join and leave SQLAlchemy's close task behind. The context receives the original exception information and retains its exit semantics.
- **Response and drain.** The response owns the managed iterator. First iteration transfers the prepared leases to execution. The active registry tracks initialization and then the background pipeline. Disconnect requests cancellation and waits within the SSE drain budget. A surviving pipeline enters the lingering registry and retains the leases. Vector reads retain their existing deferred-release mechanism. Terminal writes and retries have their own tracking for the application drain. The pipeline's existing completion path can release its leases once its execution work and session exit finish.

In the full-route replay after correction, both failure orderings retained **one slot, one reader and one tracked task** after disconnect and after shutdown. Release counts were zero, the exclusive lock was rejected and the engine remained available. The model case also retained the sole inference permit. The audit script's last snapshot immediately after joining the child could still see the pipeline finishing. The regression explicitly joins that owner and checks zero survivors, an available lock and one release per lease, including after repeated close.

## A4 — Redirect operation and operand provenance

The evaluator previously discarded a backticked `redirect` callee in phrases such as “in `redirect` via `url`”. A different call could match the remaining operand. It also recorded a tuple assignment as one target string, so lookup of a reassigned parameter could incorrectly fall back to the original input.

Redirect matching now retains explicit callee references, including qualified names, alongside operand and line constraints. A quoted destination after “to” also constrains the match. Conflicting references and unsupported explicit calls fail verification. Local assignment lookup follows simple positional tuple/list unpacking at the read site. Uncertain unpacking shadows the parameter and yields insufficient evidence.

The original shared-citation fixture retained its fixed/dynamic classifications. The replay of the conflicting callee returned `potential_issue` with `evidence_verified=false`. After `url, status = "/home", 302`, the fixed line was unverified and the other line using the original input was verified. Both specialist and aggregator returned `partially_grounded` for the pair. The new tests also cover a dynamic unpacked value and an unknown right-hand side. Existing SQL, shell and SSRF regressions ran in the same selection.

## Exact files changed in this round

| File | Change |
| --- | --- |
| `backend/app/rag/llm_client.py` | Apply invocation and chunk deadlines in the caller task. |
| `backend/app/services/agent_service.py` | Own session exit through repeated cancellation. |
| `backend/app/agents/specialists.py` | Retain redirect operation constraints and resolve destructuring writes. |
| `backend/tests/unit/test_phase6_sse_response.py` | Two timeout/disconnect regressions using a resistant model and the installed SQLAlchemy exit protocol. Both exercise repeated owner cancellation and bounded shutdown. |
| `backend/tests/unit/test_phase6_audit_remediation_unit.py` | Six parameterized cases covering conflicting hints, reassignment, genuine input and unsupported unpacking. |
| `docs/verification/PHASE6_FINAL_REMEDIATION_7.md` | This report. |

## Verification performed

From `backend/` using Python 3.11.0, FastAPI 0.115.5, Starlette 0.41.3 and pytest 8.3.4:

~~~powershell
.\venv\Scripts\python.exe -B -c "import os,sys; from dotenv import dotenv_values; from importlib.metadata import version; print(sys.version.split()[0], *(p+'='+version(p) for p in ('fastapi','starlette','uvicorn','pytest'))); print('TEST_DATABASE_URL configured' if os.environ.get('TEST_DATABASE_URL',dotenv_values('.env').get('TEST_DATABASE_URL')) else 'TEST_DATABASE_URL unset')"
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_audit_remediation_unit.py -k "disconnect_owns_nested_work or redirect_claim_checks_callee or redirect_conflicting_hints"
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/unit/test_phase6_agents.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_stream_teardown.py tests/unit/test_phase6_vector_ownership.py tests/unit/test_rag_engine.py
~~~

- Target check returned `TEST_DATABASE_URL unset`. PostgreSQL integration tests were skipped. Database durability and row-lock behavior remain unverified in this round.
- New regression selection passed **8 tests, 87 deselected, in 4.18 seconds**. Final combined selection passed **142 in 17.27 seconds**. Both exited 0. Earlier combined runs during development passed 139 in 17.44 seconds and 139 in 18.14 seconds. Counts overlap.
- Both audit appendix scripts ran before and after the initial corrections via PowerShell here-strings piped to `.\venv\Scripts\python.exe -B -`. The eight regression cases above ran against the final implementation.
- At repository root, `git diff --check` exited 0 with line-ending warnings. `git status --short --branch`, `git diff --cached --name-status` and `git rev-parse HEAD` showed the pre-existing working tree on `main`, an empty index and baseline `35f563157c3d7318d80726f13e9e1976ac20864e`. All changes are local and uncommitted.

## Remaining limits

The ownership probes used in-process ASGI, model and session doubles, and the installed session exit protocol. Live Ollama benchmarks were excluded. A resistant owner can retain capacity beyond a bounded drain. Final event-loop teardown can cancel a vector wrapper before its blocking thread exits. Restart reconciliation covers committed running markers and cannot replay lost results. Redirect verification remains bounded to recognized local AST forms and claim wording. Independent audit is still required for Phase 6 closure.
