# Phase 6 — Independent Audit After Remediation 4

**Audit date:** 2026-12-14  
**Baseline commit:** `35f563157c3d7318d80726f13e9e1976ac20864e`  
**Verdict:** **NOT READY – BLOCKERS REMAIN**

## Executive summary

The focused source review and unit tests support the A4 and Starlette SSE fixes. Fixed redirect destinations and fixed shell commands are downgraded; request data is tied to actual sink operands; guard checks are value and order sensitive. The findings evaluator continues to recheck individual findings during aggregation, and the persistence path stores the resulting classification. The ASGI response now explicitly closes the managed iterator on normal response exit and exceptional exit. The focused unit suites passed, including response tests with lease counters and process/event-loop shutdown coverage.

One B1 blocker remains: startup catches and suppresses errors from `recover_interrupted_runs()` and then proceeds to mark the application ready. A connected database is not sufficient evidence that reconciliation succeeded. If the conditional update or its commit fails, previously committed `running` markers remain unreconciled while the worker can admit new work. The stated guarantee that restart reconciles these records therefore does not hold for this failure path.

The integration tests were not run because `TEST_DATABASE_URL` is unset. This prevents independent confirmation of the claimed PostgreSQL persistence, transaction race, durable restart reconciliation, and related database-backed coverage. No live Ollama benchmark or unrelated expensive suite was run. No application source was modified during this audit.

## Workspace and evidence reviewed

- Confirmed working directory: `C:\Users\kittu\OneDrive\Documents\RepoMind`.
- `git rev-parse HEAD` returned the baseline commit above. The remediation source and tests are uncommitted working-tree changes on `main`; `git status --short --branch` showed modifications to the five reported implementation files and new test/report files. This audit did not stage or revert them.
- Read `PROJECT_CONTEXT.md`, root `PHASE6_HANDOFF.md`, `docs/verification/PHASE6_FINAL_REMEDIATION_4.md`, and `docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_3.md`. The handoff file does not exist at the `docs/verification/PHASE6_HANDOFF.md` path named by the session instructions; it exists at repository root.
- Inspected `backend/app/agents/specialists.py`, `backend/app/agents/aggregator.py`, `backend/app/services/agent_service.py`, `backend/app/services/concurrency.py`, `backend/app/main.py`, `backend/app/api/v1/endpoints/agents.py`, and the new/expanded Phase 6 tests.
- `git diff --check` exited 0. Git printed line-ending conversion warnings for changed source/test files.

## A4 — AST evidence validation

### Source findings

`specialists.py` now tracks declared function parameters and resolves simple aliases using assignments that precede each use. `_has_input()` operates on the resolved sink operand: a fixed literal does not establish input; redirect and shell inputs can flow from declared parameters or supported request-data expressions; SSRF specifically requires request input. It follows only a bounded subset of expressions and fails closed on unsupported shapes.

`_scope_has_open_redirect()` collects redirect call destinations and `Location` header assignments. `_scope_has_shell_or_code_exec()` collects the actual command operands and does not treat `shell=True` by itself as proof of command injection. `_scope_has_ssrf()` collects URL/destination arguments for supported outbound calls. `_check_sink_inputs()` evaluates each operand and distinguishes `confirmed`, `safeguarded`, `unverified`, and no relevant sink. Thus the claim remains limited to supported AST forms; it is not whole-program taint analysis.

`_guarded()` walks enclosing branches and preceding rejecting `if` statements rather than accepting guard tokens from arbitrary statements. `_checks_value()` ties supported checks to the operand (including bounded URL/host/IP derivations), checks branch polarity and recognized reject branches, and the guard search is performed relative to the operation. A check on another value or a check after the sink does not count. The tests also cover accepting-only guards, else branches, compound redirect-prefix checks, reassignment, several outbound calls and host checks incorrectly applied to shell commands.

The evaluation path is consistent with the reported persistence boundary: specialist findings are assessed per claim; aggregation re-evaluates against that specialist's evidence; completed-run persistence serializes those structured findings; run detail returns the stored values. The expanded integration regression constructs three claims with a shared citation and expects only the interpolated SQL finding to be confirmed, with the fixed redirect and command downgraded in both database JSON and the API response. That integration assertion could not be executed in this audit.

### A4 result

The directly inspected logic addresses the previous false positives and the new unit regressions exercise them. The executed audit-specific unit set passed. No remaining A4 blocker was reproduced by the available independent unit coverage. Limitations remain for unknown input provenance and unsupported expression/control-flow forms; these appropriately need uncertainty rather than confirmed evidence.

## B1 — Shutdown and recovery

### Verified behavior

- Admission reservation checks the event-loop shutdown gate. A prepared stream checks again at first iteration, so shutdown rejects both new admissions and preflight work not yet consumed.
- Run/preflight tasks, lingering pipelines, first terminal writes, and retry workers are tracked. Shutdown wakes retries and repeatedly samples tracked tasks against a shared deadline.
- The shutdown path disposes the embedding/vector caches and engine only after the tracked drain reports no remaining tasks. If draining fails or times out, it retains resources for live owners during the still-running loop and reports that forced process exit can lose in-memory work.
- Terminal writes lock the row and change only a row still in `running`. Startup reconciliation is a conditional SQL update of only `running` rows, so concurrent terminal winners and repeated recovery are protected by the status predicate. The report's restart race test is well targeted but was not run here.
- Forced termination cannot preserve in-memory tasks. The implementation report accurately limits the promise to bounded application draining plus reconciliation of committed `running` rows on a later successful startup. It does not claim Python can force a permanently cancellation-resistant task to cooperate.

### Blocker: recovery failure does not block readiness

In `main.py`, startup wraps `AgentService.recover_interrupted_runs(session)` in `except Exception`, logs `agent_run_recovery_check_failed`, and continues through the lifespan to `repomind_ready`. It does not abort startup or gate agent admission when the recovery update/commit fails. Therefore old `running` records are only reconciled if that operation succeeds. If the database health check succeeds but this recovery transaction fails, the service can accept new requests while stale records remain, contrary to the requested restart recovery guarantee.

This is a source-level failure path and was not presented as tested by the report. It remains a blocker because the requested B1 property is unconditional for a successful restart, whereas current readiness is independent of recovery success. A future fix should either make run reconciliation startup-critical or retain a readiness/admission gate until reconciliation succeeds, with a regression that forces the recovery transaction to fail and verifies no new agent run is admitted.

## B1 — Starlette SSE lifecycle

`_AgentStreamingResponse.__call__()` wraps Starlette's sender in `try/except BaseException`; on error it attempts `body_iterator.aclose()` and re-raises the original transport/cancellation error. On normal return (including Starlette returning after a disconnect during send), it also awaits `aclose()`. The endpoint closes the prepared object if response construction fails.

`_ManagedSseStream.aclose()` is idempotent, releases still-prepared leases before iteration, and after transfer creates one generator-close task shared by close callers. Shielding lets cleanup finish through repeated cancellation. The generator keeps leases attached while an uncooperative pipeline remains active, registers that task as lingering, and its completion callback releases ownership when work actually stops. This avoids an early repository-read release while code may still be using the repository. The response path no longer depends on successful Starlette background-task execution for lease cleanup.

The new tests exercise initial send failure, mid-body send failure, disconnect during a blocked send, cooperative and resistant pipelines, repeated request cancellation, disconnect while awaiting another event, normal completion, explicit/repeated close, pre-iteration shutdown rejection, and actual admission/read lease counts. They assert release call counts and terminal writes, without garbage collection. These source and test paths address the previous ASGI ownership defect.

## Verification run

From `backend/`:

- `.\venv\Scripts\python.exe -m pytest -q tests/unit/test_phase6_audit_remediation_unit.py tests/unit/test_phase6_shutdown.py tests/unit/test_phase6_sse_response.py` — **64 passed in 13.59s**.
- Inspected the integration fixture and evaluated the test target without printing credentials: `TEST_DATABASE_URL unset`. PostgreSQL tests were not run. This includes the report's persistence/API assertion, transaction race, actual durable restart reconciliation, and PostgreSQL lifecycle coverage.
- No live Ollama benchmark and no unrelated expensive suites were run, as requested.

The remediation report's test totals and PostgreSQL results are historical claims in that report, not independently verified results in this audit.

## Exact blocker and remaining scope

1. **B1 restart recovery/readiness:** `main.py` logs and suppresses `recover_interrupted_runs()` failures, then accepts traffic. Stale committed `running` rows can survive a restart that otherwise starts successfully. Make reconciliation success a prerequisite for agent admission (or readiness), and add a failure-path regression.
2. **Database-backed verification unavailable:** `TEST_DATABASE_URL` is unset, so the persistence, API, row-lock race, and durable restart cases could not be independently rerun. This is a verification gap; no unknown database was contacted or migrated.

The forced-termination limitation itself is accurately documented and is not a separate blocker. Phase 6 remains open. Phase 7 was not started.
