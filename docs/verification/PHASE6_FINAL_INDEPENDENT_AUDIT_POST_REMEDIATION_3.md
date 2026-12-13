# Phase 6 — Independent Audit After Remediation 3

**Audit date:** 2026-12-13  
**Verdict:** **NOT READY – BLOCKERS REMAIN**

## Executive summary

Remediation 3 fixes the eight previously reproduced A4 cases covered by its new tests, adds useful bounded terminal-write recovery, and makes explicit closure of an unstarted prepared stream work. I independently ran the focused unit and PostgreSQL integration tests; all passed.

Three blockers remain. First, the AST evaluator still marks a fixed local redirect and a fixed `subprocess.run(..., shell=True)` command as confirmed, evidence-verified vulnerabilities. A shared citation can therefore confirm a supported SQL injection and an unsupported redirect claim together. These classifications pass through aggregation and persistence to the API and the frontend’s verified badge. Second, skipping `engine.dispose()` does not keep cancellation-resistant tasks safe after the FastAPI lifespan returns and the event loop/process shuts down. Third, Starlette does not reliably close `_ManagedSseStream` on response send failure or disconnect during a send; the attached background task only releases the prepared object, whose leases have already transferred to the stream.

Phase 6 remains open. No application source was changed during this audit; this report is the only file added.

## Files and evidence inspected

- Reports: `docs/verification/PHASE6_FINAL_REMEDIATION_3.md`, `docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_2.md`, and `docs/verification/VERIFICATION_SUMMARY.md`.
- A4: `backend/app/agents/specialists.py`, `backend/app/agents/aggregator.py`, `backend/app/agents/graph.py`, `backend/app/agents/tools.py`, `backend/app/services/agent_service.py`, API run-detail handling, and `frontend/src/components/AgentWorkflowPanel.tsx` with `frontend/src/components/AgentWorkflowPanel.test.tsx`.
- B1: `backend/app/services/agent_service.py`, `backend/app/services/concurrency.py`, `backend/app/main.py`, and `backend/app/api/v1/endpoints/agents.py`.
- Tests: `backend/tests/unit/test_phase6_audit_remediation_unit.py` and `backend/tests/integration/test_phase6_audit_remediation_integration.py`.
- Migration and saved evidence: migration `backend/alembic/versions/0009_phase6_final_remediation.py`; relevant verification logs 05, 06, 12, and 13.

The remediation report claims 11 focused unit tests, 4 focused PostgreSQL tests, 38 Phase 6 tests, and 135 backend tests passed. The verification directory has no new Remediation 3 execution logs: log 12 is timestamped 16:51 and records the earlier 32-test Phase 6 run; log 13 is timestamped 17:05 and records the earlier live benchmark. The Remediation 3 report is timestamped 22:34. I treated those logs as earlier evidence, not proof of the later run.

## A4 — Tree-sitter claim-to-evidence validation

### Results for the eight prior reproductions

The new unit test `test_a4_ast_all_eight_audit_probes_and_short_symbol_positive` covers the requested docstring, C-style comment, import-only redirect, import-only SSRF, parameterized SQL with unrelated interpolation, redacted value, guarded SSRF, and default `shell=False` cases. It also checks a genuine dynamic SQL finding, a genuine short-name `go` redirect, and function-scope isolation. I independently ran this test; it passed. The corresponding PostgreSQL/API integration test also passed in my focused run.

These results confirm the eight specific reproductions are now downgraded as intended. They do not establish that the evaluator only confirms genuinely vulnerable operations:

| Independent probe | Observed result | Assessment |
| --- | --- | --- |
| `def go(url): return RedirectResponse("/home")`, claimed as open redirect | `confirmed_defect`, `evidence_verified=true` | **False positive.** `_scope_has_open_redirect()` accepts a redirect call with any URL/location argument; it does not check whether that value is attacker-controlled or trace a local assignment. |
| `target = "/home"; return RedirectResponse(target)`, claimed as open redirect | `confirmed_defect`, `evidence_verified=true` | **False positive.** Assignment tracking is not applied to redirect destinations. |
| `subprocess.run("echo fixed", shell=True)`, claimed as command injection | `confirmed_defect`, `evidence_verified=true` | **False positive.** The shell evaluator treats `shell=True` as sufficient evidence without checking whether the command contains attacker-controlled input. |
| One cited function contains an interpolated SQL query plus `RedirectResponse("/home")`; separate claims cite the same span | Both the SQL injection and fixed-local-redirect claims become `confirmed_defect`, `evidence_verified=true` | **False positive / citation overreach.** Per-finding citation parsing works, but the shared cited scope proves only that a redirect call exists, not the claim that it is open. |
| `requests.get(url)` with a private-IP guard on an unrelated `ip` variable | Downgraded to `potential_issue` with a safeguard reason | **False negative.** The safeguard is not related to the fetched URL. |
| Fetch occurs before a private-IP guard in the same function | Downgraded to `potential_issue` with a safeguard reason | **False negative.** `_scope_has_ssrf()` treats any guard in the scope as protective, including a later guard. |

The direct probes called `evaluate_specialist_finding()` against the current code. The unsupported confirmed results have the exact production fields used downstream. `_extract_structured_findings()` sets `confirmed_defect` and `evidence_verified=true` when `_assess_claim_evidence_support()` returns true; `_scope_has_open_redirect()` and the shell evaluator let the probes through. Aggregation re-evaluates with this same validator. `_persist_completed_run()` writes the resulting finding dictionaries to `findings_json`, and `get_run_detail()` returns that JSON. The frontend renders `confirmed_defect` as the confirmed badge and `evidence_verified=true` as “Claim & Evidence Verified.” There is no later safeguard that repairs these false positives.

Risk-specialist footer-only citations are correctly excluded, and each finding is parsed separately. Rejected inline citations also force downgrade. The remaining issue is semantic: a valid citation to a chunk or function with a sink can still be reused to confirm a claim the sink does not support. `_CLAUSE_SPLIT_RE`, `_ASSERTION_PREDICATE_RE`, and `_UNVERIFIED_DEFECT_TERMS_RE` help split or fail closed on selected wording, but they do not supply input-to-sink dataflow. `_strip_code_comments()` is unused by this path; Tree-sitter traversal currently performs the comment/docstring/import exclusions. Scope narrowing prevents the tested sibling-function borrowing, but does not establish value relationships within the selected scope.

**A4 verdict: blocker remains.** Unsupported findings can still reach persistence as confirmed and verified.

## B1 — Terminal write recovery

`_execute_terminal_row_write()` opens a session from the factory for each attempt, locks the row with `SELECT ... FOR UPDATE`, and updates only a row still marked `running`. `_schedule_terminal_write_recovery()` deduplicates by run ID, applies a retry cap and exponential delays, and records/logs exhausted failures. `drain_terminal_recovery_tasks()` wakes and waits for tracked recovery workers. `_persist_completed_run()` uses the same row lock and rejects a row already terminal, so a completed row cannot be overwritten by a later cancellation retry.

The independently run unit recovery test passed. The PostgreSQL retry/non-overwrite test also passed. Its non-overwrite case first commits `completed`, then allows the delayed cancellation retry to run; it demonstrates the already-terminal row is preserved. The source enforces a single terminal winner, with whichever terminal transition obtains and commits the row lock first taking effect.

Limitations: exhausted recovery is process-local (the unresolved map is capped at 200 entries) plus logs; it is not a durable retry queue. Once the bounded retries expire, a row can remain `running` while the service stays up until an operator/manual retry or the next startup’s interrupted-run recovery. The retry deadline is also best-effort around shutdown wakeups: a minimum 250 ms write budget can allow one attempt just past the nominal deadline. These are bounded-outage limitations, not evidence that a committed terminal row is overwritten.

**Terminal recovery result:** the tested transient-retry and committed-terminal protections hold; durable recovery after retry exhaustion is not established.

## B1 — Application shutdown safety

`reserve_agent_run_slot()` synchronously checks the per-loop shutdown gate before reserving capacity. `drain_all_agent_tasks()` cancels tracked active and lingering tasks and performs a bounded wait; terminal recovery tasks are separately tracked and drained. The lifespan keeps the database engine undisposed when either drain reports remaining tasks. The focused shutdown integration test passed and verifies this branch while its test event loop remains alive.

That test does not establish safe behavior when the application is actually terminating. After skipping `engine.dispose()`, `lifespan()` still returns. There is no supervisor, durable task owner, or handoff that keeps the event loop alive; normal server shutdown then closes the loop and terminates the process. Cancellation-resistant tasks cannot safely continue using the engine after that point, and any in-memory recovery task/state disappears. `app.state.engine_disposed = False` is only a status flag; it does not extend process or loop lifetime. Startup reconciliation is a recovery path for persisted `running` rows after restart, not proof that the old work or its pending terminal write completed safely.

Repeated entry/exit of the lifespan and admission rejection are covered by the new test. It releases the simulated task before the second shutdown; it does not test a real server event-loop teardown with unresolved work. The current implementation therefore provides bounded best-effort draining and avoids premature engine disposal during the remaining live lifespan, but it cannot guarantee safe task/resource ownership at process termination.

**Shutdown result: blocker remains.** Deferring disposal alone is not safe shutdown semantics for unresolved tasks.

## B1 — Prepared-stream and Starlette response lifecycle

Explicit `PreparedAgentStream.close()` / `release_unconsumed()` and `_ManagedSseStream.aclose()` are idempotent. The new test closes an unstarted iterator and verifies immediate release without `gc.collect()`; it passed. Normal consumption transfers leases into the stream, whose inner generator releases them on normal completion or its own `finally` path. If a background pipeline survives the bounded drain, its done callback retains and releases the leases when that task actually finishes.

The API response attaches `BackgroundTask(prepared.release_unconsumed)`, not a close operation for the managed stream. Starlette’s `StreamingResponse` iterates the body and invokes the background task only after its response task group exits successfully. A send exception propagates before the background task call. On client disconnect, the task group can cancel the response task while it is sending a yielded chunk; async iteration does not itself call `aclose()` on this custom iterator. By that point `consume_leases()` has cleared the leases from `prepared`, so its background cleanup cannot close the iterator, cancel the inner pipeline, or release transferred leases.

I independently exercised the installed Starlette response with a managed stream and tracked fake leases:

- When `send()` raised before the body iterator started, `StreamingResponse` raised an `ExceptionGroup`; `BackgroundTask` did not run and both prepared leases remained unreleased.
- When the client disconnected while `send()` was blocked after a yielded chunk, the response’s background task ran, but the prepared object no longer owned either lease. The stream stayed open, the generator’s `finally` did not run, and both transferred leases remained unreleased at response return.

The explicit-close test therefore covers the direct API but not the ASGI paths where Starlette owns iteration. Those paths can leave background agent work running after disconnect and retain admission/repository-read protection until that work finishes; if the pipeline itself resists cancellation or stalls, cleanup may be delayed without a bound. Abandoning an object without invoking `close()` or `aclose()` also still falls back to weakref finalization; that fallback is not deterministic ownership.

**Prepared-stream result: blocker remains.** Response lifecycle paths do not guarantee close/cancellation of the managed stream or immediate release of its transferred resources.

## Regression observations

- Migration `0009_phase6_final_remediation` remains the grounding invariant migration; Remediation 3 reports no migration changes. The saved migration log records 0009 as head and its prior roundtrip check. I did not rerun migration/full-project suites for this focused audit.
- The new admission, PostgreSQL terminal-recovery, prepared-stream explicit-close, and shutdown-gate tests passed. Existing tests/source continue to show row-locked terminal writes, strict graph step enforcement, repository read leases, and process-local admission coordination.
- No Remediation 3 frontend source change was reported. The frontend lifecycle tests and log 06 are earlier baseline evidence, not a post-Remediation 3 rerun. The current UI mapping faithfully displays the backend’s false confirmed classification.
- No Phase 5/5.1 RAG or live Ollama benchmark was rerun, per scope. Logs 09 and 13 are earlier saved results and do not validate the post-Remediation 3 AST behavior. The saved 28/30 citation acceptance result is parser/benchmark evidence, not a semantic A4 validation result.

## Tests independently executed

Commands were run from `backend/` against the configured test environment; no live Ollama benchmark or full-project test suite was run.

- `python -m pytest -q tests/unit/test_phase6_audit_remediation_unit.py::test_a4_ast_all_eight_audit_probes_and_short_symbol_positive tests/unit/test_phase6_audit_remediation_unit.py::test_b1_unit_terminal_write_recovery_backoff_retry_and_exhaustion` — **2 passed in 2.64s**.
- Four focused PostgreSQL integration tests (`test_a4_audit_eight_probes_persisted_in_pg_and_api`, `test_b1_in_process_terminal_recovery_retry_and_non_overwrite_in_pg`, `test_b1_atomic_admission_slots_and_unconsumed_prepared_streams`, and `test_b1_shutdown_defers_engine_disposal_while_tracked_task_alive`) — **4 passed in 31.93s**.
- Ad hoc evidence-evaluator probes for fixed redirects, fixed shell commands, unrelated/late SSRF guards, and two claims sharing one citation — executed directly; results are recorded in the A4 table. These are audit probes, not committed tests.
- Ad hoc ASGI response probes using the installed Starlette `StreamingResponse` and the current `_ManagedSseStream` wrapper — executed directly; lifecycle results are recorded above. These are audit probes, not committed tests.

## Remaining limitations and exact blockers

1. **A4:** syntactic sink presence still over-confirms fixed local redirects and fixed shell commands; safeguards are not tied to the actual URL/input or execution order. False findings can be persisted and displayed as confirmed/evidence-verified.
2. **B1 shutdown:** unresolved tasks do not have an owner beyond lifespan/process termination. Skipping engine disposal preserves a live engine only while the process/event loop remains alive; it does not make teardown safe.
3. **B1 prepared streams:** Starlette send failure and disconnect during send do not guarantee `_ManagedSseStream.aclose()`. The route background task operates on the prepared object after lease transfer and cannot perform stream cleanup.

Bounded terminal-recovery exhaustion remains a documented operational limitation: it records an unresolved failure but does not durably retry until the next startup or manual action.

## Final readiness verdict

**NOT READY – BLOCKERS REMAIN**

Phase 6 remains open. Do not start Phase 7 until the A4 false-positive probes fail closed and B1 shutdown/ASGI stream cleanup has a resource owner that remains valid across actual response and process-teardown paths.
