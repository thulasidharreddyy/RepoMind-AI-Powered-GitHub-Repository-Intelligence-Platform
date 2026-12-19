# RepoMind – Development Plan

> Version: 1.1 | Date: 2026-11-16 | Revised per user approval memo

---

## Approval Amendments (v1.1)

The following changes were requested in the Phase 0 approval memo and are now applied throughout:

| # | Amendment |
|---|-----------|
| 1 | `qwen2.5:3b` is an **initial candidate**, not a finalized model. Benchmark before committing. No fixed response times promised. |
| 2 | `BAAI/bge-small-en-v1.5` is the **baseline** embedding model. Retrieval quality will be measured with real repository questions in Phase 5. |
| 3 | **Redis and Celery deferred.** `FastAPI BackgroundTasks` used until background workers are demonstrably needed. Decision will be documented with evidence. |
| 4 | PostgreSQL pinned to **version 16** (`postgres:16-alpine`). `latest` tag never used for databases. |
| 5 | GitHub URL validation strengthened: scheme whitelist → host whitelist → DNS resolution → private IP block → redirect control. |
| 6 | All tuneable parameters (batch sizes, model names, file limits) stored in `.env`. Zero hard-coded values in application code. |
| 7 | Phase 0 documents verified to exist on disk. Timing discrepancy explained: initial `Get-ChildItem` ran before file writes completed. |

---

## Guiding Principles

1. **Never break working code** — integrate phase-by-phase
2. **Test before moving on** — each phase ends with real verification, not claimed verification
3. **Document as we build** — not retroactively
4. **Hardware-first decisions** — all choices respect 16 GB RAM / no discrete GPU
5. **Free stack only** — no paid APIs at any layer
6. **Honest status reporting** — a module is complete only after implementation + integration + tests pass

---

## Phase-by-Phase Plan

### PHASE 0 — Workspace Inspection & Engineering Plan
**Goal:** Understand the environment before writing application code.
**Output:** README.md, DEVELOPMENT_PLAN.md, TECH_STACK.md, ARCHITECTURE.md, PROJECT_STATUS.md, docs/development/DEVELOPMENT_LOG.md
**Status:** ✅ Complete — documents verified on disk

---

### PHASE 1 — Project Structure & Environment Setup
**Goal:** Create the full folder scaffold, configure virtual environments, install all dependencies, verify backend and frontend start independently.

Key tasks:
- Create backend/ and frontend/ directory trees
- Create Python virtual environment (`backend/venv`)
- Install all Python dependencies (`requirements.txt`)
- Scaffold React + TypeScript + Vite + Tailwind frontend
- Install all npm packages
- Write `.env.example` with every configuration variable
- Write `.gitignore`
- Verify: `uvicorn app.main:app --reload` starts with 200 on `/health`
- Verify: `npm run dev` starts the React app

**Gate:** Backend `/health` returns `{"status": "ok"}`. Frontend renders at localhost:5173. No errors in either.

---

### PHASE 2 — GitHub Repository Integration
**Goal:** Accept a GitHub URL, validate it safely, and retrieve the full file tree and metadata.

Key tasks:
- Async GitHub API client (httpx)
- Strengthened URL validation (see TECH_STACK.md security section)
- Public repository access (no token required)
- Encrypted private repository token storage (Fernet)
- Fetch: metadata, branches, file tree, raw file content
- Rate limit handling (HTTP 429 → exponential backoff)
- Repository record stored in PostgreSQL
- Background indexing job created (FastAPI BackgroundTasks)
- Status endpoint for the frontend to poll

**Gate:** Connect `https://github.com/tiangolo/fastapi`, retrieve its file list, store metadata in DB.

---

### PHASE 3 — Code Intelligence Engine
**Goal:** Parse every source file and extract structured code units (functions, classes, imports).

Key tasks:
- Language detection by file extension
- File filtering (skip .git, node_modules, venv, dist, build, binaries, files >500 KB)
- tree-sitter parsers for: Python, JavaScript, TypeScript, Java, Go, C, C++
- Extract: functions, classes, methods, imports, docstrings
- Preserve: file path, line start, line end, language, source text
- File hash tracking for incremental re-indexing
- Store code units in PostgreSQL

**Gate:** Parse a Python file and a JavaScript file. Extract at least 3 functions from each. Verify stored line numbers are correct.

---

### PHASE 4 — Embeddings & Vector Database
**Goal:** Convert code units into semantic vectors and store in ChromaDB.

Key tasks:
- Load `BAAI/bge-small-en-v1.5` locally (one-time ~120 MB download on CPU)
- Batch embedding generation (batch size = 32, configurable via `.env`, `gc.collect()` between batches)
- Persistent ChromaDB collection per repository (`<CHROMA_COLLECTION_PREFIX><repo_uuid_hex>`) linked cleanly to PostgreSQL `CodeUnit.id`
- Incremental file-level hash tracking (`CodeUnit.embedded_hash == file_hash` and `embedded_model`): unchanged files keep their existing CodeUnit IDs and skip re-embedding completely; modified files re-parse into new CodeUnits (documented performance trade-off vs. per-unit AST hashing).
- Orphan/stale vector removal and crash/partial-failure recovery between PostgreSQL and ChromaDB
- Durable two-phase repository deletion cleanup (`status='deleting'`/`'delete_failed'`, `deletion_requested_at`, startup `recover_pending_deletions`, atomic per-repo lock acquisition) and explicit vector clear (`DELETE /repositories/{repo_id}/embeddings`)
- **Status:** ✅ Complete & Verified (Migrations `0003` + `0004`, real `BAAI/bge-small-en-v1.5` + ChromaDB `1.5.9` + PostgreSQL integration & concurrency recovery verified)

**Gate:** Index a small repository. Confirm chunks are stored. Query a phrase and retrieve the correct file/function.

---

### PHASE 5 / 5.1 — RAG Engine (+ Reliability Hardening)
**Goal:** Answer natural-language questions using retrieved code context. Benchmark models.
**Status:** **`CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS`** *(Independent Audit Verdict: **READY WITH DOCUMENTED LIMITATIONS**, December 7, 2026)* — Final verification baseline: **Backend: `97` passed**, **Frontend: `6` passed**, **Migration: `0006_phase5_1_provenance`**, **Benchmark: code Hit@1 `0.60`, Hit@5 `1.00`, MRR@5 `0.77`** (`23/23` validated citations, aligned `NO_EVIDENCE_SCENARIO` passed), with persisted `included_in_prompt` citation provenance, source-header metadata & body injection sanitization, conservative `Qwen2Tokenizer` + fallback token estimation (`11/12` `diff=0`, `P11` `diff=+7`, `12/12` within `32`-token buffer), and race-safe `RagChatPanel`.

Key tasks:
- Query embedding → ChromaDB similarity search (top-5 chunks, redundant nested-span pruning, unconditional PG `CodeUnit` reconciliation)
- Context construction (model-aligned `Qwen2Tokenizer` + conservative UTF-8/ASCII fallback budget with explicit generation headroom + bounded SQL `LIMIT` history)
- System prompt engineering for grounded code Q&A + untrusted-data security boundary (`<developer>`/nested/ChatML redaction + 4-backtick `<code_context>` + sandwich reminder)
- Ollama streaming response integration (`langchain-ollama==1.2.0` SSE + sync `/ask` + `/retrieve`) & deterministic no-evidence abstention (`llm_call_count=0`, `message_id=null`)
- Source reference validation (prompt-visible-only `[file_path:start_line-end_line]` parsing, `included_in_prompt`, `validated_citations_count`, `rejected_citations`, `cited_in_answer` tagging)
- **LLM & Embedding benchmark:** Code-level + file-level scoring across 10 `fastapi` questions (`code_hit_at_1=0.60`, `code_hit_at_5=1.00`, `file_hit_at_1=1.00`, `44.9 ms` retrieval, `36.25 s` avg generation) + aligned live `NO_EVIDENCE_SCENARIO` (`language="rust"`, `persisted_messages_delta=0`).
- Decided to keep `qwen2.5:3b` and `BAAI/bge-small-en-v1.5` based on empirical evidence ([`docs/benchmarks/PHASE5_BENCHMARK_REPORT.md`](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md)).

**Gate:** ✅ **CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS** *(Audit Date: December 7, 2026)* — `"How does FastAPI handle dependency injection?"` scored `code_hit_at_1=True`, `relevant_code_units_in_top5=5/5`, and `5` exact validated citations (`fastapi/param_functions.py:2391-2514`, `fastapi/param_functions.py:2517-2605`, `fastapi/dependencies/utils.py:668-826`). Documented limitations preserved: two frontend race scenarios lack direct tests; `U+061C` is not covered by the metadata sanitizer; token budgeting is an estimate rather than a hard prompt-plus-completion ceiling; natural-language prompt injection cannot be eliminated completely; single-worker and unauthenticated localhost limitations remain within scope.

---

### PHASE 6 — AI Agent System (LangGraph)
**Status:** **COMPLETE WITH DOCUMENTED ANALYSIS LIMITATIONS.** The final A4 correction covers assignment expressions and loop-target rebinding. Verification passed 149 unit tests and 19 isolated PostgreSQL integration tests. Live Ollama inference was outside that run. [Phase 6 handoff](PHASE6_HANDOFF.md)
**Goal:** Route complex analytical requests to 5 specialized agents.

Key tasks:
- LangGraph StateGraph (`langgraph==1.3.2`): `router -> rag_bypass | (gather_evidence -> (specialist | END) -> [followup_tool -> (specialist | END)] -> (aggregator | END))` (`1` node invocation = `1` logical step `<= max_steps`)
- 5 read-only specialist agents (`repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`)
- Server-scoped DB/ChromaDB toolkit (`search_code`, `list_files`, `get_file_content`, `get_code_structure`) verifying active non-deleting repo state and closing read snapshots via `release_read_snapshot()` cleanly
- Per-specialist evidence provenance isolation (`agent_name`), explicit grounding semantics enforced by PostgreSQL `ck_agent_runs_grounding_invariant` and `normalize_agent_grounding(...)` (`grounded`, `partially_grounded`, `evidence_only`, `ungrounded`, `abstained`), strict `steps_executed <= max_steps` enforcement, and claim-to-evidence Bug/Security validation (`confirmed_defect`, `evidence_supported`, `potential_issue`)
- Shared `AgentState`, loop caps (`max_steps`, `max_tool_calls`, `num_predict`), sequential multi-agent limit (`<= 2`), `agent_max_concurrent_runs=8`, shared Ollama semaphore (`OLLAMA_MAX_CONCURRENT_INFERENCES=1` across Agents & RAG with stream iterator cleanup inside permit), complete-run `AGENT_TIMEOUT_SECONDS=240` deadline across preflight/init/SSE/graph/persistence, atomic `FOR UPDATE` terminal locks (`TerminalTransitionConflictError`), per-repo read leases blocking concurrent deletion (`409 Conflict`), SSE disconnect cancellation, `HTTP 409` active-run delete guard, and public error sanitization
- Execution history & crash recovery persisted in PostgreSQL (`0007_phase6_agent_execution` + `0008_phase6_audit_remediation` + `0009_phase6_final_remediation`: `agent_runs`, `agent_step_logs`, `agent_source_references`)
- Simple Q&A requests bypass specialists directly to Phase 5 `RagService` (`used_rag_bypass=true`)

**Historical Remediation 2 Gate ([`PHASE6_AGENT_REPORT.md`](docs/benchmarks/PHASE6_AGENT_REPORT.md); superseded by Codex Remediations 3–7):** Live `fastapi/fastapi` (`a11076c`) + `qwen2.5:3b` benchmark achieved **`route_accuracy=1.0` (`7/7`)**, **`bypass_accuracy=1.0` (`7/7`)**, **`0` timeouts** (`AGENT_TIMEOUT_SECONDS=240`), **`citation_acceptance_rate=0.9333` (`28/30`)**, honest grounding breakdown (`1` grounded, `5` partially_grounded, `1` evidence_only), `max_logical_steps_observed=5` (`<= 6`), `max_trace_events_observed=7`, and deterministic empty-repo abstention (`llm_call_count=0`). Remediation 2 suite had **129/129 backend tests** (`82` unit + `47` integration). Subsequent evidence is recorded in the [Phase 6 handoff](PHASE6_HANDOFF.md).

---

### PHASE 7 — Multi-Repository Comparison
**Status:** **`COMPLETED (WITH DOCUMENTED NON-BLOCKING LIMITATIONS)`** *(Approved architectural decisions: `ON DELETE SET NULL` snapshot retention + active-comparison `HTTP 409` delete guard, `[A:path:start-end]`/`[B:path:start-end]` two-sided grounding, shared `agent_max_concurrent_runs=8` + `OLLAMA_MAX_CONCURRENT_INFERENCES=1`; migration `0010_phase7_comparison`; isolated PG 16 addendum verified `11/11` in [`PHASE7_FINAL_INDEPENDENT_AUDIT.md`](docs/verification/PHASE7_FINAL_INDEPENDENT_AUDIT.md#L83-L135))*
**Goal:** Compare two repositories side-by-side using evidence from both codebases.

Key tasks:
- Accept two repository IDs
- Run parallel retrieval against both ChromaDB collections
- Compare: tech stacks, file structures, architecture patterns, code conventions
- Structured JSON comparison output
- Store comparison result in PostgreSQL

**Gate:** Compare `tiangolo/fastapi` with `pallets/flask`. Comparison output must cite files from both repos. *(Unit suite `9/9`, isolated PG 16 integration `11/11`, and Vitest `3/3` passed; live Ollama benchmark against cloned `tiangolo/fastapi` and `pallets/flask` deferred/non-blocking per Phase 7 completion approval.)*

---

### PHASE 8 — Architecture & Dependency Visualization
**Status:** **`COMPLETED — WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** *(Approved after targeted remediation; [`docs/17_ARCHITECTURE_VISUALIZATION.md`](docs/17_ARCHITECTURE_VISUALIZATION.md))*
**Goal:** Generate interactive visual graphs from actual repository data.

Key tasks:
- Extract import relationships from stored code units
- Build directed dependency graph (file → imported module)
- API endpoint returning graph JSON (`GET /api/v1/repositories/{repo_id}/dependency-graph`)
- React Flow rendering in frontend (`@xyflow/react`, `DependencyGraphPanel.tsx`)
- Mermaid diagram generation for architecture descriptions (`mermaid_generator.py` + `MermaidDiagramView.tsx`)
- Zoom/pan/explore, node inspection, incoming/outgoing links, and navigation back to repository

**Historical implementation verification:** Python repository with >= 5 real import relationships verified via Tree-sitter in isolated PG 16 integration (`test_phase8_architecture_integration.py` + deletion regressions: `8/8` passed), `208/208` backend unit tests (incl. `7/7` Phase 8), `20/20` Vitest tests (incl. `3/3` `DependencyGraphPanel.test.tsx`), `0` ESLint errors/warnings, and clean Vite production build.

---

### PHASE 9 — Database & User Management
**Status:** **READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS.** The project owner confirmed the independent approval. [Phase 9 auth and ownership](docs/18_USER_MANAGEMENT_AND_AUTH.md)
**Goal:** Complete authentication and strict user data isolation.

Key tasks:
- Alembic migration: `users` table + nullable `user_id` ownership FKs (`repositories`, `conversations`, `agent_runs`, `comparisons`) and user-scoped `(user_id, full_name)` uniqueness preserving existing records (`0011_phase9_users`)
- Registration (direct `bcrypt` hash, `409` duplicate check), Login (`30m` JWT access + `7d` refresh tokens w/ constant-time dummy verification), Refresh & `/auth/me`
- Middleware/dependency: every protected endpoint validates JWT (`Depends(get_current_user)`) + repository/resource ownership inside backend services (returning `404` before `409` checks)
- User A cannot access User B's repositories, files, code units, embeddings, dependency graphs, conversations, agent runs, or comparisons, while allowing independent connections to the same upstream GitHub repository URL
- Minimal Phase 9 frontend authentication UI (`AuthPanel`, `authStorage`, single-flight `authFetch` across all workspace panels)

**Historical implementation verification:** Verified via `test_phase9_auth_unit.py` (`6/6`), full backend unit suite (`217/217` passed), isolated PostgreSQL 16 integration suites (`45/45` passed across 10 suites incl. `test_phase9_auth_and_isolation_integration.py` `3/3`, `0011` downgrade/upgrade legacy preservation, and full User A vs User B cross-user IDOR isolation), `alembic check` clean at `0011_phase9_users`, and frontend Vitest (`23/23` incl. `3/3` `AuthPanel.test.tsx`), ESLint (`0` errors), and Vite build.

---

### PHASE 10 — Frontend Development
**Status:** **M1–M8 COMPLETE.** The routed workspace and shared frontend architecture are implemented. [Phase 10 implementation record](docs/PHASE10_IMPLEMENTATION_PLAN.md)
**Goal:** Complete, professional React UI for all 15 pages.

Key tasks:
- 15 planned page purposes, including separate Login and Registration and a dedicated Connect Repository page. A dedicated Agent Workflows route and a transitional All Tools workspace are also available.
- Tailwind design system (colors, typography, spacing, dark/light theme)
- API integration with React Query
- Streaming chat interface (server-sent events)
- React Flow diagrams
- Code syntax highlighting (Prism.js)
- Responsive layout, error states, loading states, empty states

**M8 verification:** 57 frontend tests, ESLint, TypeScript and production build passed. Fixture-backed browser checks covered route layout, themes, citation navigation and cross-tab isolation. Full authenticated live acceptance from registration through ingestion, embeddings, chat and citations remains pending. The M8 live checks covered health and unauthenticated rejection.

---

### PHASE 11 — Backend API Completion

**Status:** ✅ **COMPLETE — VERIFIED (WITH DOCUMENTED SINGLE-WORKER DEPLOYMENT LIMITATIONS)** (`2026-12-17`). [API Reference & Security](docs/api/API_REFERENCE_AND_SECURITY.md)
**Goal:** All endpoints documented, validated, and secured.

Key tasks:
- Rate limiting (`slowapi==0.1.9` + `limits==5.8.0` `MovingWindowRateLimiter` on `MemoryStorage`, serialized via per-loop `asyncio.Lock` testing every bucket before hitting any) across pre-body-parse `/auth/register`, `/auth/login` (per-IP + SHA-256 normalized email, with IP-scoped fallback `RATE_LIMIT_AUTH_MALFORMED_LOGIN=5/minute` on malformed/invalid/oversized payloads and `HTTP 413` above `64 KiB`), `/auth/refresh`, `/health`, and user-scoped read/write quotas with `429`, `Retry-After`, and `X-RateLimit-*` headers (including unbuffered raw-ASGI `RateLimitHeaderMiddleware` on SSE streams)
- Trusted-proxy IP policy (`RATE_LIMIT_TRUST_PROXY_HEADERS=false` default; `RATE_LIMIT_TRUSTED_PROXIES` right-to-left parsing stopping immediately on unparseable/corrupt hops to block `X-Forwarded-For` spoofing)
- Uniform `ErrorResponse` (`detail` + `error_code`), `422` validation `input` scrubbing (preventing credential/PAT echoes), sanitized JSON `500` responses, and URL/Bearer/PAT redaction
- Public `/api/v1/health` operational detail/config redaction (`EXPOSE_DETAILED_HEALTH=false` default), authenticated `/api/v1/health/details`, liveness `/api/v1/health/ping`, and production OpenAPI/Swagger/ReDoc gating (`EXPOSE_API_DOCS`)
- Tightened Pydantic bounds (`RepositoryConnectRequest`, `files/{file_path:path}` traversal guard after `404` ownership check, `code-units` query bounds, `AgentRunDetailResponse` validator signature) and OpenAPI `text/event-stream` + error schema documentation

**Gate:** **236/236** backend unit tests and **64/64** isolated PostgreSQL 16.16 integration tests (`127.0.0.1:55432/repomind_test`, `alembic current`/`check` clean at `0011_phase9_users`) passed after final two-stage login admission & timeout remediation edits ([verification log](docs/verification/PHASE11_REMEDIATION_VERIFICATION.md)). Swagger UI (`/api/docs`) documents all routes and SSE streams in dev/test and hides automatically in `ENVIRONMENT=production`. **Phase 12: CLOSED — READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS** *(fourth independent Workspace audit verdict recorded via project-owner reconciliation; standalone 4th-audit report file is not archived in the repository; Phase 12 verification evidence and root handoff live in [`docs/verification/PHASE12_QA_VERIFICATION.md`](docs/verification/PHASE12_QA_VERIFICATION.md) and root [`PHASE12_HANDOFF.md`](PHASE12_HANDOFF.md)).*

---

### PHASE 12 — Testing & QA
**Status:** ✅ **CLOSED — READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS** *(Fourth independent Workspace audit verdict recorded via project owner reconciliation; standalone 4th-audit report file not stored in repo; Round 3 evidence in [`docs/verification/PHASE12_QA_VERIFICATION.md`](docs/verification/PHASE12_QA_VERIFICATION.md) & root [`PHASE12_HANDOFF.md`](PHASE12_HANDOFF.md)).*
**Goal:** Automated test suite. All tests actually executed. No invented results.

Key tasks:
- pytest: 244 unit tests across validation, parsing, chunking, retrieval, agents, comparison, architecture, rate limits, auth, HTTPX + Git CLI (`PinnedGitConnectProxy`, `GIT_SSL_NO_VERIFY`-immune direct subprocess env) DNS connection pinning + wrong-SAN TLS verification, full 32-route auth + wrong-audience coverage, and live `verify_live_test_database_identity` / `prepare_isolated_e2e_database` `pg_catalog.pg_roles` privilege guards (`test_phase12_security_qa_unit.py`)
- pytest: 68 integration tests on isolated PostgreSQL 16 (`repomind_test`), including `test_phase12_e2e_and_security_qa_integration.py` (full lifecycle + penetration checks + live REST-to-Git pinned-proxy fallback + committed-batch non-`GitCloneError` & post-fallback rollback preserving unrelated repositories)
- Playwright: Automated 10-step real-stack browser E2E test (`frontend/e2e/phase12-e2e.spec.ts`) with run-owned Docker container ID lifecycle, exclusive run/state/teardown locks, authoritative OS-bound loopback ports (no check-then-release probing), and isolated FastAPI harness (`backend/scripts/phase12_e2e_server.py`)

**Gate:** **37/37** focused SSRF/Git/DB unit tests (`10.44s`), **244/244** backend unit tests (`23.29s`), live PG 16 role privilege rejection (`LIVE_PG_PRIV_CHECK_OK=True`), **19/19** focused repository/rollback PG tests (`30.21s`), **68/68** isolated PostgreSQL 16 integration tests (`140.36s`, `alembic current`/`check` clean at `0011_phase9_users`), plus Round 2 frontend baseline (**57/57** Vitest + **6/6** Docker lifecycle tests, ESLint `0` errors, Vite/TS build `18.90s`, and **1/1** Playwright E2E `32.9s` w/ sentinel survival). Formally closed following the fourth independent Workspace audit (`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`; re-verified during Phase 14).

---

### PHASE 13 — Docker & Deployment
**Goal:** A documented local Compose workflow and deployment configuration suitable for a private single-server host.

Key tasks:
- Backend Dockerfile (multi-stage)
- Frontend Dockerfile (Nginx static)
- `docker-compose.yml`: backend, frontend/Nginx, PostgreSQL 16, optional private Ollama
- Persistent volumes for PostgreSQL, ChromaDB, embeddings, and optional Ollama model files
- Health checks, migration-on-start, non-root backend, and stdout log rotation
- Local `.env.example` and production environment example
- Deployment guide for servers, managed platforms, storage, models, domains, HTTPS, and logs

**Gate:** `docker compose --profile local-ollama up --build -d` starts the local stack, health checks pass, and the app responds at `http://localhost:8080`. **Status:** Complete and independently approved as **`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** (`2026-12-19`, including post-audit `OLLAMA_BASE_URL` remediation; see [`docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md`](docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md)).

---

### PHASE 14 — CI/CD & Final Production Check
**Goal:** GitHub Actions automation and production readiness sign-off.

Key tasks:
- `.github/workflows/backend-tests.yml`
- `.github/workflows/frontend-build.yml`
- `.github/workflows/docker-build.yml`
- Production readiness checklist and report ([`docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md`](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md))
- Optional standalone `18_INTERVIEW_PREPARATION.md` omitted outside readiness scope

**Gate:** Workflows created and validated locally (`test_phase14_ci_and_release_hygiene.py`), zero secrets tracked in Git, and local verification suites (**250** unit, **68** isolated PG 16 integration, **57** Vitest + **6** lifecycle, ESLint, `tsc`, build, **1/1** Playwright E2E, Compose/Docker builds, live `qwen2.5:3b` probe) passed (`2026-12-19`). Independent Workspace audit verdict: **`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** (`2026-12-19`). Handover limitations: workflows have not yet executed on GitHub-hosted runners (remote execution remains unverified until pushed); Phase 12 fourth-audit approval is recorded from project owner reconciliation without a separate 4th-audit file archived in the repo.

---

## Technical Risk Register (Revised)

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|-----------|
| `qwen2.5:3b` quality insufficient | Medium | High | Benchmark in Phase 5. Fallback: `qwen2.5:7b` or `gemma2:2b`. Document evidence. |
| CPU inference too slow for usable UX | High | Medium | Streaming output shows progress. No fixed latency promises. |
| `bge-small-en-v1.5` retrieval quality low | Low | High | Benchmark in Phase 5. Fallback: `bge-base-en-v1.5`. Document scores. |
| ChromaDB memory pressure on large repos | Medium | Medium | Batch size 32, sequential processing, 500 KB file limit |
| GitHub API rate limits | Medium | Medium | Backoff + authenticated tokens. Cache metadata. |
| Large repository handling | High | Medium | 500 KB file limit, 5000 file cap, both configurable |
| tree-sitter Windows compatibility | Low | Medium | Tested in Phase 3. Fallback to regex parser if failures occur. |
| Docker Desktop not running | Low | Low | Document startup requirement. `docker compose` will show clear error. |
| RAM exhaustion during batch indexing | Medium | High | Batch processing + explicit `gc.collect()` between batches |
| Background tasks blocking request threads | Medium | Medium | FastAPI `BackgroundTasks` adequate for Phase 1–5. If blocking observed, Redis/Celery introduced. |

---

## Deferred Components (Will Add If Needed)

| Component | Deferred Until | Trigger |
|-----------|---------------|---------|
| Redis | Phase 6+ | Concurrent indexing jobs demonstrably block requests |
| Celery | Phase 6+ | Redis introduced and queue needed |
| Reranking (cross-encoder) | Phase 5 evaluation | Only if retrieval quality insufficient without it |
| WebSocket streaming | Phase 10 | Evaluate whether SSE is sufficient first |

---

## Phase Approval Gate

**No phase begins without explicit user approval.**

Each phase ends with:
1. Summary of what was built
2. Evidence of tests passing (actual output, not claims)
3. Updated PROJECT_STATUS.md
4. Updated DEVELOPMENT_LOG.md
5. Request for approval to proceed to next phase
