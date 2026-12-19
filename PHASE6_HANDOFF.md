# Phase 6 handoff — AI agent system

**Implementation complete with documented limitations · 17 December 2026.** The final A4 rebinding correction and deferred PostgreSQL checks passed. The independent `NOT READY` verdict refers to the pre-fix snapshot. [Independent audit 7](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_7.md) · [Current status](PROJECT_STATUS.md)

## AST evidence correction

- The specialist records Python assignment expressions and resolves the right-hand value when the expression is the operand. Loop targets, including unpacking, augmented assignments and ambiguous conditional writes can shadow a parameter. Uncertain writes cannot establish that the original parameter reaches a redirect. Earlier aliases retain the provenance they had when evaluated. [Specialist implementation](backend/app/agents/specialists.py)
- Both fixed `/home` cases now yield `potential_issue` and `evidence_verified=false`. In mixed-claim tests the original dynamic alias is still verified, so the aggregate is only partially grounded. Existing aggregator validation remains in place. The database tests checked persisted classifications and the run-detail API for both fixed-destination cases. [Aggregator](backend/app/agents/aggregator.py) · [Unit regressions](backend/tests/unit/test_phase6_audit_remediation_unit.py) · [Integration regressions](backend/tests/integration/test_phase6_audit_remediation_integration.py)

## Recorded verification

- **149 focused unit tests and 19 PostgreSQL integration tests passed.** The database run covered persistence, authenticated API paths, admission, cancellation and row-lock contention. Two older test fixtures were aligned with the authenticated ownership contract after the initial run. Their assertions were preserved.
- Verified PostgreSQL **16.16**, database `repomind_test`, role `repomind_test_role`, loopback endpoint `127.0.0.1:55432` and final migration head `0011_phase9_users`. The temporary memory-backed test container was removed. Development `repomind` on port `5432` was outside the test target.
- The run used cached embeddings and model doubles. Live Ollama inference was outside this verification. [Historical live benchmark](docs/benchmarks/PHASE6_AGENT_REPORT.md)

The focused unit run used `pytest -q -p no:cacheprovider --tb=short` from `backend/` with `test_phase6_agents.py`, `test_phase6_audit_remediation_unit.py`, `test_phase6_shutdown.py`, `test_phase6_sse_response.py`, `test_phase6_stream_teardown.py`, `test_phase6_vector_ownership.py` and `test_rag_engine.py` under `tests/unit/`. The sequential integration run used the same flags with `test_phase6_audit_remediation_integration.py`, `test_phase6_shutdown.py` and `test_agents_integration.py` under `tests/integration/`.

## Remaining limits and invariants

- Evidence validation is bounded static analysis. Ambiguous writes or control flow can leave legitimate findings unverified. Evidence verification alone cannot establish runtime exploitability or comprehensive security coverage. Historical agent runs retain their original classifications.
- Preserve read-only tools, per-specialist provenance, claim-level citation validation, explicit grounding states, and sanitized public errors. Treat repository content as untrusted.
- Preserve single-worker admission, repository read leases, bounded cancellation and row-locked terminal writes. Forced process termination can lose in-memory retries or interrupt work. Startup reconciles committed running markers and does not replay execution. [Earlier lifecycle correction](docs/verification/PHASE6_FINAL_REMEDIATION_7.md)
- The next scope is recorded in the [Phase 11 handoff](PHASE11_HANDOFF.md).
