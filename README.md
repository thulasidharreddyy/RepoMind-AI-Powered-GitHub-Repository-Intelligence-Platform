# RepoMind — AI-Powered GitHub Repository Intelligence Platform

> A local-first, security-hardened developer platform for **codebase exploration**, **AST-level structural analysis**, **cited RAG question answering**, **multi-specialist AI workflows**, **cross-repository comparison**, and **interactive dependency visualization** — powered by FastAPI, PostgreSQL 16, Tree-sitter, ChromaDB, LangGraph, Ollama (`qwen2.5:3b`), and React / TypeScript.

> [!NOTE]
> Built for **free and open-source local-first execution** without paid AI APIs. Ingested repository code is treated strictly as untrusted plain text (never imported or executed) and isolated per authenticated user. Designed for local workstations or private single-host server deployments behind a TLS reverse proxy ([`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)).

---

## Table of Contents

1. [Overview & Problem Statement](#overview--problem-statement)
2. [Core Platform Capabilities](#core-platform-capabilities)
3. [Key Engineering Decisions](#key-engineering-decisions)
4. [System Architecture](#system-architecture)
5. [Technology Stack](#technology-stack)
6. [Backend Architecture](#backend-architecture)
7. [Repository Ingestion & AST Pipeline](#repository-ingestion--ast-pipeline)
8. [RAG Pipeline & Citation Grounding](#rag-pipeline--citation-grounding)
9. [LLM Integration (Ollama & Qwen)](#llm-integration-ollama--qwen)
10. [PostgreSQL & ChromaDB Responsibilities](#postgresql--chromadb-responsibilities)
11. [Authentication & Security Controls](#authentication--security-controls)
12. [Frontend Architecture](#frontend-architecture)
13. [Docker Deployment Architecture](#docker-deployment-architecture)
14. [CI/CD Workflows](#cicd-workflows)
15. [Getting Started (Docker Compose)](#getting-started-docker-compose)
16. [Environment Configuration](#environment-configuration)
17. [Application Access & API Documentation](#application-access--api-documentation)
18. [Testing & Verification](#testing--verification)
19. [Known Limitations & Future Improvements](#known-limitations--future-improvements)
20. [Engineering Documentation & License](#engineering-documentation--license)

---

## Overview & Problem Statement

Onboarding onto unfamiliar repositories forces developers to jump constantly between directory trees, import graphs, symbol definitions, and manual security/bug audits. Offloading private codebases to hosted commercial LLM APIs introduces API cost, data-residency risk, and unverified hallucinations referencing non-existent files or line numbers.

**What RepoMind solves:**
- **Local-first AI understanding:** Indexes repository code locally using CPU embeddings (`BAAI/bge-small-en-v1.5`) and open-weight models served by Ollama (`qwen2.5:3b`) with zero external AI API dependencies.
- **Deterministic code intelligence:** Parses symbols and imports across 7 languages with Tree-sitter (**never executing analyzed repositories**).
- **Evidence-grounded answers:** Constrains RAG chat, LangGraph specialist workflows, and repository comparisons strictly to prompt-visible `file_path:start-end` code spans, returning deterministic abstentions when supporting evidence is absent.
- **Defense-in-depth:** Secures repository fetching, user accounts, stored GitHub tokens, API edges, and browser sessions cleanly for multi-user workspaces.

---

## Core Platform Capabilities

| Capability | Summary of Implemented Behavior |
|---|---|
| **GitHub Ingestion & Checkout Defense** | Ingests public and authorized private GitHub repositories via REST trees/blobs (with subtree truncation BFS and bounded `429`/`403` retries) over DNS-pinned HTTPX (`SSRFPinnedHTTPTransport`), with Git CLI fallback routed through an authenticated loopback `PinnedGitConnectProxy`, `GIT_SSL_NO_VERIFY`-immune subprocess environment, and symlink/reparse-safe handle-pinned traversal (`safe_checkout.py`). |
| **AST Code Intelligence** | Parses functions, classes, methods, imports, and docstrings across **7 languages** (`Python`, `JavaScript`, `TypeScript/TSX`, `Java`, `Go`, `C`, `C++`) using Tree-sitter with centralized ignore/size guards (`500 KB` file cap, `5,000` files max) and SHA-256 content hashing. |
| **Local Vector Indexing** | Embeds eligible code units on CPU with `BAAI/bge-small-en-v1.5` (`384`-d L2-normalized vectors) into persistent per-repository ChromaDB collections (`repomind_repo_<hex>`) supporting incremental re-syncs and durable two-phase deletion recovery (`deleting` / `delete_failed`). |
| **Cited RAG Chat Engine** | Retrieves repository-scoped chunks verified against PostgreSQL `CodeUnit` records, budgets prompt tokens (`ModelTokenCounter`), strips prompt-injection/bidi sequences, streams responses via SSE, abstains cleanly on empty retrieval, and persists `included_in_prompt` + exact citation matches. |
| **LangGraph Specialist Workflows** | Intent router (`router.py`) routes general codebase questions directly to RAG while delegating analytical queries to bounded read-only workflows (`repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`) with per-specialist citation checks, Tree-sitter claim verification, and crash recovery. |
| **Side-by-Side Repository Comparison** | Compares two repositories using parallel PostgreSQL metrics, balanced 50/50 prompt budgeting, `[A:path:start-end]` / `[B:path:start-end]` side-namespaced citations, database-enforced two-sided grounding checks (`ck_comparisons_grounding_invariant`), and historical snapshot retention on deletion (`ON DELETE SET NULL`). |
| **Architecture & Dependency Graphs** | Extracts imports across supported languages (including Java package/static wildcards and Go `go.mod` manifests), classifies cycles via iterative Tarjan strongly-connected components, and renders interactive `@xyflow/react` dependency graphs alongside XSS-sanitized Mermaid diagrams. |
| **Multi-User Auth & API Hardening** | Salted bcrypt (`work_factor=12`), HS256 JWTs (`30m` access, `7d` refresh, `aud`/`token_type` checks), Fernet-encrypted GitHub PATs, `404`-before-`409` IDOR protection, moving-window `slowapi` rate limiting w/ pre-body login IP admission (`408`/`413`), `422` secret scrubbing, redacted `/health`, and production OpenAPI gating. |
| **Interactive React Workspace** | React 18 / TypeScript SPA with protected React Router routes, user/session-scoped TanStack Query cache, cross-tab/refresh race isolation (`authFetch`/`authStorage`), syntax-highlighted code explorer (PrismJS), chat, workflows, graphs, comparison, themes, and reduced-motion support. |
| **Containerization & Automated CI** | Non-root multi-stage Docker builds, loopback-only Compose services with isolated internal `data` networking, persistent named volumes, modular optional `local-ollama` Compose profile, and GitHub Actions workflows for backend, frontend, and Docker validation. |

---

## Key Engineering Decisions

- **Untrusted Plain-Text Analysis Only:** Target repository files are parsed strictly via Tree-sitter grammars and stored in PostgreSQL; RepoMind never imports, evaluates, or executes repository code.
- **Prompt-Visible Provenance & Conservative Grounding:** Answers cannot validate citations against retrieved-but-truncated chunks or fabricate ungrounded defect claims; static AST verification in `specialists.py` downgrades uncertain findings conservatively to `potential_issue`.
- **Single-Worker Intentionality (`--workers 1`):** Process-local per-repository locks, read leases, the app-wide `OLLAMA_MAX_CONCURRENT_INFERENCES=1` semaphore, `slowapi` `MemoryStorage`, and embedded persistent ChromaDB collections keep single-host deployment simple without Redis/Celery operational overhead.
- **Decoupled Inference Topology:** Ollama sits behind `COMPOSE_OLLAMA_BASE_URL` / `OLLAMA_BASE_URL` and `--profile local-ollama`, allowing effortless switching between bundled container inference, host Ollama (`host.docker.internal`), or a private GPU server over VPN.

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

Additional architectural flow diagrams and database ERDs live in [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## Technology Stack

| Layer | Technologies & Pinned Versions |
|---|---|
| **Backend API** | Python `3.11`, FastAPI `0.115.5`, Uvicorn `0.32.1` (`--workers 1`), Pydantic `2.10.1`, `pydantic-settings 2.6.1`, `structlog 24.4.0` |
| **Database & Migrations** | PostgreSQL `16` (`postgres:16-alpine`), SQLAlchemy `2.0.36` (asyncpg `0.30.0`), Alembic `1.14.0` (`psycopg2-binary 2.9.10`), `11` schema migrations (`0001`–`0011`) |
| **Security & Rate Limiting** | `bcrypt` (via `passlib`), `python-jose[cryptography] 3.3.0`, `cryptography 43.0.3` (Fernet), `slowapi 0.1.9` + `limits 5.8.0` |
| **Code Intelligence** | `tree-sitter 0.25.2` + grammars for Python, JavaScript, TypeScript/TSX, Java, Go, C, C++ |
| **Embeddings & Vectors** | CPU `torch 2.10.0+cpu`, `sentence-transformers 6.3.0` (`BAAI/bge-small-en-v1.5`), `chromadb 1.5.9`, `numpy 2.4.6` |
| **LLM, RAG & Agents** | Ollama (`qwen2.5:3b`), `langchain-core 1.9.2`, `langchain-ollama 1.2.0`, `langchain-chroma 1.2.0`, `ollama 0.6.5`, `langgraph 1.3.2` |
| **Frontend** | React `18.3.1`, TypeScript `~5.6.2`, Vite `5.4.10`, Tailwind CSS `3.4.17`, React Router `6.30.6`, TanStack Query `5.107.1`, Zustand `5.1.0`, `@xyflow/react 12.12.1`, `mermaid 12.4.1`, `prismjs 1.30.0`, `motion 15.0.2` |
| **Testing & CI** | `pytest 8.3.4`, `pytest-asyncio 0.24.0`, `vitest 2.1.9`, Playwright `1.66.0`, ESLint `9.13.0`, Docker Compose v2, GitHub Actions |

Detailed technology trade-offs and manifest references are in [`TECH_STACK.md`](TECH_STACK.md), [`backend/requirements.txt`](backend/requirements.txt), and [`frontend/package.json`](frontend/package.json).

---

## Backend Architecture

Structured modularly under [`backend/app/`](backend/app):

- **API Routers ([`api/v1/endpoints/`](backend/app/api/v1/endpoints)):** Domain routers mounted under `/api/v1` in [`router.py`](backend/app/api/v1/router.py) (`health`, `auth`, `repositories`, `architecture`, `chat`, `agents`, `comparisons`).
- **Middleware & App Lifecycle ([`main.py`](backend/app/main.py)):** Configures CORS headers, installs raw-ASGI `RateLimitHeaderMiddleware` (pre-body IP admission for `/auth/login`, bounded `10.0s` read timeout, explicit `http.disconnect` exit, and unbuffered SSE header injection), registers uniform `ErrorResponse` + `422` secret-scrubbing exception handlers, and executes startup recovery for interrupted ingestions, agent runs, comparisons, and pending repository deletions.
- **Services & Coordination ([`services/`](backend/app/services)):** Clean domain separation across `auth_service.py`, `repository_service.py`, `code_intelligence_service.py`, `embedding_pipeline_service.py`, `rag_service.py`, `agent_service.py`, `comparison_service.py`, and `dependency_graph_service.py`, mediated via [`concurrency.py`](backend/app/services/concurrency.py).

---

## Repository Ingestion & AST Pipeline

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

- **Transactional Rollback on Fallback Failure:** Any REST failure, `GitCloneError`, or unexpected mid-batch exception during fallback triggers `_cleanup_failed_git_fallback_state`, removing partial `RepositoryFile` rows and resetting metadata strictly for the failing repository without affecting other repositories.
- **Explicit Exclusion & Locking:** Skips build directories, virtual environments, binaries, `.env*` secrets, oversized files (`> 500 KB`), and oversize repositories (`> 5,000` files); active mutations return `HTTP 409 Conflict`.

---

## RAG Pipeline & Citation Grounding

Implemented in [`backend/app/rag/`](backend/app/rag) and [`rag_service.py`](backend/app/services/rag_service.py):

1. **Semantic Retrieval + SQL Verification:** Embeds queries with `BAAI/bge-small-en-v1.5`, searches the repository's ChromaDB collection (`rag_top_k=5`), removes duplicate/nested spans, and cross-checks PostgreSQL `CodeUnit` records.
2. **Deterministic Abstention:** Empty retrieval abstains directly without calling Ollama.
3. **Untrusted Input Hardening & Token Budgeting:** [`prompts.py`](backend/app/rag/prompts.py) and [`tokenizer.py`](backend/app/rag/tokenizer.py) sanitize bidi/zero-width Unicode, escape injection/delimiter tags inside source bodies and metadata headers (`sanitize_untrusted_metadata`), and budget chunks within `OLLAMA_NUM_CTX` (`4096`) using a Qwen tokenizer estimate + safety buffer.
4. **Prompt-Visible Provenance:** Both REST and SSE paths validate citations solely against chunks included in the model prompt (`included_in_prompt`), rejecting fabricated paths or mismatched line ranges.

For LangGraph workflows (`repo_analysis`, `architecture`, `documentation`, `bug_analysis`, `security`), [`aggregator.py`](backend/app/agents/aggregator.py) preserves per-specialist evidence attribution, [`specialists.py`](backend/app/agents/specialists.py) checks findings using Tree-sitter AST context, and PostgreSQL enforces `ck_agent_runs_grounding_invariant`.

---

## LLM Integration (Ollama & Qwen)

- **LLM Wrapper ([`llm_client.py`](backend/app/rag/llm_client.py)):** `OllamaLlmClient` wraps `langchain_ollama.ChatOllama` using environment settings (`OLLAMA_BASE_URL`, `OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_TIMEOUT`, `OLLAMA_NUM_CTX=4096`, `OLLAMA_MAX_CONCURRENT_INFERENCES=1`).
- **Modular Execution:** Runs inside Docker via `--profile local-ollama`, on the host via `host.docker.internal:11434`, or on a private remote server over VPN without re-architecting backend services.
- **Resource Profile:** `qwen2.5:3b` (`~1.9 GB`) executes on 16 GB RAM CPU hosts (~10–35s for typical RAG answers; ~35–125s for multi-specialist agent runs within `AGENT_TIMEOUT_SECONDS=240`).

---

## PostgreSQL & ChromaDB Responsibilities

| Store | Data Stored | Recovery & Consistency Design |
|---|---|---|
| **PostgreSQL 16** | `users`, `repositories`, `repository_files`, `code_units`, `conversations`, `messages`, `source_references`, `agent_runs`, `agent_step_logs`, `agent_source_references`, `comparisons`, `comparison_source_references` ([migrations](backend/alembic/versions)) | Stores user ownership, encrypted PATs, full plain-text source, AST spans, citations, grounding check constraints (`ck_agent_runs_grounding_invariant`, `ck_comparisons_grounding_invariant`), and historical comparison snapshots (`ON DELETE SET NULL`). |
| **ChromaDB** | Persistent per-repository cosine collections (`repomind_repo_<uuid hex>`) at `CHROMA_PERSIST_DIR` | Stores normalized 384-d embeddings keyed by `code_unit_id` and `content_hash`. PostgreSQL records durable deletion intent (`deletion_requested_at`) before Chroma deletion so failed vector cleanups retry idempotently. |

---

## Authentication & Security Controls

- **Auth & Isolation ([`security/auth.py`](backend/app/security/auth.py), [`security/encryption.py`](backend/app/security/encryption.py)):** Salted bcrypt hashes (`8–72` UTF-8 bytes, constant-time dummy verification), HS256 JWTs (`iss="repomind"`, `30`-minute access, `7`-day refresh, `aud` & active-user checks), Fernet-encrypted GitHub PATs, and strict `current_user.id` ownership returning `404` before `409`/`400` across protected routes.
- **SSRF, Redirects & Filesystem Checkout ([`security/url_validator.py`](backend/app/security/url_validator.py), [`github/`](backend/app/github)):** Strict HTTPS + `github.com` host allowlisting, IPv4/IPv6 private/loopback/link-local/metadata rejection, single-lookup IP pinning across HTTPX and Git `CONNECT` tunnels, manual 3xx redirect checking, symlink/junction/reparse rejection, and `GIT_SSL_NO_VERIFY` stripping.
- **Rate Limits, Proxy Trust & Diagram Sanitization ([`security/rate_limit.py`](backend/app/security/rate_limit.py), [`mermaidSanitizer.ts`](frontend/src/utils/mermaidSanitizer.ts)):** Concurrency-safe moving-window rate limiting (`slowapi`/`limits` + per-loop `asyncio.Lock`), trusted-proxy IP resolution (`RATE_LIMIT_TRUST_PROXY_HEADERS=false` default), Nginx security headers (`X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `server_tokens off`), Mermaid `securityLevel: 'strict'`, and XML DOM SVG sanitization.

---

## Frontend Architecture

Located in [`frontend/src/`](frontend/src):

- **Protected Routing ([`App.tsx`](frontend/src/App.tsx)):** Public routes (`/`, `/login`, `/register`) sit cleanly outside server-verified private workspace routes (`/dashboard`, `/repositories/new`, `/repositories/:repoId`, `/repositories/:repoId/code`, `/repositories/:repoId/chat`, `/repositories/:repoId/agents`, `/repositories/:repoId/docs`, `/repositories/:repoId/security`, `/repositories/:repoId/visualization`, `/repositories/:repoId/dependencies`, `/history`, `/compare`, `/settings`).
- **Session & Concurrency Safety (`useSession`, `authStorage.ts`, `authFetch.ts`):** Keys React Query cache (`QueryClient`) to active session identity, rejects stale refreshes after sign-out/account switches, and enforces cross-tab `localStorage` identity parity before sending authenticated requests.
- **UI Capabilities:** Lazy-loaded code explorer (`PrismJS`), SSE RAG chat (`RagChatPanel.tsx`), LangGraph specialist view (`AgentWorkflowPanel.tsx`), comparison viewer (`ComparisonPanel.tsx`), React Flow graph explorer + sanitized Mermaid diagrams (`DependencyGraphPanel.tsx`, `MermaidDiagramView.tsx`), theme toggling, and reduced-motion preferences.

---

## Docker Deployment Architecture

Defined in [`docker-compose.yml`](docker-compose.yml), [`backend/Dockerfile`](backend/Dockerfile), [`frontend/Dockerfile`](frontend/Dockerfile), and [`frontend/nginx.conf`](frontend/nginx.conf):

- **Multi-Stage Containers:** Node 20 Alpine compiles Vite assets into `nginx:alpine` (disabling buffering on `/api/` for SSE and applying security headers on both SPA routes and `/assets/`); Python 3.11 compiles dependencies into a slim non-root (`uid=10001` `repomind`) runtime image with `git`, `libpq5`, CPU PyTorch, automatic `alembic upgrade head`, and dynamic `PORT`/`BACKEND_PORT` `HEALTHCHECK`.
- **Network & Volume Isolation:** Published ports bind strictly to `127.0.0.1` (`8080` Nginx, `8000` FastAPI, `5432` PostgreSQL 16). PostgreSQL and optional `ollama` (`--profile local-ollama`) run on internal `repomind_data` with **no host port exposed on `ollama`**. Persistent storage uses named Docker volumes (`repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache`, `repomind_ollama_data`).

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for single-VM Compose + TLS Nginx hosting and managed cloud service caveats.

---

## CI/CD Workflows

Three least-privilege (`permissions: contents: read`, `push: false`) workflows are defined in [`.github/workflows/`](.github/workflows):

| Workflow | Trigger & Scope | Checks Automated |
|---|---|---|
| [`backend-tests.yml`](.github/workflows/backend-tests.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Installs `requirements.txt` with CPU PyTorch, runs `pytest -v -p no:cacheprovider tests/unit` using masked ephemeral env vars, and runs `alembic upgrade head`/`current`/`check` + `pytest -v -p no:cacheprovider tests/integration` against an isolated `postgres:16-alpine` container (`repomind_test_role`, non-superuser). Uploads JUnit XML summaries. |
| [`frontend-build.yml`](.github/workflows/frontend-build.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Installs from `frontend/package-lock.json` (`npm ci --no-audit --no-fund`), runs `npm test` (Vitest + Node Docker lifecycle checks), `npm run lint`, `npx tsc -b --noEmit`, `npm run build`, and uploads `frontend/dist`. |
| [`docker-build.yml`](.github/workflows/docker-build.yml) | `push` / `pull_request` on `main`, `workflow_dispatch` | Validates local `--profile local-ollama` and `deploy/.env.production.example` Compose configs (verifying `OLLAMA_BASE_URL` passthrough and loopback port bindings), builds `backend/Dockerfile` & `frontend/Dockerfile` (`push: false`), and inspects `USER repomind` + `HEALTHCHECK`. |

> [!NOTE]
> Workflow files were validated locally; execution status on remote GitHub-hosted runners should be verified in the repository's **Actions** tab.

---

## Getting Started (Docker Compose)

### Prerequisites
- **Docker Desktop** (Windows/macOS) or **Docker Engine + Compose v2** (Linux) with ~8 GB+ RAM available.
- Optional for local manual dev / running tests outside Docker: Python 3.11 and Node.js 20.

### Local Setup

1. Copy `.env.example` to `.env` and generate random development secrets:
   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   python -c "import base64,secrets; print('SECRET_KEY='+secrets.token_hex(32)); print('GITHUB_TOKEN_ENCRYPTION_KEY='+base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
   ```
   Edit `.env` to set a unique URL-safe `POSTGRES_PASSWORD` and paste the generated values into `SECRET_KEY` and `GITHUB_TOKEN_ENCRYPTION_KEY`. *(If reusing an existing local `.env` that defines `OLLAMA_BASE_URL=http://localhost:11434` for native host execution, ensure `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` is also set per `.env.example`.)*

2. Build images, apply migrations automatically, and start the full stack with local Ollama:
   ```powershell
   docker compose --profile local-ollama up --build -d
   docker compose logs -f ollama-pull
   ```

3. Use `docker compose stop` / `docker compose down` to stop or tear down containers without deleting the four named persistent volumes. *(Avoid `--volumes` unless you intentionally want a full data reset.)*

---

## Environment Configuration

| File | Purpose |
|---|---|
| [`.env.example`](.env.example) | Local development template (`BACKEND_HOST=127.0.0.1`, `OLLAMA_BASE_URL=http://localhost:11434` for native dev + `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` for `--profile local-ollama`). |
| [`backend/.env.example`](backend/.env.example) | Native Python/Uvicorn configuration template inside `backend/`. |
| [`deploy/.env.production.example`](deploy/.env.production.example) | Production checklist (`ENVIRONMENT=production`, `DEBUG=false`, `EXPOSE_API_DOCS=false`, `EXPOSE_DETAILED_HEALTH=false`, `RATE_LIMIT_ENABLED=true`, trusted-proxy config, and `CHANGE_ME` placeholders enforced by `Settings`). |

Compose resolves the backend container's Ollama endpoint as `COMPOSE_OLLAMA_BASE_URL` -> `OLLAMA_BASE_URL` -> `http://ollama:11434`, preserving native host convenience while allowing production deployments setting `OLLAMA_BASE_URL` to pass straight through to the container.

---

## Application Access & API Documentation

- **Web Application:** `http://localhost:8080` (Nginx reverse proxy serving the React workspace and forwarding `/api/*`)
- **Health Endpoints:** `/api/v1/health` (public redacted readiness) and `/api/v1/health/ping` (`{"ping":"pong"}`), plus authenticated `/api/v1/health/details`
- **OpenAPI / Swagger UI:** `/api/docs` and `/api/redoc` (enabled automatically in development/testing; disabled by default when `ENVIRONMENT=production` unless `EXPOSE_API_DOCS=true`). Complete API endpoint and security details live in [`docs/api/API_REFERENCE_AND_SECURITY.md`](docs/api/API_REFERENCE_AND_SECURITY.md).

---

## Testing & Verification

Locally executed verification baseline recorded in [`docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md`](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md) (`2026-12-19`):

| Suite / Check | Outcome | Real Services vs. Test Doubles & Notes |
|---|---|---|
| **Backend Unit Suite** (`pytest -v -p no:cacheprovider tests/unit`) | **250 passed** (`25.50s`) | Full offline test suite across ingestion, SSRF defense, AST parsing, embeddings, RAG, LangGraph agents, comparison, dependency graphs, auth, rate limiting, Compose config, and CI hygiene; mocks external GitHub/Ollama/DB. |
| **Isolated PostgreSQL 16 Integration** (`pytest -v -p no:cacheprovider tests/integration`) | **68 passed** (`132.35s`) | Real `postgres:16-alpine` (`repomind_test` / non-superuser `repomind_test_role`), Alembic (`0011_phase9_users` clean), real Tree-sitter, CPU `BAAI/bge-small-en-v1.5` embeddings, and real ChromaDB; GitHub & LLM inference mocked deterministically. |
| **Frontend Unit, Lifecycle, Lint, TypeCheck & Build** | **57 Vitest** + **6 Node lifecycle**, ESLint `0`, `tsc -b --noEmit` `0`, Vite build `20.03s` | Covers routing, auth refresh & cross-tab race guards, citation UI, React Flow/Mermaid sanitization, and atomic E2E Docker container lifecycle locks. |
| **Playwright Real-Stack E2E** (`npm run test:e2e`) | **1 passed** (`31.5s`, browser `22.5s`) | Real Chromium executing full user lifecycle against compiled `frontend/dist`, Uvicorn/FastAPI, and ephemeral PostgreSQL 16 with GitHub/Ollama loopback fixtures. |
| **Docker & Live Ollama Probe** | **Passed** | Validated `docker compose config --quiet`, clean-checkout Compose without `.env`, production `OLLAMA_BASE_URL` passthrough, multi-stage image builds, and real non-mocked `OllamaLlmClient` generation on `qwen2.5:3b` inside Compose. |
| **Live RAG & Agent Benchmarks (`qwen2.5:3b`)** | RAG code Hit@1 `0.60`, Hit@5 `1.00`, MRR@5 `0.77` (`23/23` citations); Agents `route_accuracy=1.0`, `citation_acceptance_rate=0.9333` | Measured against live local Ollama `qwen2.5:3b` on a reference FastAPI codebase (separate benchmark runs, not part of offline CI); [`PHASE5_BENCHMARK_REPORT.md`](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md), [`PHASE6_AGENT_REPORT.md`](docs/benchmarks/PHASE6_AGENT_REPORT.md). |

To run offline backend unit checks or frontend checks locally:
```powershell
cd backend; .\venv\Scripts\python.exe -m pytest -v -p no:cacheprovider tests/unit
cd ..\frontend; npm test; npm run lint; npm run build
```

---

## Known Limitations & Future Improvements

### Documented Operational Boundaries (Current Scope)
- **Single-worker architecture (`--workers 1`):** Repository locks, read leases, `AGENT_MAX_CONCURRENT_RUNS=8`, `OLLAMA_MAX_CONCURRENT_INFERENCES=1`, `slowapi` `MemoryStorage`, terminal retry recovery, and local persistent ChromaDB assume one backend process.
- **Stateless Refresh Tokens:** `7`-day JWT refresh tokens do not use a server-side revocation blocklist before expiry.
- **Unauthenticated Ollama Protocol:** RepoMind does not attach Authorization headers to Ollama requests; keep Ollama isolated behind private networking, Docker `data` network, or an authenticated VPN/gateway.
- **CPU Inference Latency & Static AST Claim Bounds:** CPU `qwen2.5:3b` runs take tens of seconds; heuristic/AST specialist checks conservatively downgrade unsupported claims rather than proving runtime exploitability.
- **Remote CI Verification Pending Inspection:** GitHub Actions workflows have not been verified remotely via GitHub-hosted runner logs in this environment.

### Planned Future Improvements *(Not Yet Implemented)*
- External Redis coordination & centralized rate-limit storage to support multi-worker / multi-replica scaling.
- Server-side refresh-token revocation store.
- Gateway authentication headers for managed/remote Ollama endpoints and optional cross-encoder reranking.
- Support for additional Git hosting providers beyond `github.com`.

---

## Engineering Documentation & License

- **Architecture, Stack & Guides:** [`ARCHITECTURE.md`](ARCHITECTURE.md) · [`TECH_STACK.md`](TECH_STACK.md) · [`API_REFERENCE_AND_SECURITY.md`](docs/api/API_REFERENCE_AND_SECURITY.md) · [`DEPLOYMENT.md`](docs/DEPLOYMENT.md)
- **Subsystem Deep Dives:** [`11_GITHUB_INTEGRATION.md`](docs/11_GITHUB_INTEGRATION.md) · [`12_CODE_INTELLIGENCE.md`](docs/12_CODE_INTELLIGENCE.md) · [`13_EMBEDDINGS_AND_VECTOR_DB.md`](docs/13_EMBEDDINGS_AND_VECTOR_DB.md) · [`14_RAG_ENGINE.md`](docs/14_RAG_ENGINE.md) · [`15_AI_AGENT_SYSTEM.md`](docs/15_AI_AGENT_SYSTEM.md) · [`17_ARCHITECTURE_VISUALIZATION.md`](docs/17_ARCHITECTURE_VISUALIZATION.md) · [`18_USER_MANAGEMENT_AND_AUTH.md`](docs/18_USER_MANAGEMENT_AND_AUTH.md)
- **Engineering Records & Verification Archive:** [`FINAL_PRODUCTION_READINESS_REPORT.md`](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md) · [`PROJECT_STATUS.md`](PROJECT_STATUS.md) · [`DEVELOPMENT_PLAN.md`](DEVELOPMENT_PLAN.md) · [`DEVELOPMENT_LOG.md`](docs/development/DEVELOPMENT_LOG.md) · [Verification Reports (`docs/verification/`)](docs/verification)

**License:** Released under the [MIT License](LICENSE). *(Bundled font licensing is recorded in [`frontend/public/manrope-LICENSE.txt`](frontend/public/manrope-LICENSE.txt).)*
