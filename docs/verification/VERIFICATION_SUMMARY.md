# RepoMind – Phases 1–6 Reproducible Verification Report

> Report Date: `2026-12-13T17:15:00+05:30`  
> Host Platform: Windows 11 (`win32`), Python `3.11.0`, Docker `postgres:16-alpine` (`repomind-postgres-1`), Ollama (`qwen2.5:3b`), Node `v24.15.0`  
> System RAM / Compute: 16 GB RAM, CPU-only PyTorch (`2.10.0+cpu`), no discrete NVIDIA GPU  
> Status: **PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT** *(Phase 7 remains unstarted awaiting independent Phase 6 re-audit and explicit user approval)*

---

## 1. Captured Execution Evidence Index

All application source files (`backend/app/`, `frontend/src/`), Alembic migrations (`0009_phase6_final_remediation`), tests, and benchmark scripts were frozen prior to running the complete verification pipeline and live benchmark ([`PHASE6_FINAL_REMEDIATION_2.md`](PHASE6_FINAL_REMEDIATION_2.md) documents all A4 + B1 fixes and regression coverage):

| Check | Log / Artifact File | Timestamp (Local) | Exit Code | Verified Outcome |
|---|---|---|---|---|
| **Live Phase 6 Agent Benchmark (`fastapi/fastapi` `a11076c` + `qwen2.5:3b`)** | [`13_phase6_live_benchmark.log`](13_phase6_live_benchmark.log), [`PHASE6_AGENT_REPORT.md`](../benchmarks/PHASE6_AGENT_REPORT.md) | `2026-12-13T17:05:09.3166535+05:30` | `0` | `route_accuracy=1.0` (`7/7`), `bypass_accuracy=1.0` (`7/7`), `1` `grounded` / `5` `partially_grounded` / `1` `evidence_only`, `0` timeouts (`125.6s` max composite, `58.5s` avg), `28` accepted / `2` rejected (`citation_acceptance_rate=0.9333`), `max_logical_steps_observed=5`, `max_trace_events_observed=7`, deterministic abstention passed (`llm_call_count=0`, `0` leftover DB rows) |
| **Filesystem & Handle Security Suite** | [`01_filesystem_security_tests.log`](01_filesystem_security_tests.log) | `2026-12-13T16:51:13.4741595+05:30` | `0` | **10 passed in 1.38s** (`test_security_audit.py`) |
| **Backend Unit Suite (`-m unit`)** | [`02_backend_unit_tests.log`](02_backend_unit_tests.log) | `2026-12-13T16:51:16.2332009+05:30` | `0` | **82 passed, 47 deselected in 8.91s** |
| **Phase 4 Embedding & Vector Store Focus** | [`07_phase4_embedding_tests.log`](07_phase4_embedding_tests.log) | `2026-12-13T16:55:01.1993485+05:30` | `0` | **14 passed in 34.76s** (PG + live CPU `BAAI/bge-small-en-v1.5` + ChromaDB) |
| **Deletion Recovery & Barrier Concurrency Suite** | [`08_deletion_and_concurrency_tests.log`](08_deletion_and_concurrency_tests.log) | `2026-12-13T16:55:42.9224688+05:30` | `0` | **7 passed in 26.30s** (failure boundaries, startup recovery, barrier races) |
| **Phase 5 / 5.1 RAG Engine & API Focus** | [`09_phase5_rag_tests.log`](09_phase5_rag_tests.log) | `2026-12-13T16:53:51.4998585+05:30` | `0` | **24 passed in 54.51s** |
| **Phase 6 Agent & Remediation Focus** | [`12_phase6_agent_unit_and_integration_tests.log`](12_phase6_agent_unit_and_integration_tests.log) | `2026-12-13T16:51:40.4183646+05:30` | `0` | **32 passed in 125.79s** (`9` base unit + `9` remediation unit + `3` base PG integration + `11` remediation PG integration covering A1–A4, B1–B5, Blocker 4, cancellation-resistant SSE drain, atomic admission burst, PG `FOR UPDATE` row lock, and `0007`–`0009` migrations) |
| **Backend Integration Suite (`-m integration`)** | [`03_backend_integration_tests.log`](03_backend_integration_tests.log) | `2026-12-13T16:56:15.2594250+05:30` | `0` | **47 passed, 82 deselected in 256.19s** (`repomind_test` DB) |
| **Complete Backend Test Suite (`pytest -v`)** | [`04_backend_full_suite.log`](04_backend_full_suite.log) | `2026-12-13T17:00:42.6411396+05:30` | `0` | **129 passed in 256.09s** (`0` failed, `0` skipped) |
| **Alembic `0009`, PostgreSQL 16, Deps & Ollama Checks** | [`05_alembic_migrations.log`](05_alembic_migrations.log) | `2026-12-13T17:14:29+05:30`–`17:14:59+05:30` | `0` | `0009_phase6_final_remediation (head)` + `alembic check` clean dev & test; `0009 -> 0008 -> 0007 -> 0006 -> head` roundtrip clean; `0` leftover rows across all 8 domain tables on `repomind` & `repomind_test`; `{"phase6_langgraph": "1.3.2", "ollama_max_concurrent_inferences": 1, "agent_max_steps": 6, "agent_max_concurrent_runs": 8, "agent_timeout_seconds": 240, "phase7_or_deferred_packages": []}`; `qwen2.5:3b` ready |
| **Frontend Vitest, ESLint & Vite Build** | [`06_frontend_lint_and_build.log`](06_frontend_lint_and_build.log) | `2026-12-13T16:50:55+05:30`–`16:51:07+05:30` | `0` | `vitest run`: **14 passed** (`6` `AgentWorkflowPanel.test.tsx` incl. replacement-stream ownership & downgraded A4 UI display + `8` `RagChatPanel.test.tsx`); `eslint .`: `0` errors; `tsc -b && vite build`: **built in 2.43s** |
| **Historical Phase 5.1 Artifacts (Closed Baseline)** | [`10_phase5_1_live_benchmark.log`](10_phase5_1_live_benchmark.log), [`11_tokenizer_parity_audit.log`](11_tokenizer_parity_audit.log) | `2026-12-07` | `0` | Preserved closed Phase 5.1 benchmark (`code_hit_at_1=0.60`, `code_hit_at_5=1.00`, `code_mrr_at_5=0.77`) and tokenizer parity audit (`11/12` `diff=0`, `P11` `diff=+7`) |

---

## 2. Final Remediation 2 Highlights (Post-`0009` A4 + B1 Audit)

See [`PHASE6_FINAL_REMEDIATION_2.md`](PHASE6_FINAL_REMEDIATION_2.md) for complete root-cause analysis and [`PHASE6_FINAL_BLOCKER_REMEDIATION.md`](PHASE6_FINAL_BLOCKER_REMEDIATION.md) for earlier Blocker 1–4 history:

1. **A4 — Construct-Specific & Clause-Level Claim-to-Evidence Validation (`specialists.py`)**: Separated `plain_http`, `open_redirect` (requiring actual HTTP redirect sinks/Location headers rather than `url`/`redirect` parameter names), and `ssrf_fetch` (requiring outbound network fetch calls); separated `tls`, `weak_crypto`, `auth_bypass`, `concurrency_race`, `resource_leak`, `exception_swallow`, and `null_timeout`; stripped `#`/`//` code comments via `_strip_code_comments()`; checked safe list-arg `subprocess.run(['...'])` defaults; added fail-closed `_UNVERIFIED_DEFECT_TERMS_RE`; evaluated multi-proposition sentences clause-by-clause (`_CLAUSE_SPLIT_RE` + `_ASSERTION_PREDICATE_RE`) to block piggybacked claims; and downgraded findings containing rejected inline citations.
2. **B1 — Guaranteed SSE Task Cleanup Ownership & Atomic Admission (`concurrency.py`, `agent_service.py`, `main.py`)**:
   - Bounded post-cancel `write_task` drain in `_persist_terminal_fallback()` (`TERMINAL_FALLBACK_WRITE_TIMEOUT=5.0`, `TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT=2.0`) with lingering task registration & preserved `CancelledError` re-raise when cleanup itself is cancelled.
   - Added explicit `RepositoryReadLease` + atomic `AgentAdmissionLease` (`reserve_agent_run_slot`) + lingering task supervisor (`register_lingering_agent_task`, `drain_lingering_agent_tasks` hooked into FastAPI shutdown) so active-run tracking, repository read leases, and admission slots remain held while any cancellation-resistant background SSE task is still executing (`task.done()` callback ownership transfer).
   - Separated internal `_SseClientDisconnected` polling from external `asyncio.CancelledError`/`GeneratorExit`, and prevented Python 3.11 double-cancel `wait_for` detachment via single-cancel `bg_cancel_sent` & `t.cancelling() == 0` guards.
   - Added PostgreSQL integration proof for direct `FOR UPDATE` row-lock contention on `AgentService.delete_run()`, synchronous burst admission caps, all 10 SSE lifecycle scenarios, and end-to-end persisted A4 classifications (`129/129` backend, `14/14` frontend Vitest).
