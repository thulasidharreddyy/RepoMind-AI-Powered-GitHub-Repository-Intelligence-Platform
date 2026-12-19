# RepoMind Phase 6 final remediation 4

**PHASE 6 REMEDIATION 4 COMPLETE – PENDING INDEPENDENT RE-AUDIT**

Phase 6 remains open. The starting point was a clean `main` at `35f563157c3d7318d80726f13e9e1976ac20864e`. The [post-remediation 3 audit](PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_3.md) remains the latest independent verdict. This report records implementation and developer verification.

## A4 — Verify the value used by each operation

**Root cause.** The validator took a redirect argument or a shell flag as proof of an unsafe input. It recorded guard words from entire statements and calls without tying them to a destination. Even a check after an outbound request could suppress the claim. The validated finding then flowed through aggregation, storage and the API.

**Implementation.** In [specialists.py](../../backend/app/agents/specialists.py), `_record_expr_tokens()` no longer records network or redirect guards from text. Tree-sitter scope facts retain declared parameters. `_bound_value()` resolves local aliases using the assignments visible at the time of each read. Ambiguous branch writes and overly deep chains provide no proof. `_scope_has_open_redirect()`, `_scope_has_shell_or_code_exec()` and `_scope_has_ssrf()` select the actual location, command or outbound destination, including supported keyword arguments and Location header assignments. They consider each operation independently.

`_check_sink_inputs()` uses `_has_input()` to distinguish input from constants and unrelated arguments. `_guarded()` and `_checks_value()` inspect enclosing branches and preceding conditions that reject execution. They check branch polarity, the identity of the value at both reads, supported URL-to-host/IP derivations and the order of the operation. A conditional that merely logs a result, a guard on another input or one after the use gives no protection.

A caller-controlled command or redirect destination can support the corresponding claim. For outbound calls, the validator distinguishes an unchecked caller-supplied fetch from the stronger claim that a request controls the destination. The original `ip_str`/`ip_s` and `url` fixtures remain unverified because the source of the URL is unproven. Their IP checks receive no credit. With an explicit request source, an unrelated or late check leaves the SSRF finding confirmed. This preserves the existing assertions and makes the uncertainty reason testable.

**Boundary check.** `_extract_structured_findings()` already calls the evidence evaluator for each risk claim. `aggregate_specialist_findings_detailed()` repeats the evaluation against the specialist's own chunks. These paths, `_persist_completed_run()`'s findings serialization and `get_run_detail()`'s response mapping need no classification changes. The shared-citation regression observes a verified SQL finding and two unverified `potential_issue` findings for a fixed redirect and command, both in PostgreSQL and through the run-detail API.

## B1 — Shutdown and restart ownership

**Root cause.** A deferred pool disposal cannot keep a task, its retry or its desired terminal outcome alive after process exit. Preflight and first terminal writes could be missed by shutdown. Separate drain snapshots missed late handoffs. Reading running rows and subsequently updating those objects also allowed a concurrent terminal transition to win between the read and the recovery write.

**Implementation.**

- [main.py](../../backend/app/main.py) runs `_shutdown()` in the lifespan's `finally`. A per-lifespan lock serializes shutdown and prevents duplicate disposal. It gates admission, wakes pending retries and drains against one 10-second application deadline. It avoids disposing the engine and ML caches on an incomplete or failed drain. A new lifespan on the same loop refuses to race unresolved owners. Successful drain seals terminal writes before disposal.
- [concurrency.py](../../backend/app/services/concurrency.py) checks admission again on first stream use. `drain_all_agent_tasks()` cancels active and lingering execution tasks, then resamples those tasks and terminal owners as cancellation unwinds. It gives writes time to flush within the same budget. An expired deadline returns the remaining count.
- [agent_service.py](../../backend/app/services/agent_service.py) registers ordinary run and SSE preflight work before its first database wait. `pending_terminal_tasks()` includes first writes and retry workers. A retry registered during shutdown wakes immediately. Late fallback calls after the write gate closes leave reconciliation to startup. Terminal writes and completion refresh the row under `FOR UPDATE` before deciding whether it is still running.
- Both execution paths already commit an `AgentRun` with status `running` before inference. This PostgreSQL row is the durable interruption record. On the next successful startup, `recover_interrupted_runs()` executes a conditional update of only still-running rows, records a restart error and completion time, and marks them failed and ungrounded. PostgreSQL rechecks the status after row-lock waits. Repeated recovery leaves terminal rows intact. No new migration or queue is needed.

## B1 — Close the SSE iterator at the ASGI boundary

**Root cause.** In the installed Starlette 0.41.3, response headers are sent before iteration. A send exception can bypass the background callback. A disconnect can cancel a body send while the generator is suspended at a yield and allow the response to return normally. After transfer the prepared object has no leases to release.

**Implementation.** [agents.py](../../backend/app/api/v1/endpoints/agents.py) uses a small `_AgentStreamingResponse` subclass around Starlette's existing sender and disconnect listener. It awaits closure of the managed iterator on both successful and exceptional exits, retaining the original transport error. Construction failure closes the prepared object. The endpoint no longer relies on a background callback or garbage collection.

In [agent_service.py](../../backend/app/services/agent_service.py), `PreparedAgentStream.consume_leases()` rejects a second transfer. Before iteration, closing releases the prepared reservation and repository reader directly. After transfer, `_ManagedSseStream.aclose()` shares one close task and shields cleanup against repeated cancellation. The generator shields disconnect cleanup from AnyIO cancellation while it drains and writes terminal state. The generator and pipeline completion callback share an idempotent release path. Work that resists the five-second SSE drain retains its leases while running and releases them when it actually stops.

## Regression coverage

| Test file | Coverage added |
| --- | --- |
| [test_phase6_audit_remediation_unit.py](../../backend/tests/unit/test_phase6_audit_remediation_unit.py) | 40 new cases covering fixed and dynamic values, keyword and header operands, reassignment, aliases, formatting, guard identity, branch order, multiple fetches and per-claim aggregation. |
| [test_phase6_audit_remediation_integration.py](../../backend/tests/integration/test_phase6_audit_remediation_integration.py) | Extends the existing indexed-repository test with three claims sharing a citation. Checks both the stored flags and run-detail response with uncertainty notes. |
| [test_phase6_shutdown.py, unit](../../backend/tests/unit/test_phase6_shutdown.py) | Five cases covering both preflight paths, initial writes and retries, failed drains, idempotence, a late write attempt and a subprocess with resistant work during actual loop teardown. |
| [test_phase6_shutdown.py, integration](../../backend/tests/integration/test_phase6_shutdown.py) | A child runs the service with a real PostgreSQL initial commit. Simulated terminal write failure leaves a pending retry at the lifespan deadline. After process exit, the parent checks the durable marker, starts the application with a concurrent terminal transaction and verifies repeat recovery. |
| [test_phase6_sse_response.py](../../backend/tests/unit/test_phase6_sse_response.py) | Eight cases against the installed ASGI response with in-memory session doubles. Covers failed headers, failed body send, cooperative and resistant disconnects, repeated cancellation, waiting for another event, normal completion, repeated close, duplicate consumption and shutdown before iteration. Checks both real lease counters and release call counts. |

The five implementation files linked above, these five test files and this report are the entire change set.

## Commands and results

Commands ran in `backend` with the project Python 3.11 virtual environment. The integration target was a new loopback-only PostgreSQL 16 Alpine container with a temporary data directory in memory, a dedicated test role, a random temporary credential and the existing initialization SQL mounted read-only. Before each database run, the port and a read-only identity query verified the dedicated `repomind_test` database, role and extensions. Integration and migration tests ran sequentially against that disposable target. Offline model flags used the existing local caches. No development database, persistent volume, real environment file or migration source was changed.

The following table lists arguments appended to `.\venv\Scripts\python.exe -B -m pytest -q --disable-warnings -p no:cacheprovider --tb=short`. The two rows marked `--tb=no` used that option in place of `--tb=short`. Timings are pytest's own. Focused selections overlap the suite totals.

| Selection and exact arguments | Observed result | Exit |
| --- | --- | --- |
| Initial A4 reproduction · `tests/unit/test_phase6_audit_remediation_unit.py -k "a4_sink_inputs or a4_ssrf_guard or a4_shared_citation" --tb=no` | 26 failed, 7 passed, 11 deselected | 1 |
| First A4 change · `tests/unit/test_phase6_audit_remediation_unit.py -k "a4"` | 1 failed, 35 passed, 8 deselected. The existing plain HTTP and unvalidated fetch assertion exposed the distinction between a fetch and SSRF. | 1 |
| A4 including persistence · `tests/unit/test_phase6_audit_remediation_unit.py tests/integration/test_phase6_audit_remediation_integration.py -k a4` | 39 passed, 20 deselected in 32.89 s | 0 |
| First restart race · `tests/integration/test_phase6_shutdown.py` | 1 passed in 1.75 s | 0 |
| Focused B1 · `tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_audit_remediation_unit.py tests/integration/test_phase6_shutdown.py tests/integration/test_phase6_audit_remediation_integration.py -k "shutdown or startup or sse_response or b1"` | 23 passed, 50 deselected in 22.17 s | 0 |
| Initial Phase 6 regression run, same seven paths as below | 85 passed in 53.78 s | 0 |
| Additional A4 edge cases · `tests/unit/test_phase6_audit_remediation_unit.py -k a4_sink_inputs --tb=no` | 4 failed, 28 passed, 19 deselected. These exposed an else branch, paired path checks, escaped braces and a host check mistakenly credited to a command. | 1 |
| Final A4 unit selection · `tests/unit/test_phase6_audit_remediation_unit.py -k "a4"` | 43 passed, 8 deselected in 2.05 s | 0 |
| Strengthened restart race with an actual worker process · `tests/integration/test_phase6_shutdown.py` | 1 passed in 5.59 s | 0 |
| Final Phase 6 regression run · `tests/unit/test_phase6_agents.py tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py tests/integration/test_agents_integration.py tests/integration/test_phase6_audit_remediation_integration.py tests/integration/test_phase6_shutdown.py` | 92 passed in 56.58 s | 0 |
| Full backend suite, once · no additional arguments | **192 passed in 81.36 s** | **0** |

The focused unit checks below used `.\venv\Scripts\python.exe -m pytest -q` in `backend` and ran separately from the database suites.

| Arguments | Observed result | Exit |
| --- | --- | --- |
| `tests/unit/test_phase6_sse_response.py -k "send_exception or disconnect_during or normal_completion" --tb=short` before the fix | 5 failed, 2 deselected | 1 |
| `tests/unit/test_phase6_sse_response.py --tb=short` during development | 7 passed. Adding a disconnect while awaiting the next event exposed a cancellation interruption, with 1 failed and 7 passed on the next run. | 0, then 1 |
| `tests/unit/test_phase6_sse_response.py --tb=short` after shielding cleanup | 8 passed in 2.47 s | 0 |
| `tests/unit/test_phase6_sse_response.py tests/unit/test_phase6_audit_remediation_unit.py -k "sse_response or b1_unit" --tb=short` | 10 passed, 42 deselected in 2.66 s | 0 |
| `tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_audit_remediation_unit.py::test_b1_unit_terminal_write_recovery_backoff_retry_and_exhaustion tests/unit/test_phase6_audit_remediation_unit.py::test_b1_unit_atomic_admission_and_bounded_fallback_drain` | 5 passed in 7.16 s, then 7 passed in 6.88 s with preflight coverage | 0, 0 |

No existing test assertions were removed or relaxed. The installed Starlette source was inspected and its ASGI response was exercised. Frontend tests and the live Ollama benchmark were not run. No frontend, generation or benchmark code changed.

`git diff --check` returned 0 with Windows line-ending warnings only. `git status --short --branch` and `git rev-parse HEAD` confirmed the branch and unchanged baseline. The temporary PostgreSQL container stopped and was removed after testing. No changes were staged, committed or pushed.

## Limitations and re-audit

None of the three reported failures remained reproducible in the final regression runs. Independent verification is outstanding.

- Tree-sitter checks are bounded local evidence checks. They do not establish whole-program reachability, arbitrary helper semantics, every framework's input bindings or comprehensive URL safety. Unknown provenance is a reason for uncertainty. A recognized check only challenges an unvalidated-input claim.
- The application bounds its own drain. A permanently cancellation-resistant coroutine can still prevent the server's event-loop teardown from finishing. A supervisor may have to terminate the single worker after its grace period. No in-memory task survives that boundary. The subprocess checks exercise resistance through the lifespan deadline and subsequent loop teardown. They do not assert that Python can force a permanently resistant task to cooperate.
- Only committed state survives. A lost terminal write can leave `running` until the next successful startup recovery. The original intended result is not reconstructed and execution is never replayed. If PostgreSQL is unavailable at startup, reconciliation still requires a later successful startup. This design assumes the existing single-worker deployment. Independent workers sharing a database would require additional coordination.
- An uncooperative SSE pipeline deliberately holds both leases until it stops. Eager release while it is still working could allow concurrent repository deletion or admission beyond capacity.
- Independent re-audit should repeat the fixed and dynamic probes through aggregation and storage, challenge the source and guard relationships, interrupt a worker with a pending write, race startup against a terminal winner, and exercise send failure and disconnect with actual reservation and reader counts. Phase 6 closure requires that independent verdict. Phase 7 remains unstarted.
