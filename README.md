# RepoMind — Intelligent Codebase Assistant

> A local-first, privacy-conscious GitHub repository intelligence platform built with **FastAPI**, **PostgreSQL 16**, **Tree-sitter**, **CPU Sentence Transformers**, **ChromaDB**, **LangGraph**, **Ollama (`qwen2.5:3b`)**, and **React / TypeScript**.

> [!NOTE]
> Designed for **100% free and open-source execution** without paid AI APIs. Repository source code is analyzed strictly as plain text (never imported or executed) and isolated per authenticated user. Recommended deployment is a local developer workstation or a private single-host server behind a TLS reverse proxy ([`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)).

---

## Table of Contents

1. [Problem Statement & Objectives](#problem-statement--objectives)
2. [Implemented Features](#implemented-features)
3. [System Architecture](#system-architecture)
4. [Technology Stack](#technology-stack)
5. [Backend Architecture](#backend-architecture)
6. [Repository Ingestion Workflow](#repository-ingestion-workflow)
7. [RAG Pipeline & Citation Grounding](#rag-pipeline--citation-grounding)
8. [LLM Integration (Ollama & Qwen)](#llm-integration-ollama--qwen)
9. [PostgreSQL & ChromaDB Responsibilities](#postgresql--chromadb-responsibilities)
10. [Authentication & Security Controls](#authentication--security-controls)
11. [Frontend Architecture](#frontend-architecture)
12. [Docker Deployment Architecture](#docker-deployment-architecture)
13. [CI/CD Workflows](#cicd-workflows)
14. [Getting Started (Docker Compose)](#getting-started-docker-compose)
15. [Environment Configuration](#environment-configuration)
16. [Application Access & API Documentation](#application-access--api-documentation)
17. [Testing & Verification](#testing--verification)
18. [Known Limitations & Future Improvements](#known-limitations--future-improvements)
19. [Documentation Index & License](#documentation-index--license)

---

## Problem Statement & Objectives

Understanding an unfamiliar software repository requires switching constantly between directory trees, import statements, symbol definitions, and issue/security checks. Sending proprietary or private repositories to third-party hosted LLM APIs adds cost, privacy exposure, and unverified answers with fabricated file paths or line numbers.

**Project objectives:**
- Analyze public and authorized private GitHub repositories locally with zero paid AI APIs.
- Extract structural symbols and imports safely using AST parsing (**never executing target repository code**).
- Ground Q&A answers, specialist analysis findings, and cross-repository comparisons strictly in prompt-visible `file_path:start-end` source spans, abstaining cleanly when retrieved evidence is absent.
- Protect network boundaries, user accounts, stored tokens, and database state through layered SSRF/DNS-pinning, per-user ownership isolation, rate limiting, and schema-enforced database invariants.

---

## Implemented Features

| Capability | Status | Details in Current Implementation |
|---|---|---|
| **GitHub Ingestion & Checkout Defense** | Implemented | REST API tree/blob ingestion (with subtree truncation BFS and bounded `429`/`403` backoff) over DNS-pinned `SSRFPinnedHTTPTransport`, plus locked-down Git CLI fallback routed through loopback `PinnedGitConnectProxy`, `GIT_SSL_NO_VERIFY`-immune subprocess environment, and RAII kernel-handle checkout (`safe_checkout.py`). |
| **Tree-sitter Code Intelligence** | Implemented | Extracts functions, classes, methods, imports, and docstrings across **7 languages** (`Python`, `JavaScript`, `TypeScript/TSX`, `Java`, `Go`, `C`, `C++`) with centralized ignore/size filtering (`500 KB` file cap, `5,000` files max) and SHA-256 hash tracking. |
| **Local Embeddings & Vector Store** | Implemented | CPU `BAAI/bge-small-en-v1.5` (`384`-d normalized vectors) indexed into persistent per-repository ChromaDB collections (`repomind_repo_<hex>`) with incremental upserts and durable two-phase deletion recovery (`deleting` / `delete_failed`). |
| **RAG Chat Engine & Provenance** | Implemented | Repository-scoped semantic retrieval validated against PostgreSQL `CodeUnit` records, Qwen-aligned prompt token budgeting (`ModelTokenCounter`), bidi/delimiter sanitization, SSE streaming, deterministic empty-evidence abstention, and persisted `included_in_prompt` + exact citation validation. |
| **LangGraph Multi-Specialist Agents** | Implemented | Deterministic + bounded LLM intent router (`general_rag` bypasses to Phase 5; specialist routes `repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`), read-only `AgentToolkit`, `<= 6` logical steps, sequential `<= 2` specialists, per-specialist citation attribution, AST-based claim verification, and crash recovery. |
| **Multi-Repository Comparison** | Implemented | Side-by-side repository comparison using parallel PostgreSQL structural metrics, balanced 50/50 prompt context, `[A:path:start-end]` / `[B:path:start-end]` citations, two-sided grounding constraints (`ck_comparisons_grounding_invariant`), and `ON DELETE SET NULL` history retention. |
| **Architecture & Dependency Graphs** | Implemented | Language import extraction (Python, JS/TS, Java w/ wildcard support, Go `go.mod`, C/C++ includes), iterative Tarjan strongly-connected-component cycle classification, interactive `@xyflow/react` dependency graph, and strict XSS-sanitized Mermaid diagrams. |
| **Auth, Ownership & API Hardening** | Implemented | Bcrypt (`work_factor=12`) password hashing, HS256 JWTs (`30m` access, `7d` refresh, `aud`/`token_type` checks), Fernet-encrypted PATs, per-user IDOR `404`-before-`409` isolation, two-stage login admission & moving-window `slowapi` rate limits, `422` secret scrubbing, redacted `/health`, and production OpenAPI gating. |
| **Routed React Workspace** | Implemented | React 18 SPA with protected React Router layout, user/session-scoped TanStack Query cache, cross-tab/refresh race isolation (`authFetch`/`authStorage`), source explorer, chat, specialist workflows, architecture viewer, comparison view, settings, and reduced-motion accessibility. |
| **Docker & GitHub Actions CI** | Implemented *(CI remote runs unexecuted)* | Multi-stage backend (`uid=10001`) and Nginx frontend builds, isolated `edge`/`data` Compose networking, persistent named volumes, optional `--profile local-ollama`, and three GitHub Actions workflows (validated locally; not yet run on GitHub-hosted runners). |

---

## System Architecture

```mermaid
flowchart TD
    Browser["User Browser (React 18, TypeScript, Vite)"] -->|HTTP / SSE /api/*| Nginx["Frontend Container (Nginx Reverse Proxy :8080)"]
    Nginx -->|/* static SPA| Assets["Compiled Vite Bundle (dist/)"]
    Nginx -->|/api/* unbuffered proxy| FastAPI["Backend Container (FastAPI + Uvicorn --workers 1 :8000)"]

    subgraph Services["Backend Application Services"]
        Auth["Auth, Ownership & Rate Limits (JWT / bcrypt / slowapi)"]
        Ingest["GitHub Ingestion & Fallback (HTTPX + PinnedGitConnectProxy)"]
        AST["Code Intelligence (Tree-sitter 7 Languages)"]
        Embed["Embeddings Sync (BAAI/bge-small-en-v1.5 CPU)"]
        RAG["RagService & Prompt Budgeter (ModelTokenCounter)"]
        Agents["LangGraph AgentService (5 Specialists + Aggregator)"]
        Compare["ComparisonService ([A:] / [B:] Grounded)"]
        Arch["DependencyGraphService (Tarjan Cycles + Mermaid)"]
    end

    FastAPI --> Services
    Services -->|SQLAlchemy Async / Alembic| PG[("PostgreSQL 16 (data network)")]
    Services -->|Persistent Collections| Chroma[("ChromaDB Persistent Store")]
    RAG -->|Shared 1-permit Semaphore| Ollama["Ollama Server (qwen2.5:3b, private data network)"]
    Agents -->|Shared 1-permit Semaphore| Ollama
    Compare -->|Shared 1-permit Semaphore| Ollama
    Ingest -->|SSRF DNS-Pinned HTTPS| GitHub["GitHub REST / Git HTTPS"]
```

For full component diagrams and database relationships, see [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## Technology Stack

| Layer | Technologies & Pinned Versions |
|---|---|
| **Backend API** | Python `3.11`, FastAPI `0.115.5`, Uvicorn `0.32.1` (`--workers 1`), Pydantic `2.10.1`, `pydantic-settings 2.6.1`, `structlog 24.4.0` |
| **Database & Migrations** | PostgreSQL `16` (`postgres:16-alpine`), SQLAlchemy `2.0.36` (asyncpg `0.30.0`), Alembic `1.14.0` (`psycopg2-binary 2.9.10`), `11` revisions (`0001`–`0011`) |
| **Security & Rate Limiting** | `bcrypt` (via `passlib`), `python-jose[cryptography] 3.3.0`, `cryptography 43.0.3` (Fernet), `slowapi 0.1.9` + `limits 5.8.0` |
| **Code Intelligence** | `tree-sitter 0.25.2` + official grammars for Python, JavaScript, TypeScript/TSX, Java, Go, C, C++ |
| **Embeddings & Vectors** | CPU `torch 2.10.0+cpu`, `sentence-transformers 6.3.0` (`BAAI/bge-small-en-v1.5`), `chromadb 1.5.9`, `numpy 2.4.6` |
| **LLM, RAG & Agents** | Ollama (`qwen2.5:3b`), `langchain-core 1.9.2`, `langchain-ollama 1.2.0`, `langchain-chroma 1.2.0`, `ollama 0.6.5`, `langgraph 1.3.2` |
| **Frontend** | React `18.3.1`, TypeScript `~5.6.2`, Vite `5.4.10`, Tailwind CSS `3.4.17`, React Router `6.30.6`, TanStack Query `5.107.1`, Zustand `5.1.0`, `@xyflow/react 12.12.1`, `mermaid 12.4.1`, `prismjs 1.30.0`, `motion 15.0.2` |
| **Testing & CI** | `pytest 8.3.4`, `pytest-asyncio 0.24.0`, `vitest 2.1.9`, Playwright `1.66.0`, ESLint `9.13.0`, Docker Compose v2, GitHub Actions |

Detailed version rationale lives in [`TECH_STACK.md`](TECH_STACK.md), [`backend/requirements.txt`](backend/requirements.txt), and [`frontend/package.json`](frontend/package.json).

---

## Backend Architecture

Organized cleanly inside [`backend/app/`](backend/app):

- **API Routers ([`api/v1/endpoints/`](backend/app/api/v1/endpoints)):** Separate routers mounted under `/api/v1` in [`router.py`](backend/app/api/v1/router.py) for `health`, `auth`, `repositories`, `architecture` (`/repositories/{repo_id}/dependency-graph`), `chat`, `agents`, and `comparisons`.
- **Middleware & App Lifecycle ([`main.py`](backend/app/main.py)):** Configures CORS headers, installs raw-ASGI `RateLimitHeaderMiddleware` (two-stage pre-body login IP admission, bounded `LOGIN_BODY_READ_TIMEOUT_SECONDS=10.0`, explicit `http.disconnect` abort, and SSE-safe header injection without buffering), uniform `ErrorResponse` handlers with `422` secret scrubbing, and lifespan startup/shutdown hooks that recover interrupted ingestions, agent runs, comparisons, and pending repository deletions.
- **Services ([`services/`](backend/app/services)):** Domain orchestration (`auth_service.py`, `repository_service.py`, `code_intelligence_service.py`, `embedding_pipeline_service.py`, `rag_service.py`, `agent_service.py`, `comparison_service.py`, `dependency_graph_service.py`) coordinated via process-local per-repo locks, read leases, and inference semaphores in [`concurrency.py`](backend/app/services/concurrency.py).

---

## Repository Ingestion Workflow

```mermaid
flowchart LR
    URL["GitHub Repo URL (+ optional PAT)"] --> Validate["URLValidator (https, github.com only, DNS resolution)"]
    Validate --> PinHTTP["GitHubClient (SSRFPinnedHTTPTransport / No-Redirect Bypass)"]
    PinHTTP -->|REST Trees & Blobs| Filter["FileFilter (skip secrets, binaries, >500 KB, >5000 files)"]
    PinHTTP -->|Fallback on truncated / large trees| GitFallback["GitService (PinnedGitConnectProxy + stripped GIT_SSL_* env)"]
    GitFallback --> SafeCheckout["safe_checkout.py (no symlinks/reparse, handle-pinned reads)"]
    SafeCheckout --> Filter
    Filter --> Hash["SHA-256 Content Hashing & RepositoryFile Persistence"]
    Hash --> Parse["Tree-sitter 7-Language Parser -> CodeUnit Rows"]
    Parse --> Embed["Separate Indexing Step: BGE-small-en-v1.5 -> ChromaDB"]
```

- **Partial-failure safety:** Both REST blob failures and Git fallback errors (including mid-batch non-`GitCloneError` exceptions via `_cleanup_failed_git_fallback_state`) roll back partial `RepositoryFile` rows and counters cleanly without impacting unrelated repositories.
- **Concurrency protection:** Repository ingestion, analysis, embedding sync, and deletion acquire atomic per-repository locks in `concurrency.py`, returning `HTTP 409 Conflict` when a competing mutation is active.

---

## RAG Pipeline & Citation Grounding

Implemented in [`backend/app/rag/`](backend/app/rag) and [`rag_service.py`](backend/app/services/rag_service.py):

1. **Retrieval & PostgreSQL Verification:** `CodeRetriever` embeds the question via `BAAI/bge-small-en-v1.5`, queries only the repository's ChromaDB collection, deduplicates overlapping/nested spans, and verifies candidates against PostgreSQL `CodeUnit` rows (`rag_top_k=5`).
2. **Deterministic No-Evidence Abstention:** Empty retrieval triggers an immediate structured abstention without calling Ollama.
3. **Untrusted Source Isolation & Prompt Budgeting:** [`prompts.py`](backend/app/rag/prompts.py) and [`tokenizer.py`](backend/app/rag/tokenizer.py) strip invisible bidi/control characters, escape prompt-injection delimiters/fence markers inside code and file headers (`sanitize_untrusted_metadata`), and fit bounded context within `OLLAMA_NUM_CTX` (`4096`) using a cached Qwen tokenizer estimate or conservative character fallback with a safety margin.
4. **Prompt-Visible Citation Provenance:** Both REST and SSE paths validate citations strictly against chunks **actually included in the model prompt** (`included_in_prompt`, persisted via migration `0006_phase5_1_provenance`). Fabricated paths or out-of-span line numbers are rejected.

For LangGraph workflows (`repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`), [`aggregator.py`](backend/app/agents/aggregator.py) validates citations per originating specialist (`agent_name`), [`specialists.py`](backend/app/agents/specialists.py) applies Tree-sitter/AST-backed evidence validation (never promoting unsupported claims to `confirmed_defect`), and PostgreSQL enforces `ck_agent_runs_grounding_invariant`.

---

## LLM Integration (Ollama & Qwen)

- **Wrapper & Limits ([`llm_client.py`](backend/app/rag/llm_client.py)):** `OllamaLlmClient` wraps `langchain_ollama.ChatOllama` with environment-configured `OLLAMA_BASE_URL`, `OLLAMA_MODEL` (`qwen2.5:3b`), `OLLAMA_TIMEOUT`, `OLLAMA_NUM_CTX` (`4096`), and `OLLAMA_MAX_CONCURRENT_INFERENCES=1`.
- **Modular Placement:** RepoMind keeps Ollama decoupled so it can run in the optional `local-ollama` Compose profile container, natively on the host (`host.docker.internal:11434`), or on a separate GPU/CPU VM over private networking/VPN.
- **Performance Expectation:** On CPU-only 16 GB RAM hosts, `qwen2.5:3b` (`~1.9 GB`) yields typical RAG responses in ~10–35s and multi-specialist agent runs in ~35–125s (`AGENT_TIMEOUT_SECONDS=240`).

---

## PostgreSQL & ChromaDB Responsibilities

| Store | Schema / Collections | Ownership & Recovery Semantics |
|---|---|---|
| **PostgreSQL 16** | `users`, `repositories`, `repository_files`, `code_units`, `conversations`, `messages`, `source_references`, `agent_runs`, `agent_step_logs`, `agent_source_references`, `comparisons`, `comparison_source_references` ([11 Alembic migrations](backend/alembic/versions)) | Holds relational identity, user ownership (`user_id`), encrypted PATs, full source text, AST symbol spans, citations, grounded status check constraints (`ck_agent_runs_grounding_invariant`, `ck_comparisons_grounding_invariant`), and historical comparison snapshots (`ON DELETE SET NULL`). |
| **ChromaDB** | Persistent disk store (`CHROMA_PERSIST_DIR`), one cosine collection per repo (`repomind_repo_<uuid hex>`) | Stores normalized 384-d embeddings linked by `code_unit_id` and `content_hash`. PostgreSQL `deletion_requested_at` (`0004_phase4_deletion_recovery`) records deletion intent before Chroma collection removal so failed vector cleanups retry idempotently at startup or request time. |

---

## Authentication & Security Controls

- **Password & Token Security ([`security/auth.py`](backend/app/security/auth.py), [`security/encryption.py`](backend/app/security/encryption.py)):** Bcrypt hashes (`8–72` UTF-8 bytes, constant-time dummy verification), HS256 JWTs (`iss="repomind"`, `30`-minute access tokens, `7`-day refresh tokens, `aud` & active-user checks), and Fernet encryption for stored GitHub PATs.
- **Per-User Data Isolation:** Every protected repository, file, code explorer, RAG conversation, agent run, dependency graph, and comparison endpoint enforces `current_user.id` ownership, returning `404` before revealing `409` or `400` resource-state details on unowned IDs.
- **Outbound SSRF & Git Fallback Isolation ([`security/url_validator.py`](backend/app/security/url_validator.py), [`github/`](backend/app/github)):** Strict HTTPS + `github.com` host allowlists, private/loopback/link-local/metadata IP blocking (IPv4 & IPv6-mapped), single-lookup IP connection pinning on HTTPX and Git `CONNECT` tunnels, manual 3xx redirect validation, symlink/junction/reparse-point rejection, and `GIT_SSL_NO_VERIFY` stripping.
- **API Edge & Diagram Safety ([`security/rate_limit.py`](backend/app/security/rate_limit.py), [`mermaidSanitizer.ts`](frontend/src/utils/mermaidSanitizer.ts)):** Concurrency-safe moving-window rate limits with IP + hashed-email login buckets, trusted-proxy XFF verification (`RATE_LIMIT_TRUST_PROXY_HEADERS=false` default), Nginx security headers (`X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `server_tokens off`), Mermaid `securityLevel: 'strict'`, and XML DOM SVG sanitization.

---

## Frontend Architecture

Located in [`frontend/src/`](frontend/src):

- **Routing & Protected Views ([`App.tsx`](frontend/src/App.tsx)):** Public routes (`/`, `/login`, `/register`) sit cleanly outside server-verified private routes (`/dashboard`, `/repositories/new`, `/repositories/:repoId`, `/repositories/:repoId/code`, `/repositories/:repoId/chat`, `/repositories/:repoId/agents`, `/repositories/:repoId/docs`, `/repositories/:repoId/security`, `/repositories/:repoId/visualization`, `/repositories/:repoId/dependencies`, `/history`, `/compare`, `/settings`).
- **Session Isolation (`useSession`, `authStorage.ts`, `authFetch.ts`):** `Scope` keys React Query (`QueryClient`) to the active session identity (`identityKey(session)`), invalidates delayed refreshes across sign-out/user switches, and reconciles cross-tab `localStorage` identity before attaching Bearer tokens.
- **Interactive Modules:** Lazy-loaded code explorer (PrismJS), SSE RAG chat (`RagChatPanel.tsx`), LangGraph specialist console (`AgentWorkflowPanel.tsx`), multi-repository diff/citation panel (`ComparisonPanel.tsx`), React Flow graph explorer + strict Mermaid renderer (`DependencyGraphPanel.tsx`, `MermaidDiagramView.tsx`), theme switcher, and reduced-motion preferences.

---

## Docker Deployment Architecture

Configured in [`docker-compose.yml`](docker-compose.yml), [`backend/Dockerfile`](backend/Dockerfile), [`frontend/Dockerfile`](frontend/Dockerfile), and [`frontend/nginx.conf`](frontend/nginx.conf):

- **Multi-stage Builds:** Node 20 Alpine builds static assets into `nginx:alpine` (unbuffered `/api/` SSE proxy + security headers on both SPA and `/assets/`); Python 3.11 builds wheels in a builder stage and copies into a minimal non-root (`uid=10001` `repomind`) runtime image with `git`, `libpq5`, CPU PyTorch, `alembic upgrade head` entrypoint, and dynamic `PORT`/`BACKEND_PORT` `HEALTHCHECK`.
- **Network & Port Isolation:** Host ports bind strictly to `127.0.0.1` (`8080` Nginx frontend, `8000` FastAPI backend, `5432` PostgreSQL 16). PostgreSQL and optional `ollama` (`--profile local-ollama`) reside on the isolated `repomind_data` network with **no host port exposed on `ollama`**.
- **Named Persistent Volumes:** `repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache` (`EMBEDDING_CACHE_DIR` + `HF_HOME`), and `repomind_ollama_data`.

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for single-VM Compose + TLS Nginx setup and managed hosting guidance.

---

## CI/CD Workflows

Three least-privilege (`permissions: contents: read`, `push: false`) workflows are configured under [`.github/workflows/`](.github/workflows):

| Workflow | Trigger & Scope | Checks Automated |
|---|---|---|
| [`backend-tests.yml`](.github/workflows/backend-tests.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Installs `requirements.txt` w/ CPU PyTorch, runs `pytest -v -p no:cacheprovider tests/unit` w/ masked ephemeral env (`unit-tests`), and runs `alembic upgrade head`/`current`/`check` + `pytest -v -p no:cacheprovider tests/integration` against an isolated `postgres:16-alpine` service container with non-superuser `repomind_test_role` (`integration-tests`). Uploads JUnit XML summaries. |
| [`frontend-build.yml`](.github/workflows/frontend-build.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Enforces `frontend/package-lock.json` via `npm ci --no-audit --no-fund`, runs `npm test` (Vitest + Node Docker lifecycle tests), `npm run lint`, `npx tsc -b --noEmit`, `npm run build`, and uploads `frontend/dist`. |
| [`docker-build.yml`](.github/workflows/docker-build.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Validates local `--profile local-ollama` and `deploy/.env.production.example` Compose rendering (confirming `OLLAMA_BASE_URL` passthrough & loopback port rules), builds `backend/Dockerfile` & `frontend/Dockerfile` without pushing, and inspects non-root `USER` + `HEALTHCHECK` metadata. |

> [!NOTE]
> Workflow files were created and locally validated/mirrored in Phase 14; **remote execution on GitHub-hosted runners has not yet occurred** (it runs upon push to GitHub).

---

## Getting Started (Docker Compose)

### Prerequisites
- **Docker Desktop** (Windows/macOS) or **Docker Engine + Compose v2** (Linux) with ~8 GB+ RAM available.
- Optional for local manual dev / running tests without Docker: Python 3.11 and Node.js 20.

### Local Setup

1. Copy `.env.example` to `.env` and generate random development secrets:
   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   python -c "import base64,secrets; print('SECRET_KEY='+secrets.token_hex(32)); print('GITHUB_TOKEN_ENCRYPTION_KEY='+base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
   ```
   Edit `.env` to set a unique URL-safe `POSTGRES_PASSWORD` and paste the two generated keys into `SECRET_KEY` and `GITHUB_TOKEN_ENCRYPTION_KEY`. *(If upgrading an older pre-Phase-13 `.env` that defines `OLLAMA_BASE_URL=http://localhost:11434`, add `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` to match `.env.example`.)*

2. Build images, run migrations, and start the stack with the bundled private Ollama service:
   ```powershell
   docker compose --profile local-ollama up --build -d
   docker compose logs -f ollama-pull
   ```

3. Use `docker compose stop` / `docker compose down` to pause/remove containers while preserving all four persistent data volumes. *(Do not pass `--volumes` unless you intentionally want a full data wipe.)*

---

## Environment Configuration

| File | Purpose |
|---|---|
| [`.env.example`](.env.example) | Local development template (`BACKEND_HOST=127.0.0.1`, `OLLAMA_BASE_URL=http://localhost:11434` for native dev + `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` for `--profile local-ollama`). |
| [`backend/.env.example`](backend/.env.example) | Native Python/Uvicorn configuration template (`backend/`). |
| [`deploy/.env.production.example`](deploy/.env.production.example) | Production checklist (`ENVIRONMENT=production`, `DEBUG=false`, `EXPOSE_API_DOCS=false`, `EXPOSE_DETAILED_HEALTH=false`, `RATE_LIMIT_ENABLED=true`, trusted-proxy config, and `CHANGE_ME` placeholders enforced by `Settings`). |

Compose resolves the backend container's Ollama URL in precedence order: `COMPOSE_OLLAMA_BASE_URL` -> `OLLAMA_BASE_URL` -> `http://ollama:11434`, so production `.env` files setting `OLLAMA_BASE_URL` pass straight through to the backend container.

---

## Application Access & API Documentation

- **Web Application:** [`http://localhost:8080`](http://localhost:8080) (Nginx reverse proxy serving React UI + forwarding `/api/*`)
- **Public Health Checks:** [`http://localhost:8080/api/v1/health`](http://localhost:8080/api/v1/health) (redacted by default) and [`http://localhost:8080/api/v1/health/ping`](http://localhost:8080/api/v1/health/ping) (`{"ping":"pong"}`)
- **Interactive OpenAPI / Swagger UI:** [`http://localhost:8080/api/docs`](http://localhost:8080/api/docs) and `/api/redoc` (enabled automatically in development/testing; disabled by default when `ENVIRONMENT=production` unless `EXPOSE_API_DOCS=true`). Complete endpoint contracts and error envelopes are documented in [`docs/api/API_REFERENCE_AND_SECURITY.md`](docs/api/API_REFERENCE_AND_SECURITY.md).

---

## Testing & Verification

Latest verified local baseline recorded on `2026-12-19` in [`docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md`](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md):

| Suite / Check | Outcome | Real Services vs. Test Doubles & Notes |
|---|---|---|
| **Backend Unit Suite** (`pytest -v -p no:cacheprovider tests/unit`) | **250 passed** (`25.50s`) | Pure offline suite covering Phases 1–14; external GitHub/Ollama/DB mocked. |
| **Isolated PostgreSQL 16 Integration** (`pytest -v -p no:cacheprovider tests/integration`) | **68 passed** (`132.35s`) | Real `postgres:16-alpine` (`repomind_test` / non-superuser `repomind_test_role`), `alembic` (`0011_phase9_users` clean), real Tree-sitter, CPU BGE embeddings, real ChromaDB; GitHub & LLM inference mocked deterministically. |
| **Frontend Unit, Lifecycle, Lint, TypeCheck & Build** | **57 Vitest** + **6 Node lifecycle**, ESLint `0`, `tsc -b --noEmit` `0`, Vite build `20.03s` | Full static & DOM behavior verification across routes, auth race isolation, citations, graphs, and E2E Docker locks. |
| **Playwright Real-Stack E2E** (`npm run test:e2e`) | **1 passed** (`31.5s`, browser `22.5s`) | Real Chromium against compiled `frontend/dist`, Uvicorn/FastAPI, and ephemeral PostgreSQL 16; GitHub & Ollama loopback fixtures used. |
| **Docker & Live Ollama Probe** | **Passed** | `docker compose config --quiet`, clean-checkout Compose without `.env`, `deploy/.env.production.example` propagation, multi-stage image builds, and real non-mocked `OllamaLlmClient` `qwen2.5:3b` generation probe inside Compose. |
| **Live LLM Retrieval / Agent Benchmarks** *(Historical Phases 5.1 & 6)* | Phase 5.1: code Hit@1 `0.60`, Hit@5 `1.00`, MRR@5 `0.77` (`23/23` citations); Phase 6: `route_accuracy=1.0`, `citation_acceptance_rate=0.9333` | Measured against live Ollama `qwen2.5:3b` in Phases 5.1/6 (not re-run in Phase 14); [`PHASE5_BENCHMARK_REPORT.md`](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md), [`PHASE6_AGENT_REPORT.md`](docs/benchmarks/PHASE6_AGENT_REPORT.md). |

To reproduce backend unit checks offline:
```powershell
cd backend
.\venv\Scripts\python.exe -m pytest -v -p no:cacheprovider tests/unit
```

---

## Known Limitations & Future Improvements

### Documented Operational Boundaries (Current Scope)
- **Single-worker architecture (`--workers 1`):** Repository locks, read leases, `AGENT_MAX_CONCURRENT_RUNS=8`, `OLLAMA_MAX_CONCURRENT_INFERENCES=1`, `slowapi` `MemoryStorage`, terminal retry recovery, and embedded local ChromaDB assume a single backend worker process.
- **Stateless Refresh Tokens:** `7`-day JWT refresh tokens do not use a server-side revocation blocklist prior to expiration.
- **Unauthenticated Ollama Protocol:** RepoMind does not attach Authorization headers to Ollama requests; keep Ollama strictly on a private Docker network or authenticated VPN/gateway.
- **CPU Inference Latency & Static AST Claim Bounds:** CPU `qwen2.5:3b` runs take tens of seconds; heuristic/AST specialist checks downgrade unsupported claims to `potential_issue` rather than proving runtime exploitability.
- **Remote GitHub Actions Pending:** Workflows have not yet executed on GitHub-hosted runners prior to pushing.

### Planned Future Improvements *(Not Yet Implemented)*
- External Redis/distributed coordination & centralized rate-limit storage to enable horizontal backend scaling beyond one worker.
- Server-side refresh-token blocklist / session revocation store.
- Gateway authentication headers for managed/remote Ollama endpoints and optional cross-encoder reranking.
- Support for additional Git hosting providers beyond `github.com`.

---

## Documentation Index & License

- **Project Planning & Status:** [`DEVELOPMENT_PLAN.md`](DEVELOPMENT_PLAN.md) · [`PROJECT_STATUS.md`](PROJECT_STATUS.md) · [`PROJECT_CONTEXT.md`](PROJECT_CONTEXT.md) · [`DEVELOPMENT_LOG.md`](docs/development/DEVELOPMENT_LOG.md)
- **Module Architecture & APIs:** [`ARCHITECTURE.md`](ARCHITECTURE.md) · [`TECH_STACK.md`](TECH_STACK.md) · [`API_REFERENCE_AND_SECURITY.md`](docs/api/API_REFERENCE_AND_SECURITY.md) · [`DEPLOYMENT.md`](docs/DEPLOYMENT.md)
- **Deep-Dive Module Docs:** [`11_GITHUB_INTEGRATION.md`](docs/11_GITHUB_INTEGRATION.md) · [`12_CODE_INTELLIGENCE.md`](docs/12_CODE_INTELLIGENCE.md) · [`13_EMBEDDINGS_AND_VECTOR_DB.md`](docs/13_EMBEDDINGS_AND_VECTOR_DB.md) · [`14_RAG_ENGINE.md`](docs/14_RAG_ENGINE.md) · [`15_AI_AGENT_SYSTEM.md`](docs/15_AI_AGENT_SYSTEM.md) · [`17_ARCHITECTURE_VISUALIZATION.md`](docs/17_ARCHITECTURE_VISUALIZATION.md) · [`18_USER_MANAGEMENT_AND_AUTH.md`](docs/18_USER_MANAGEMENT_AND_AUTH.md)
- **Verification Reports:** [`FINAL_PRODUCTION_READINESS_REPORT.md`](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md) · [`PHASE13_DEPLOYMENT_VERIFICATION.md`](docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md) · [`PHASE12_QA_VERIFICATION.md`](docs/verification/PHASE12_QA_VERIFICATION.md) · [`PHASE12_HANDOFF.md`](PHASE12_HANDOFF.md) · [`PHASE11_REMEDIATION_VERIFICATION.md`](docs/verification/PHASE11_REMEDIATION_VERIFICATION.md) · [`PHASE7_FINAL_INDEPENDENT_AUDIT.md`](docs/verification/PHASE7_FINAL_INDEPENDENT_AUDIT.md)

**License:** No root `LICENSE` file is currently present in this repository. Add an explicit license file (such as MIT or Apache-2.0) before public redistribution if open-source reuse is intended. *(Bundled font licensing is recorded in [`frontend/public/manrope-LICENSE.txt`](frontend/public/manrope-LICENSE.txt).)*
