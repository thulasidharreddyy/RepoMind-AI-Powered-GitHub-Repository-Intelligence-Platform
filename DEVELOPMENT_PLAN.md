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
**Status:** **`PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT`** *(Phase 7 remains `NOT STARTED – AWAITING EXPLICIT USER APPROVAL`; [`docs/15_AI_AGENT_SYSTEM.md`](docs/15_AI_AGENT_SYSTEM.md), [`docs/verification/PHASE6_FINAL_REMEDIATION_2.md`](docs/verification/PHASE6_FINAL_REMEDIATION_2.md))*
**Goal:** Route complex analytical requests to 5 specialized agents.

Key tasks:
- LangGraph StateGraph (`langgraph==1.3.2`): `router -> rag_bypass | (gather_evidence -> (specialist | END) -> [followup_tool -> (specialist | END)] -> (aggregator | END))` (`1` node invocation = `1` logical step `<= max_steps`)
- 5 read-only specialist agents (`repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`)
- Server-scoped DB/ChromaDB toolkit (`search_code`, `list_files`, `get_file_content`, `get_code_structure`) verifying active non-deleting repo state and closing read snapshots via `release_read_snapshot()` cleanly
- Per-specialist evidence provenance isolation (`agent_name`), explicit grounding semantics enforced by PostgreSQL `ck_agent_runs_grounding_invariant` and `normalize_agent_grounding(...)` (`grounded`, `partially_grounded`, `evidence_only`, `ungrounded`, `abstained`), strict `steps_executed <= max_steps` enforcement, and claim-to-evidence Bug/Security validation (`confirmed_defect`, `evidence_supported`, `potential_issue`)
- Shared `AgentState`, loop caps (`max_steps`, `max_tool_calls`, `num_predict`), sequential multi-agent limit (`<= 2`), `agent_max_concurrent_runs=8`, shared Ollama semaphore (`OLLAMA_MAX_CONCURRENT_INFERENCES=1` across Agents & RAG with stream iterator cleanup inside permit), complete-run `AGENT_TIMEOUT_SECONDS=240` deadline across preflight/init/SSE/graph/persistence, atomic `FOR UPDATE` terminal locks (`TerminalTransitionConflictError`), per-repo read leases blocking concurrent deletion (`409 Conflict`), SSE disconnect cancellation, `HTTP 409` active-run delete guard, and public error sanitization
- Execution history & crash recovery persisted in PostgreSQL (`0007_phase6_agent_execution` + `0008_phase6_audit_remediation` + `0009_phase6_final_remediation`: `agent_runs`, `agent_step_logs`, `agent_source_references`)
- Simple Q&A requests bypass specialists directly to Phase 5 `RagService` (`used_rag_bypass=true`)

**Gate Verified (`PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT`):** Live `fastapi/fastapi` (`a11076c`) + `qwen2.5:3b` benchmark achieved **`route_accuracy=1.0` (`7/7`)**, **`bypass_accuracy=1.0` (`7/7`)**, **`0` timeouts** (`AGENT_TIMEOUT_SECONDS=240`), **`citation_acceptance_rate=0.9333` (`28/30`)**, honest grounding breakdown (`1` grounded, `5` partially_grounded, `1` evidence_only), `max_logical_steps_observed=5` (`<= 6`), `max_trace_events_observed=7`, and deterministic empty-repo abstention (`llm_call_count=0`). Full suite: **129/129 backend tests** (`82` unit + `47` integration), **14/14 frontend Vitest tests** (`6` + `8`), **0 ESLint/Vite errors**. See [`PHASE6_AGENT_REPORT.md`](docs/benchmarks/PHASE6_AGENT_REPORT.md).

---

### PHASE 7 — Multi-Repository Comparison
**Status:** **`NOT STARTED – AWAITING EXPLICIT USER APPROVAL`** *(Blocked on independent Phase 6 re-audit)*
**Goal:** Compare two repositories side-by-side using evidence from both codebases.

Key tasks:
- Accept two repository IDs
- Run parallel retrieval against both ChromaDB collections
- Compare: tech stacks, file structures, architecture patterns, code conventions
- Structured JSON comparison output
- Store comparison result in PostgreSQL

**Gate:** Compare `tiangolo/fastapi` with `pallets/flask`. Comparison output must cite files from both repos.

---

### PHASE 8 — Architecture & Dependency Visualization
**Goal:** Generate interactive visual graphs from actual repository data.

Key tasks:
- Extract import relationships from stored code units
- Build directed dependency graph (file → imported module)
- API endpoint returning graph JSON
- React Flow rendering in frontend
- Mermaid diagram generation for architecture descriptions
- Zoom/pan/explore

**Gate:** Visualize import graph for a Python repository. Verify at least 5 actual import relationships are shown.

---

### PHASE 9 — Database & User Management
**Goal:** Complete authentication and strict user data isolation.

Key tasks:
- Alembic migration: all tables (users, repos, jobs, conversations, messages, comparisons, analysis)
- Registration (bcrypt hash), Login (JWT access + refresh tokens)
- Middleware: every protected endpoint validates JWT + repo ownership
- User A cannot access User B's repositories, conversations, or analysis results
- Conversation history CRUD

**Gate:** Create two users. Verify user A cannot fetch user B's repository data via API.

---

### PHASE 10 — Frontend Development
**Goal:** Complete, professional React UI for all 15 pages.

Key tasks:
- 15 pages (Landing, Auth, Dashboard, Repo Overview, Code Explorer, Chat, Visualization, Dependency Explorer, Docs Generator, Security Dashboard, Comparison, Conversation History, Settings)
- Tailwind design system (colors, typography, spacing, dark/light theme)
- API integration with React Query
- Streaming chat interface (server-sent events)
- React Flow diagrams
- Code syntax highlighting (Prism.js)
- Responsive layout, error states, loading states, empty states

**Gate:** Complete user journey from registration → connect repo → ask question → see answer with citations. No broken buttons.

---

### PHASE 11 — Backend API Completion
**Goal:** All endpoints documented, validated, and secured.

Key tasks:
- All endpoints from spec (auth, repos, chat, analysis, comparison)
- Input validation (Pydantic) on every endpoint
- OpenAPI docs auto-generated and accurate
- Rate limiting (slowapi) on auth endpoints
- API documentation review

**Gate:** Swagger UI at `/docs` shows all endpoints. All endpoints return correct status codes for valid and invalid inputs.

---

### PHASE 12 — Testing & QA
**Goal:** Automated test suite. All tests actually executed. No invented results.

Key tasks:
- pytest: 50+ unit tests (validation, parsing, chunking, retrieval, auth)
- pytest: 20+ integration tests (full register → connect → index → query flow)
- Security tests: SSRF attempts, auth bypass, data isolation, path traversal
- Playwright: E2E test of complete 10-step workflow

**Gate:** `pytest` exits 0. E2E test completes without manual intervention. All failures fixed before claiming complete.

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

**Gate:** `docker compose --profile local-ollama up --build -d` starts the local stack, health checks pass, and the app responds at `http://localhost:8080`. **Status:** Configuration and documentation prepared; runtime gate not run yet.

---

### PHASE 14 — CI/CD & Final Production Check
**Goal:** GitHub Actions automation and production readiness sign-off.

Key tasks:
- `.github/workflows/backend-tests.yml`
- `.github/workflows/frontend-build.yml`
- `.github/workflows/docker-build.yml`
- Production readiness checklist
- Final project report
- Interview preparation document

**Gate:** All three workflows pass on a clean push. No secrets in repo. Production checklist signed off.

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
