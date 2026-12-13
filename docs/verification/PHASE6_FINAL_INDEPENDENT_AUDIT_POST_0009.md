# RepoMind Phase 6 – Final Independent Re-Audit (Post-0009)

**Audit date:** 2026-12-13  
**Repository:** `RepoMind project root`  
**Scope:** Current source, tests, migration 0009 and its predecessor, API and frontend behavior, saved verification artifacts, and the prior independent audit.  
**Change boundary:** This report is the only project file created for this audit. No source, tests, migrations, configuration, or existing documentation were edited.

## 1. Executive summary

The final remediation closes several previously reported defects. Migration 0009 now repairs the required `grounded=true` database invariant; the synchronous and SSE paths put initial run creation and final persistence inside the common deadline; terminal writes use row locks and conditional state checks; repository deletion coordinates with active runs; the graph stops at its logical step budget; and the frontend protects replacement streams.

Phase 6 is **not ready to close**. A4 remains a demonstrated high-severity blocker. The new claim checker still treats co-occurring URL/security words and identifiers as proof of behavior. I independently reproduced a cited “open redirect” claim against code that only checks for an HTTPS prefix; the backend returned `confirmed_defect`, `evidence_verified=true`, and `grounding_status='grounded'`. A second reproduction put a supported plain-HTTP observation and an unsupported open-redirect claim under one citation; the combined finding was also confirmed and grounded. The frontend displays the first result with its “Claim & Evidence Verified” badge.

There is also a lifecycle guarantee gap: an SSE pipeline task that does not finish draining within five seconds can be left running after its registry entry is removed, while terminal fallback cleanup can wait without a bound after cancelling its write task. The tests exercise cooperative cancellation and do not cover a cancellation-resistant task. The new run-admission limit is also a check-before-registration rather than an atomic reservation, so concurrent starts can pass the cap together.

## 2. Final readiness verdict

# NOT READY – BLOCKERS REMAIN

The exact primary blocker is **A4 claim-to-evidence validation**. **B1 lifecycle cleanup is also PARTIAL** against the requested “no background task survives unexpectedly” guarantee. Phase 7 remains unstarted and is not approved by this audit.

| Finding | Status | Disposition |
|---|---|---|
| A1 – Per-specialist evidence provenance | PASS | Current aggregation validates citations against each specialist’s own prompt chunks. |
| A2 – Grounding invariant and migration 0009 | PASS, with documented roundtrip limitation | Required forward invariant is enforced; downgrade/re-upgrade data fidelity is not asserted. |
| A3 – Strict logical step budget | PASS | Routes to `END` at exhaustion; no extra aggregator invocation. |
| A4 – Claim-to-evidence validation | FAIL | Blocking: heuristics can confirm claims whose alleged behavior is absent. |
| B1/B4 – Lifecycle, timeout, cancellation | PARTIAL | Deadline coverage is materially improved; SSE drain and fallback cleanup are not strictly bounded. |
| B2 – Active-run deletion | PARTIAL | Source locking is sound; the named race test does not exercise the actual row-lock overlap. |
| B3 – Shared inference semaphore | PASS under the documented single-worker deployment | All production Ollama calls use `OllamaLlmClient`; permit scope includes stream close. |
| B5 – Public error sanitization | PASS | Stable safe messages and sensitive-value tests remain. |
| Repository deletion vs active execution | PASS under the documented single-worker deployment | Local leases plus PostgreSQL row locks and running-run checks coordinate the lifecycle. |
| C1 – Frontend stream replacement | PASS | New Analysis aborts and clears the old stream; replacement ownership and stale-output guards are tested. |
| C3 / Phase 7 gate | PASS | Phase 6 status is updated; Phase 7 remains unstarted in docs and dependencies. |
| Security regression review | PASS, within inspected scope | No new filesystem access path was found; existing path and error protections remain. |

## 3. Comparison with the previous independent audit

The previous audit, [`PHASE6_FINAL_INDEPENDENT_AUDIT.md`](PHASE6_FINAL_INDEPENDENT_AUDIT.md:8), returned `NOT READY – BLOCKERS REMAIN` and identified A4, A2, B1/B4, terminal fallback races, repository deletion, A3, B2, C1, and C3 concerns.

- **A4:** Citation span validation, inline-only citations, clause splitting, hedging, and contradiction rules are new. They reject the specific unrelated-span, same-file wrong-span, HTTPS-only, shell-false, uncited, and hedged examples in the added test. They do not establish that the cited code implements the alleged behavior; the false confirmation reproduced below remains the original blocker.
- **A2:** Migration 0009 and shared normalization resolve the original contradictory `(grounded=true, grounding_status='evidence_only')` state for the tested legacy rows. The forward invariant is now enforced in PostgreSQL and repaired on the tested application paths.
- **B1/B4:** Initial run creation, SSE initialization, graph execution, and final completed persistence are now bounded by the same monotonic deadline, with cleanup beginning before the initial commit. Terminal fallback writes are row-locked. Task-drain behavior is improved but is not strictly bounded end-to-end.
- **Repository deletion:** New read leases, active-run tracking, repository row locks, `AgentRun(status='running')` checks, and tool guards address the original cascade-deletion race within the stated one-worker deployment model.
- **A3:** The prior extra aggregator invocation at the budget limit is removed. The graph routes directly to `END` when no logical steps remain.
- **B2:** Row locking is present, but the new “concurrent completion” test pauses before `_persist_completed_run` acquires its row lock; deletion returns 409 because the active-task registry is populated. It does not prove the row-lock winner behavior under a true simultaneous lock race.
- **C1/C3:** Replacement stream ownership is now tested, and `docs/14_RAG_ENGINE.md` no longer describes Phase 6 as planning or unstarted.

## 4. A4 – Claim-to-evidence validation

**Status: FAIL — blocking.**

**Implementation:** `backend/app/agents/specialists.py`, `_assess_claim_evidence_support` (lines 115–300), `_split_post_citation_clauses` and `_HEDGING_RE` (lines 64–82), `_extract_structured_findings` (lines 690–835).  
**Frontend:** `frontend/src/components/AgentWorkflowPanel.tsx`, finding badge rendering (lines 730–769).  
**Tests:** `backend/tests/unit/test_phase6_audit_remediation_unit.py`, `test_a4_bug_security_finding_classification_and_downgrade` (lines 418–573); persistence coverage in `backend/tests/integration/test_phase6_audit_remediation_integration.py` (lines 126–218).

### Observed behavior

The implementation has meaningful safeguards: risk claims require an inline citation; unrelated and rejected spans do not validate; the tested wrong-span citation in the same file is downgraded; tested HTTPS-only and `shell=False` contradictions are downgraded; footer-only citation borrowing is rejected; and conditional wording such as “might” and bare “if” prevents confirmation. A supported plain-HTTP claim in the fixture is retained as a confirmed defect.

However, `_assess_claim_evidence_support` is lexical and construct-based, not behavior-aware. In the SSRF/HTTP/open-redirect rules (lines 221–242), a URL-related word such as `url` can satisfy `has_url_ops`, and the rule increments `domain_matched_positive` without checking for a redirect operation or verifying data flow. Identifier overlap establishes that a named symbol occurs in the span; it does not establish that the symbol has the claimed behavior. Multiple risk domains found in one sentence are assessed against the combined snippet, not independently proven propositions.

### Independent reproductions

1. I supplied a prompt-visible chunk containing only:

   ```python
   def validate_redirect_url(url: str) -> bool:
       return url.startswith('https://')
   ```

   The finding claimed that `validate_redirect_url` permits an open redirect to attacker-controlled destinations and cited the exact two-line span. `evaluate_specialist_finding` returned `category='confirmed_defect'`, `evidence_verified=True`, and `grounding_status='grounded'`. There is no redirect operation in the cited code; the observed conclusion is technically unsupported.

2. I supplied a `check_url` span that accepts HTTP(S) and calls `fetch_remote`, then made one cited finding assert both that it permits plain HTTP and that it allows an open redirect. The HTTP statement was supported; the redirect statement was not. Because both claims shared the same citation and item, the backend returned the whole finding as `confirmed_defect`, `evidence_verified=True`, and `grounded`.

These were read-only one-off executions against the checked-in implementation; they were not added as test cases.

### Required scenario assessment

| Scenario | Result |
|---|---|
| Valid citation attached to an unrelated claim | The added unit test rejects its unrelated SQL-injection claim; this specific case passes. |
| Citation to unrelated code in the same file | The added unit test cites the `format_banner` span for a `check_url` finding and downgrades it; this specific case passes. |
| Citation to contradictory code | Tested HTTPS-only and `shell=False` cases downgrade. Contradiction checks are narrow and pattern-specific. |
| Multiple claims sharing one citation | Not isolated when claims are joined in one bullet. Independent reproduction confirmed the unsupported open-redirect half along with the supported HTTP half. |
| Valid identifier without supporting behavior | Independent HTTPS-only `validate_redirect_url` reproduction was falsely confirmed. |
| Speculative security vulnerability | The added test downgrades a hedged race and an uncited RCE claim. The blanket hedging rule is conservative and can also downgrade valid conditional descriptions. |
| Conditional or hedged claim | `if` and `unless` are treated as hedges even when used to describe a deterministic code branch; this reduces false confirmations but creates false negatives. |
| Correctly supported confirmed defect | The fixture’s HTTP acceptance claim matches the supplied code and remains confirmed. |
| Valid citation with technically incorrect conclusion | Independent open-redirect reproduction was confirmed despite the absence of redirect behavior. |

**False-positive/false-negative assessment:** The checker fails closed for unsupported domains and many missing constructs, but “construct present” is not equivalent to “claim supported.” Its false-positive risk remains material because a valid identifier and co-occurring domain tokens can turn a technically incorrect claim into `confirmed_defect`. Its broad hedge matching also increases false negatives. The remediation report correctly says it is heuristic, but the observed false positive exceeds that limitation: the output is represented as verified and fully grounded.

**Frontend contract:** The panel uses `category` and `evidence_verified` supplied by the server. When those fields are true, it renders “Claim & Evidence Verified” (lines 757–769). Rendering matches the API classification, but it does not independently validate the claim, so the demonstrated backend error is presented to users as verified.

**Test evidence:** The A4 unit test passes in the independently rerun full backend suite, but its assertions cover several specific patterns and miss the behavior-absent open-redirect case and same-citation multi-claim case. A passing test suite does not resolve this finding.

## 5. A2 – Grounding invariant and migration 0009

**Status: PASS for the required forward invariant; roundtrip data fidelity is not verified.**

**Implementation:** `backend/alembic/versions/0009_phase6_final_remediation.py`, `upgrade` and `downgrade` (lines 37–121); `backend/app/models/agent_run.py`, `AgentRun.__table_args__` (lines 28–38); `backend/app/schemas/agent.py`, `normalize_agent_grounding` (lines 27–68) and response validators (lines 155–268); `backend/app/services/agent_service.py`, persistence (lines 221–405), list/detail (lines 1681–1788), and recovery (lines 1815–1838).

Migration 0009 recomputes evidence from prompt-included references, treats abstention and non-completed records conservatively, demotes rejected or unverified citations, normalizes `grounded` from the new status, and creates `ck_agent_runs_grounding_invariant`:

`grounded=true` implies `grounding_status='grounded'`, `abstained=false`, and `evidence_available=true`.

The model declares the same constraint. The shared helper normalizes abstention, known nonterminal statuses, missing evidence, unknown grounding labels, and the reverse mismatch where status says grounded but the boolean is false. It is called on terminal persistence, fallback persistence, recovery, list, and detail operations. REST response models also validate the grounding fields. The SSE `done` object is assembled directly rather than passed through the Pydantic response model; the current graph and RAG-bypass producers supply coherent values, but this path has no second serialization guard.

**Tests:** `test_migration_0008_to_0009_grounding_invariant_and_roundtrip` in `backend/tests/integration/test_phase6_audit_remediation_integration.py` (lines 1021–1237) inserts valid grounded, contradictory, rejected-citation, no-evidence, abstained, and null-findings legacy rows; checks their values after upgrade (lines 1170–1190); verifies the CHECK rejects a contradictory write (lines 1192–1200); then downgrades, re-upgrades, and runs `alembic check` (lines 1202–1226). The independently rerun full backend suite passed this test.

**Limitation:** The test does not reassert row values after the downgrade/re-upgrade. Downgrading through 0008 drops `findings_json`, `grounding_status`, and `evidence_available` by design (`0008_phase6_audit_remediation.py`, lines 71–76); re-upgrade therefore cannot preserve all 0009 metadata. The new CHECK is one-way as required, while application normalization handles reverse mismatches on the inspected regular paths. I found no normal application write path that bypasses that normalization. Do not interpret the roundtrip test as proving lossless data restoration.

## 6. B1/B4 – Complete lifecycle, timeout, and cancellation

**Status: PARTIAL.**

**Implementation:** `backend/app/services/agent_service.py`, `_await_with_deadline` (lines 137–145), `_persist_terminal_fallback` (lines 221–288), `_persist_completed_run` (lines 289–405), synchronous execution (lines 407–948), stream preparation (lines 950–1034), and SSE lifecycle (lines 1036–1679); `backend/app/agents/graph.py`, `_check_deadline` (lines 50–54).

The 240-second monotonic deadline starts before request validation. Synchronous repository preflight, `FOR SHARE` state check, initial run insert/commit, routing, graph/RAG execution, and completed persistence are wrapped under that deadline. `run_attempted` and active-run registration occur before the initial commit, so timeout or cancellation after a successful commit can invoke fallback. SSE preparation uses the same deadline; iterator initialization checks disconnect before creating the row, bounds its repository query and commit, checks disconnect again after commit, and then tracks the execution task. Graph execution and final persistence use the prepared deadline. Timeout/cancel paths roll back the request session and use a separate fallback session.

Both terminal writers use `SELECT ... FOR UPDATE`. `_persist_completed_run` saves the current status before rollback and raises a conflict if another terminal transition won; fallback updates only a row still in `running`. This is a sound single-winner pattern at source level. No use of `asyncio.shield` was found that allows a completion write to overwrite a terminal state.

### Residual lifecycle gap

The claimed bounded task cleanup is not fully guaranteed:

- `_persist_terminal_fallback` first waits five seconds on a shielded write, but after timeout it cancels the write task and then awaits `asyncio.gather` without a timeout (lines 270–287). If database-task cancellation does not return, this cleanup can exceed the deadline indefinitely.
- In SSE cancellation/finalization, the pipeline is cancelled and drained for up to five seconds, but drain timeout is swallowed (lines 1610–1629 and 1658–1678). The generator can then unregister the task even if it has not completed. The outer repository read lease ends with the generator, so a cancellation-resistant pipeline could continue after its task tracking and lease are gone.
- The tests use cooperative async models and normal database operations; they do not assert task completion after a cancellation-resistant DB/model task or after the five-second drain expires.

This is not reproduced by the independently run tests, but it prevents a source-level guarantee that no background task survives. Treat it as a closure gap for the strict B1 requirement.

The run admission limit is also not atomic: `_enforce_run_admission_limit` checks the current task registry before repository preflight (lines 213–219, 429–453, 974–1034), while a run is registered only after preflight at line 519 or after SSE row creation at line 1535. A burst of requests can all pass the check before any registers, exceeding `agent_max_concurrent_runs` and increasing DB-session pressure.

### Stage and test coverage

`test_b1_sse_disconnect_cancels_cleanly_at_all_five_stages` (integration test lines 221–376) tests disconnect during router, specialist, follow-up, aggregation, and persistence. `test_b1_b4_early_lifecycle_cancellation_timeouts_and_races` (lines 378–711) tests disconnect before creation, cancellation during init commit, post-commit disconnect, synchronous initial-commit timeout, timeout/disconnect overlap, and terminal outcomes. `test_b4_complete_run_timeout_across_stages_and_b5_sanitization` (lines 860–1014) tests routing, specialist, and final persistence timeouts. The source-level outer deadline covers evidence gathering and other graph stages, but timeout is not independently injected at every requested stage. The terminal outcome checks for fallback versus completion are sequential winner-order tests, not a true simultaneous DB lock race.

## 7. Repository deletion versus active agent execution

**Status: PASS under the documented single-worker deployment model.**

**Implementation:** `backend/app/services/concurrency.py`, repository read/write coordination and active-run registry (lines 58–143 and 198–276); `backend/app/services/agent_service.py`, run admission and repository read leases (lines 407–520, 950–1034, 1475–1544); `backend/app/services/repository_service.py`, `disconnect_repository` (lines 688–788) and `recover_pending_deletions` (lines 825–908); `backend/app/agents/tools.py`, `_ensure_repo_active` (lines 90–109) and guards before each tool operation (lines 127–140, 184–196, 276–290, 388–400); `backend/app/models/repository.py` and `agent_run.py`, cascade relationships and foreign keys.

Within one worker, read leases and exclusive locks are acquired without an awaited gap between checking and registering. A repository delete takes a PostgreSQL `FOR UPDATE` lock, rejects process-local active work and any persisted `AgentRun(status='running')`, records durable deletion intent, cleans Chroma, and deletes the PostgreSQL row only after cleanup succeeds. Run creation obtains `FOR SHARE`, checks deleting states, and commits its running row before releasing the DB lock; later tool calls recheck the repository state. Interrupted-run recovery runs before pending-deletion recovery during startup (`backend/app/main.py`, lines 73–95). Chroma cleanup failure preserves `delete_failed` state for retry.

**Tests:** `test_blocker4_repository_deletion_vs_active_agent_execution` (integration test lines 1241–1433) asserts delete rejection during agent execution, agent rejection while deletion is in progress, concurrent same-process delete rejection, cancellation cleanup, failure/retry, and recovery of a pending deletion after stale run recovery. `test_startup_recovery_finishes_pending_deletions_across_boundaries` in `backend/tests/integration/test_deletion_and_concurrency_integration.py` (lines 266–332) exercises Phase 4 recovery boundaries. The full independently rerun backend suite passed both. The tests cover Chroma failure; they do not inject a PostgreSQL commit failure after external vector cleanup.

The coordination registries and locks are process-local, and the docs explicitly scope them to one Uvicorn worker (`concurrency.py`, lines 13–14). PostgreSQL row locking and running-run checks support the database side of the protocol, but multi-worker operation was not claimed or tested. No active-run cascade deletion was found in the supported path.

## 8. Regression review – other Phase 6 controls

### A1 – Specialist attribution: PASS

`backend/app/agents/aggregator.py`, `aggregate_specialist_findings_detailed` (lines 72–99 and 129–177), reevaluates each finding against only that specialist’s `chunks_used` and persists attributed source references. `test_a1_per_specialist_provenance_and_cross_specialist_isolation` in `backend/tests/unit/test_phase6_audit_remediation_unit.py` (lines 123–194) and integration persistence tests passed in the independent full-suite run.

### A3 – Logical step budget: PASS

`backend/app/agents/graph.py`, node guards and `route_after_*` functions (lines 107–165, 193–272, 274–434, 436–507, 509–608), route directly to `END` when the budget reaches zero. `test_a3_strict_step_limits_invariant` (unit test lines 284–375) checks max steps 1, 2, 3, 4, 5, and 6; it asserts the exhausted three-step graph has no aggregator or budget-stop trace. This passed independently.

### B2 – Active-run deletion: PARTIAL verification

`AgentService.delete_run` checks the active registry, locks the `AgentRun` row, checks status and registry again, then commits deletion (`agent_service.py`, lines 1791–1812). The integration test at lines 715–789 returns 409 while inference is active and during a pause immediately before `_persist_completed_run`; because the task remains registered, it does not exercise deletion contending with the actual completion row lock. After completion, deletion succeeds. Source behavior is defensible; the precise DB lock race remains untested.

### B3 – Shared inference semaphore: PASS

`backend/app/rag/llm_client.py`, `acomplete` and `astream` (lines 146–223), hold an inference permit through invocation and through stream iterator `aclose()`. `backend/app/services/concurrency.py`, `get_inference_semaphore` and `acquire_inference_permit` (lines 146–195), use a per-event-loop semaphore keyed by the configured limit. Production Phase 5 and Phase 6 clients use the same configured limit. Unit and integration tests cover shared RAG/agent inference, wait cancellation, exception, timeout, and overlap; the independent full suite passed. The code is process-local, consistent with the one-worker deployment note.

### C1 – Frontend stream replacement: PASS

`frontend/src/components/AgentWorkflowPanel.tsx` aborts the current request, cancels the reader, increments sequence state, resets loading and output on New Analysis (lines 296–312), rejects stale events and responses (lines 436–524), and clears the reader only if it still owns the ref (lines 531–537). `AgentWorkflowPanel.test.tsx` verifies abort, reader cancellation, reset, and stale token/source suppression (lines 362–457), then starts a replacement stream before resolving the original fetch and checks the replacement reader stays owned (lines 459–556). Independent Vitest passed all five panel tests.

### Phase scope and docs: PASS

`docs/14_RAG_ENGINE.md` line 6 now describes Phase 6 as having completed remediation pending independent audit. `backend/app/api/v1/router.py` lines 41–44 leave future comparison routes commented out, and `backend/requirements.txt` contains `langgraph==1.3.2` but no Phase 7 queue or comparison dependency. `README.md`, `PROJECT_STATUS.md`, `DEVELOPMENT_PLAN.md`, and `VERIFICATION_SUMMARY.md` continue to say Phase 7 is not started and awaits explicit user approval.

## 9. Security findings

**Status: PASS within the inspected scope; A4 remains a claim-integrity security blocker.**

The new toolkit continues to query PostgreSQL rather than read arbitrary host paths. `validate_safe_repo_path` rejects absolute paths, drive letters, traversal, null bytes, and controls (`backend/app/agents/sanitizer.py`, lines 80–97); toolkit operations revalidate before database reads. Repository deletion coordination adds database status checks, not filesystem access. Public error mapping remains allowlisted/generic for unknown exceptions (`sanitizer.py`, lines 111–164; `backend/app/api/v1/endpoints/agents.py`, lines 49–73). Security and adversarial tool tests passed in the independently rerun full backend suite.

The A4 false confirmation can misstate a vulnerability as verified, which is a security-analysis integrity defect; it does not create a new repository access primitive or runtime exploit path in RepoMind itself.

## 10. Verification evidence

### Independently executed in this audit

- From `backend`: `.\venv\Scripts\pytest.exe -v` — **124 passed** in **240.81 seconds**, exit code 0. This included A1–A4 unit/integration coverage, migration 0008→0009 roundtrip, lifecycle, deletion recovery, Phase 4/5 regression, and security tests.
- From `frontend`: `npm test -- --run` — **13 passed** across two test files in **6.64 seconds**, exit code 0 (5 `AgentWorkflowPanel`, 8 `RagChatPanel`).
- Two read-only A4 reproduction calls — both returned `confirmed_defect`, `evidence_verified=true`, and `grounding_status='grounded'` for unsupported open-redirect conclusions.

### Inspected in saved logs/artifacts only

- `docs/verification/01_filesystem_security_tests.log`: 10 passed.
- `02_backend_unit_tests.log`: 80 passed, 44 deselected.
- `03_backend_integration_tests.log`: 44 passed, 80 deselected.
- `04_backend_full_suite.log`: 124 passed.
- `05_alembic_migrations.log`: reports 0009 at head, clean schema checks and migration roundtrips on development/test DBs; also reports empty application tables at capture time.
- `06_frontend_lint_and_build.log`: reports ESLint with zero errors and successful `tsc -b && vite build`.
- `07_phase4_embedding_tests.log`: 14 passed; `08_deletion_and_concurrency_tests.log`: 7 passed; `09_phase5_rag_tests.log`: 24 passed.
- `12_phase6_agent_unit_and_integration_tests.log`: 27 passed.
- `13_phase6_live_benchmark.log`, `docs/benchmarks/PHASE6_AGENT_REPORT.md`, and `phase6_agents_benchmark_results.json`: report 7 live cases, 7/7 route and bypass matches, 31 accepted/0 rejected prompt-visible citation candidates, 0 timeouts, average 59.8 seconds and max 130.1 seconds, plus deterministic no-evidence abstention. The report correctly defines citation acceptance as parser/span acceptance, not adjudicated claim accuracy.

I did **not** independently rerun ESLint, the production build, or the live Ollama benchmark. The backend and frontend test reruns above are this audit’s independent test results; the remaining outcomes are log-reported only. The workspace root has no Git metadata, so the remediation report’s code-freeze claim could not be checked against a commit or diff.

## 11. Remaining limitations

1. A4’s static lexical/domain checks do not perform control-flow, data-flow, or semantic entailment analysis; the observed false positive is sufficient to keep the blocker open.
2. SSE cancellation is tested with cooperative tasks. The five-second drain/fallback path does not strictly guarantee that cancellation-resistant background work is gone before unregistration.
3. The run-admission cap can be exceeded by a burst because reservation occurs after preflight.
4. Grounding metadata downgrade through 0008 is destructive by design; the re-upgrade test checks schema health but not restoration of row values.
5. B2’s exact row-lock contention and PostgreSQL failure after Chroma cleanup are not directly tested.
6. Repository and semaphore coordination is event-loop/process-local and is documented for a single worker.
7. The live benchmark is a smoke test on one repository and model, not a security-quality dataset.

## 12. Exact unresolved blockers

1. **A4 – Claim support is not established by construct co-occurrence.** A valid symbol and citation plus a URL token can yield a confirmed open-redirect finding even where no redirect exists. The API, persisted finding, grounding state, and frontend badge can all represent that unsupported claim as verified.
2. **B1 – Strict background-task drain is not guaranteed.** SSE suppresses a drain timeout and unregisters the task; terminal fallback can then outwait its nominal bound. The cooperative tests do not establish the required no-surviving-task property under a cancellation-resistant operation.

The admission-cap race is a separate resource-control defect to resolve or explicitly accept before relying on `agent_max_concurrent_runs=8`. The migration roundtrip data-loss note and B2 race-test gap are documented limitations, not demonstrated forward-path invariant failures.

## 13. Recommendation for Phase 6 closure

Keep Phase 6 open. Replace or strengthen A4 so unsupported or multi-proposition claims cannot become `confirmed_defect` or `grounded` solely from identifier/domain-token overlap, and add the reproduced open-redirect and shared-citation cases as regression assertions. Make cancellation cleanup retain ownership until the SSE pipeline has actually finished, with a defined terminal outcome if it cannot be drained; make the run-admission cap reserve capacity atomically. Then rerun the lifecycle, migration, backend, frontend, lint/build checks and the live smoke benchmark, and obtain the next independent audit.

**Phase 7 remains NOT STARTED and awaits explicit user approval.**
