# Phase 6 handoff — AI agent system

**Status on 14 December 2026 · OPEN**  
**Independent verdict · NOT READY – BLOCKERS REMAIN**  
**Decision record · [Independent audit after Remediation 3, 13 December 2026](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_3.md)**

Three blockers remain, one A4 and two B1. They concern evidence validation, application shutdown and the lifetime of an HTTP streaming response. Phase 7 is unstarted and requires explicit user approval. This handoff records findings and proposed verification. It authorizes no changes.

## Evidence and chronology

The [development log](docs/development/DEVELOPMENT_LOG.md) records the original LangGraph implementation and `0007` in Step 17, then an earlier audit pass and `0008` in Step 18. The numbered rounds below begin with the response to the [initial final audit](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT.md). These are historical reports. Source locations in the blocker sections were checked against the local files. The audit's runtime probes have not been rerun for this handoff.

| Final remediation round | Implementation reported | Independent outcome |
| --- | --- | --- |
| [1 · Final blocker remediation](docs/verification/PHASE6_FINAL_BLOCKER_REMEDIATION.md) | Added inline claim checks, grounding reconciliation in `0009`, lifecycle deadlines, row-locked terminal transitions, strict graph steps, repository read protection and UI stream guards. | [Post-0009 audit](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_0009.md) accepted the forward grounding invariant and step limits. Evidence errors, admission races, cancellation and test coverage gaps remained. |
| [2 · A4 and B1](docs/verification/PHASE6_FINAL_REMEDIATION_2.md) | Separated claim clauses and risk domains, added atomic admission, explicit read leases, bounded cancellation drains, lingering-task tracking and contention tests. | [Post-round-2 audit](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_2.md) identified eight evidence cases, missing terminal-write retry, incomplete shutdown and reliance on garbage collection for unconsumed streams. |
| [3 · Targeted fixes](docs/verification/PHASE6_FINAL_REMEDIATION_3.md) | Introduced Tree-sitter scope facts, bounded terminal-write retries, shutdown admission gating, deferred engine disposal and explicit prepared-stream closure. | [Post-round-3 audit](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_3.md) confirmed progress on the earlier cases and identified the three blockers below. |

**How to interpret the counts.** The older [verification summary](docs/verification/VERIFICATION_SUMMARY.md) and saved logs 04 and 12 cover 129 backend tests and 32 Phase 6 tests in round 2. The [earlier live benchmark](docs/benchmarks/PHASE6_AGENT_REPORT.md) accepted 28 of 30 citations, a measure of citation parsing and prompt visibility. Round 3 reports 11 focused unit, 4 focused PostgreSQL, 38 Phase 6 and 135 full backend passes. These counts overlap. No matching round-3 full-suite log was found. The independent auditor reran two unit and four PostgreSQL tests successfully and separately reproduced failures with ad hoc probes. Neither the frontend suite nor live Ollama benchmark was rerun for round 3.

## A4 — Evidence must support the specific claim

**Observed in the audit.** A direct fixed local redirect to `/home`, the same destination assigned to a local variable and a fixed shell command with `shell=True` all became `confirmed_defect` with `evidence_verified=true`. A shared citation confirmed both a supported SQL claim and an unsupported fixed redirect. In the opposite direction, a private-IP check on another input or after an outbound fetch was treated as protective.

**Source trace.** Line numbers refer to the inspected snapshot. Use the symbols to locate code after edits.

- [backend/app/agents/specialists.py](backend/app/agents/specialists.py) lines 223–338 and 409–670 define `_AstCall`, `_AstAssign`, `_ScopeFacts`, `lookup_var_rhs()`, `expr_is_dynamic_interpolation()` and `_extract_chunk_ast_facts()`. Nested `_record_expr_tokens()` records safeguard statement indices without binding them to the operation's input.
- In the same file, `_scope_has_shell_or_code_exec()` (728–781) can confirm from the shell flag alone. `_scope_has_open_redirect()` (784–805) accepts the presence of a destination argument and checks safeguards across the scope. `_scope_has_ssrf()` (807–825) accepts any nonempty guard list even if its order check fails.
- `evaluate_specialist_finding()` calls `_extract_structured_findings()`. For risk claims, `_match_cited_chunks()`, `_assess_claim_evidence_support()` and `_evaluate_risk_domains()` decide whether the cited evidence supports each finding. Lines 1895–1907 set the confirmed or unverified fields.
- [backend/app/agents/graph.py](backend/app/agents/graph.py) calls [aggregate_specialist_findings_detailed()](backend/app/agents/aggregator.py), which reuses the same validator. [AgentService](backend/app/services/agent_service.py) stores findings in `_persist_completed_run()` (819) and returns them in `get_run_detail()` (2314). [get_agent_run()](backend/app/api/v1/endpoints/agents.py) exposes them. [AgentWorkflowPanel.tsx](frontend/src/components/AgentWorkflowPanel.tsx) lines 744–767 render the category and “Claim & Evidence Verified” badge.

**Required outcome.** Confirm each claim only when the cited operation and the input reaching it support that claim. Fixed destinations and fixed commands must remain unverified. Unsupported or ambiguous risk claims should return `potential_issue`, `evidence_verified=false` and an accurate uncertainty note. Evaluate each claim separately even when citations match. Credit a safeguard only when it applies to that value on the path before the operation. An unrelated or later check cannot justify a downgrade. Absence of an applicable check alone does not prove a defect. Preserve supported dynamic cases, short symbols, scope isolation and exclusions for non-executable text.

**Fixture conflict.** The [unit fixture](backend/tests/unit/test_phase6_audit_remediation_unit.py) at 1083–1098 checks `ip_str` and fetches `url`. The [integration fixture](backend/tests/integration/test_phase6_audit_remediation_integration.py) at 2227–2231 and 2305 checks `ip_s` and fetches `url`. Both expect an unverified finding. Preserve these cases and assertions. Add distinct coverage for a check tied to the actual destination, an unrelated check and a late check. Assert the reason as well as the category so a lack of proof cannot masquerade as a valid safeguard. Flag any genuine conflict before changing expectations.

## B1 — Shutdown must account for surviving work

**Current ownership.** [backend/app/main.py](backend/app/main.py) `lifespan()` resets admission at startup. Lines 105–148 close admission, drain agent tasks and then terminal recovery tasks with separate 10-second budgets. When survivors remain, shutdown logs the condition, sets `app.state.engine_disposed=False` and returns. [backend/docker-entrypoint.sh](backend/docker-entrypoint.sh) starts a single Uvicorn worker.

- [backend/app/services/concurrency.py](backend/app/services/concurrency.py) contains `begin_agent_shutdown()`, `reset_agent_shutdown()`, `is_agent_shutdown_in_progress()`, `reserve_agent_run_slot()`, `register_lingering_agent_task()`, `get_tracked_agent_task_count()` and `drain_all_agent_tasks()` (371–556). Registries belong to the event loop. [The agent endpoint](backend/app/api/v1/endpoints/agents.py) maps `ApplicationShuttingDownError` to HTTP 503 in `_raise_http_for_agent_error()`.
- [backend/app/services/agent_service.py](backend/app/services/agent_service.py) holds `PendingTerminalRecovery`, `_schedule_terminal_write_recovery()`, `_record_unresolved_recovery()` and `drain_terminal_recovery_tasks()` (95–383). `AgentService.recover_interrupted_runs()` (2346–2369) marks residual running rows failed on startup.

**Failure boundary.** The existing shutdown test releases a cancellation-resistant task on a live loop before a second lifespan exit. Deferring disposal preserves the pool only while that process and loop exist. An in-memory registry, flag or callback cannot complete work after termination. Restart reconciliation cannot establish that the intended terminal write completed.

**Required outcome.** Define who owns each task, database session and pending write through shutdown. Stop admission, drain cooperative work and account for work that survives the deadline before its resources disappear. Either finish cleanup under a live owner or establish a recoverable handoff for unfinished state with explicit restart behavior. Document the deadline and escalation policy. Demonstrate actual application and event-loop teardown with resistant work and outstanding recovery, bounded exit, no late use of disposed resources, and consistent persisted status after restart.

## B1 — Starlette must close the managed SSE stream

**Current ownership.** [backend/app/api/v1/endpoints/agents.py](backend/app/api/v1/endpoints/agents.py) `stream_agent_workflow()` (119–148) wraps the iterator in `StreamingResponse` with `BackgroundTask(prepared.release_unconsumed)`. The inspected Starlette `StreamingResponse.stream_response()` sends headers before iteration. Its `__call__()` invokes the background task after successful task-group exit.

- In [backend/app/services/agent_service.py](backend/app/services/agent_service.py), `AgentService.prepare_stream()` acquires both leases. `PreparedAgentStream.consume_leases()` (491–506) detaches finalizers and clears the prepared object's references on first iteration. Its `close()`, `release_unconsumed()` and `aclose()` only release leases it still owns.
- `_ManagedSseStream.__anext__()` starts the generator. `_ManagedSseStream.aclose()` (582–590) explicitly closes it and releases any unconsumed reservation. `AgentService.iter_sse_events()` and nested `_iter_sse_inner()`, `_cancel_and_drain_bg_task()` and `_on_bg_task_done()` (1506–1560, 2046–2048, 2119–2209) coordinate cancellation and final release.
- [backend/app/services/concurrency.py](backend/app/services/concurrency.py) implements `AgentAdmissionLease`, `RepositoryReadLease`, `acquire_repository_read_lease()` and active and lingering task tracking.

| Audit reproduction | Failure | Required outcome |
| --- | --- | --- |
| Initial response send raises before iteration | The exception bypasses the background task. Both prepared leases can remain held. | Close the managed iterator on response exit and release both unused leases immediately, even before the first event. |
| Client disconnects during a blocked body send after a yield | The background callback can run after transfer. The prepared object owns neither lease and the inner generator can stay suspended. | Ensure response cleanup closes the actual iterator, initiates pipeline cancellation and drains safely. Release both leases when work stops. |

Exercise both paths through the actual ASGI response with controlled `send` and `receive`. Include mid-body send errors, normal completion, repeated closure and a resistant pipeline. Preserve the transport error or cancellation. Observe generator cleanup, terminal status and final lease counts without forcing garbage collection. Any still-running pipeline must retain admission and repository protection under a tracked owner until safe release.

## Preserve these existing guarantees

- Keep per-specialist prompt provenance, inline citation checks, refusal to promote speculative claims, read-only tools, step and tool budgets, shared inference permits, sanitized errors and the direct RAG path.
- Preserve atomic admission, repository deletion conflicts, task registration, explicit idempotent close and cancellation handling. Releasing leases early while work still uses the repository would create a deletion race.
- Preserve `_persist_completed_run()`, `_persist_terminal_fallback()` and `_execute_terminal_row_write()` protections. Row locks and the `running` check allow one committed terminal outcome. Recovery uses fresh sessions, per-run deduplication and bounded exponential backoff. Exhaustion leaves process-local unresolved records and logs. This limitation is separate from the three blockers.
- Keep [migration 0009](backend/alembic/versions/0009_phase6_final_remediation.py), `ck_agent_runs_grounding_invariant` and [normalize_agent_grounding()](backend/app/schemas/agent.py). No schema change is established as necessary by this inspection.

## Focused tests rerun by the last auditor

These are the existing pytest function names from the two remediation suites. They establish a starting point for new coverage.

| Suite | Test function |
| --- | --- |
| Unit | `test_a4_ast_all_eight_audit_probes_and_short_symbol_positive` |
| Unit | `test_b1_unit_terminal_write_recovery_backoff_retry_and_exhaustion` |
| PostgreSQL | `test_a4_audit_eight_probes_persisted_in_pg_and_api` |
| PostgreSQL | `test_b1_in_process_terminal_recovery_retry_and_non_overwrite_in_pg` |
| PostgreSQL | `test_b1_atomic_admission_slots_and_unconsumed_prepared_streams` |
| PostgreSQL | `test_b1_shutdown_defers_engine_disposal_while_tracked_task_alive` |

## Recommended sequence after authorization

1. Capture the audit reproductions as regression cases first. Preserve existing tests and record pre-fix behavior. Start with [test_phase6_audit_remediation_unit.py](backend/tests/unit/test_phase6_audit_remediation_unit.py) and [test_phase6_audit_remediation_integration.py](backend/tests/integration/test_phase6_audit_remediation_integration.py).
2. Address A4 in the existing evaluator. Verify direct classifications, mixed claims sharing a citation, aggregation, PostgreSQL findings and run-detail responses together.
3. Address SSE response ownership and verify both sides of lease transfer. Then use a pipeline surviving a disconnect as one shutdown test case.
4. Address shutdown ownership and recovery under actual event-loop and process teardown. Check clean exit, deadline expiry, pending retries and restart separately.
5. Run the focused tests and the broader regressions in [test_phase6_agents.py](backend/tests/unit/test_phase6_agents.py) and [test_agents_integration.py](backend/tests/integration/test_agents_integration.py). Include [deletion and concurrency coverage](backend/tests/integration/test_deletion_and_concurrency_integration.py) and [AgentWorkflowPanel.test.tsx](frontend/src/components/AgentWorkflowPanel.test.tsx) for affected contracts. Use the [isolated test setup](PROJECT_CONTEXT.md#verification-infrastructure).

## Independent audit before closure

- Independently inspect the final source and exercise all three failure boundaries, including the audit's ad hoc cases. Record inputs, expected and observed outcomes, remaining work and lease counts. Direct iterator closure and a still-running test loop cover only part of the lifecycle.
- Verify no regressions in grounding, terminal exclusivity, retry behavior, admission limits, repository deletion protection, deadlines and step counts. Record the exact code snapshot, commands, isolated environment, outcomes and fresh evidence for each suite. Identify anything skipped or blocked and distinguish historical benchmarks from current verification.
- Require a written independent verdict resolving all three blockers before marking Phase 6 complete. Any unresolved blocker keeps the phase open. Approval to begin Phase 7 is a separate user decision.
