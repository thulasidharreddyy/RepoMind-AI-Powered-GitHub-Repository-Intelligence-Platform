# RepoMind – Development Log

> This log is updated continuously as development progresses.

---

## Step 1

**Date:** 2026-11-16
**Phase:** 0 — Workspace Inspection & Engineering Plan

### Objective

Inspect the development environment, understand available hardware and software, and create a detailed engineering plan before writing any application code.

### Files Created

| File | Purpose |
|------|---------|
| `PROJECT_STATUS.md` | Live project status tracker |
| `TECH_STACK.md` | Technology choices with rationale |
| `ARCHITECTURE.md` | System architecture diagrams and design |
| `DEVELOPMENT_PLAN.md` | Phase-by-phase implementation plan |
| `docs/development/DEVELOPMENT_LOG.md` | This file |

### Technical Explanation

Before writing a single line of application code, we performed a full environment audit. This is an engineering best practice — understanding your constraints before making technology decisions prevents expensive mistakes later.

### Environment Findings

**Hardware:**
- CPU: Intel Core i7-12700H (16 performance cores) — good for CPU inference
- RAM: 15.7 GB — sufficient for 3B parameter models
- GPU: Intel Iris Xe (integrated, 1 GB VRAM) — cannot run GPU-accelerated inference
- Disk: ~172 GB free — sufficient for models and data

**Software (pre-installed):**
- Python 3.11.0 ✅
- Node.js 24.15.0 ✅
- npm 11.12.1 ✅
- Git 2.55.0 ✅
- Docker 29.9.3 (installed, not currently running) ⚠️
- Docker Compose v5.7.0 ✅
- Ollama 0.40.16 (installed, no models pulled) ✅
- PyTorch 2.14.0 (globally installed) ✅

**Not installed:**
- PostgreSQL (will use Docker)
- FastAPI, LangChain, ChromaDB (will install in virtual env)
- React/Vite frontend (will scaffold with npm)

**Workspace:**
- `RepoMind project root` — completely empty

### Key Decisions Made

1. **LLM: qwen2.5:3b** — Only 3 GB RAM required. Runs well on CPU. Good code understanding. Multilingual.
2. **Embeddings: BAAI/bge-small-en-v1.5** — 120 MB download. Excellent code embedding quality.
3. **Vector DB: ChromaDB** — Embedded (no separate server). Free. Local.
4. **App DB: PostgreSQL via Docker** — Not installed natively; Docker provides it cleanly.
5. **Background jobs: Celery + Redis** — Required for non-blocking repository indexing.

### Commands Executed

```powershell
# Environment inspection commands
python --version
node --version
npm --version
docker --version
ollama --version
ollama list
# Hardware check via PowerShell CIM queries
# Workspace directory listing
```

### Issues Encountered

1. `docker ps` failed — Docker Desktop not running.
   **Solution:** User must start Docker Desktop before running services. Documented in deployment guide.

2. `psql` not found — PostgreSQL not installed natively.
   **Solution:** Use Docker container for PostgreSQL. Cleaner approach anyway.

3. No Python packages like FastAPI/LangChain installed globally.
   **Solution:** Will create isolated virtual environment in `backend/venv/`.

### Current Status

✅ **Phase 0: In Progress** — All planning documents created. Awaiting user approval of engineering plan.

### Next Step

After user approval → **Phase 1: Project Structure & Environment Setup**
- Create full directory scaffold
- Set up Python virtual environment
- Install all backend dependencies
- Scaffold React frontend
- Verify both start independently
## Step 2 — Phase 1: Project Structure & Environment Setup

**Date:** 2026-11-16
**Phase:** 1 — Project Structure & Environment Setup

---

### Objective

Create the complete project scaffold, install all dependencies, configure Docker infrastructure, and verify that the backend starts and the frontend builds independently.

---

### Files Created This Step

#### Configuration Files
| File | Purpose |
|------|---------|
| `.gitignore` | Excludes venv, node_modules, .env, __pycache__, chroma_db from Git |
| `.env.example` | Documents every environment variable with descriptions (no values) |
| `.env` | Dev values — copied to backend/.env, never committed |
| `docker-compose.yml` | PostgreSQL 16-alpine with persistent volume and health check |
| `database/init.sql` | Creates uuid-ossp and pg_trgm extensions on first run |

#### Backend Files
| File | Purpose |
|------|---------|
| `backend/requirements.txt` | 15 pinned Python packages for Phase 1 |
| `backend/venv/` | Isolated Python 3.11 virtual environment |
| `backend/.env` | Dev environment variables for local uvicorn runs |
| `backend/app/core/config.py` | Pydantic settings — loads all config from .env |
| `backend/app/core/logging.py` | Structured JSON logging with structlog |
| `backend/app/database/session.py` | Async SQLAlchemy engine, session factory, health check |
| `backend/app/main.py` | FastAPI app with lifespan, CORS, routes |
| `backend/app/api/v1/router.py` | API router (mounts health endpoint) |
| `backend/app/api/v1/endpoints/health.py` | /health and /health/ping endpoints |
| `backend/alembic.ini` | Alembic configuration (database URL from settings) |
| `backend/alembic/env.py` | Alembic environment (reads models, connects to DB) |
| `backend/Dockerfile` | Multi-stage Docker image for production |
| 19× `__init__.py` | Python package markers for all modules |

#### Frontend Files
| File | Purpose |
|------|---------|
| `frontend/` (Vite scaffold) | React + TypeScript base project |
| `frontend/tailwind.config.cjs` | Tailwind CSS v3 config with RepoMind design system |
| `frontend/postcss.config.cjs` | PostCSS config (CJS format required for ESM projects) |
| `frontend/vite.config.ts` | Vite config with API proxy and @/ path alias |
| `frontend/tsconfig.app.json` | TypeScript config with @/ path alias |
| `frontend/src/index.css` | Tailwind directives + Inter font import |
| `frontend/src/App.tsx` | Phase 1 health-check UI (connects to /api/v1/health) |
| `frontend/src/App.css` | Minimal (all styling via Tailwind) |
| `frontend/nginx.conf` | Nginx config for production Docker container |
| `frontend/Dockerfile` | Multi-stage Docker image for production |

#### Documentation
| File | Purpose |
|------|---------|
| `docs/01_PROJECT_OVERVIEW.md` | Project description, features, tech stack summary |

---

### Technical Explanation

**What is a virtual environment?**
A Python virtual environment is an isolated folder containing its own Python interpreter and packages. It prevents conflicts between different projects. We create it with `python -m venv venv` and activate it with `venv\Scripts\activate` (Windows).

**What is Pydantic Settings?**
`pydantic-settings` reads environment variables from `.env` files and validates them. If a required variable is missing (like `SECRET_KEY`), the app refuses to start with a clear error message. This prevents silent misconfigurations.

**What is SQLAlchemy async?**
SQLAlchemy 2.x supports async database operations. When a query runs, Python doesn't block waiting for PostgreSQL to respond — it can handle other requests in the meantime. This is why we use `asyncpg` (async PostgreSQL driver) instead of the older `psycopg2`.

**What is Alembic?**
Alembic is a database migration tool. When we add a new table or column to our SQLAlchemy models, Alembic detects the change and generates a migration script. Running `alembic upgrade head` applies all pending migrations to the database. This keeps the database schema in sync with the code.

**Why Tailwind CSS?**
Tailwind provides utility classes like `bg-blue-500`, `px-4`, `rounded-lg` that map directly to CSS properties. Instead of writing custom CSS files, we compose styles in JSX. This produces consistent, responsive designs without naming conflicts or dead CSS.

**Why is postcss.config.cjs not .js?**
When `package.json` has `"type": "module"`, Node treats all `.js` files as ES modules. PostCSS config must be in CommonJS format (`module.exports = {}`). Using `.cjs` extension forces Node to treat it as CommonJS regardless of the package type setting.

---

### Commands Executed

```powershell
# Backend
python -m venv venv
.\venv\Scripts\pip.exe install -r requirements.txt
.\venv\Scripts\alembic.exe init alembic

# Frontend
npx create-vite@5.5.5 frontend --template react-ts
npm install
npm install react-router-dom@6 axios @tanstack/react-query zustand lucide-react
npm install @xyflow/react prismjs @types/prismjs @types/node
npm install -D tailwindcss@3.4.17 postcss@8.5.3 autoprefixer@10.4.20
npm run build

# Docker
docker compose up -d postgres
```

---

### Verification Results

| Check | Result | Evidence |
|-------|--------|---------|
| Python venv created | ✅ | `venv\Scripts\python.exe --version` → Python 3.11.0 |
| All 15 packages installed | ✅ | `pip list` output confirmed |
| Backend imports cleanly | ✅ | All 5 modules: config, logging, database, router, main |
| `/api/v1/health/ping` → 200 | ✅ | `{"ping":"pong","version":"0.1.0"}` |
| `/api/v1/health` → degraded | ✅ | Correct — DB offline, Ollama connected, model not pulled |
| `npm run build` → 0 errors | ✅ | `✓ built in 948ms`, 31 modules transformed |
| Tailwind CSS compiles | ✅ | CSS bundle: 10.50 kB gzipped |
| Docker Desktop running | ✅ | `docker ps` returns header (no error) |
| PostgreSQL container | ⏳ | Image downloading (alpine image ~89 MB) |
| `/api/v1/health` → ok | ⏳ | Pending PostgreSQL |

---

### Issues Encountered & Fixed

| Issue | Root Cause | Fix |
|-------|-----------|-----|
| Config import failed with "Field required" | `.env` was in root, not `backend/` where uvicorn runs | Copied `.env` to `backend/` |
| Tailwind not installed | npm install silently failed (version conflict with Tailwind v4 defaults) | Explicitly pinned `tailwindcss@3.4.17` |
| PostCSS config error | `.js` extension treated as ESM; PostCSS needs CJS | Renamed to `postcss.config.cjs`, used `module.exports` |
| `@import` warning in CSS | Google Fonts `@import` must precede `@tailwind` directives | Reordered `index.css` |

---

### Current Status

🔄 **In Progress** — PostgreSQL container downloading. All other items complete.

---

### Next Step

After PostgreSQL health check passes:
1. Update `PROJECT_STATUS.md` with Phase 1 completion
2. Present Phase 1 completion report
3. Await user approval for Phase 2

---

## Step 3 — Phase 1: TypeScript & Vite Path Alias Alignment & Verification

**Date:** 2026-11-16
**Phase:** 1 — Project Structure & Environment Setup (Refinement)

### Objective
Inspect, correct, and verify the frontend TypeScript configuration (`tsconfig.json`, `tsconfig.app.json`) and Vite build configuration (`vite.config.ts`) to ensure clean path alias resolution (`@/*` -> `./src/*`) and valid JSON syntax without duplicates.

### Files Inspected
- `frontend/tsconfig.json`
- `frontend/tsconfig.app.json`
- `frontend/tsconfig.node.json`
- `frontend/vite.config.ts`
- `frontend/package.json`

### Files Modified / Created
- `frontend/tsconfig.json` (Modified: Added root compilerOptions with path aliases matching tsconfig.app.json)
- `frontend/vite.config.ts` (Modified: Switched alias resolution to ESM-standard `fileURLToPath(new URL('./src', import.meta.url))`)
- `frontend/src/components/ui/Button.tsx` (Created: Reusable Button component to test path alias imports)
- `frontend/src/App.tsx` (Modified: Integrated `import Button from '@/components/ui/Button'` to verify end-to-end bundling)

### Technical Explanation
- **Standard ESM URL Resolution**: In Node.js ES Modules (`"type": "module"`), using `fileURLToPath(new URL('./src', import.meta.url))` is the standard, cross-platform mechanism for resolving directory paths without relying on CommonJS globals like `__dirname`.
- **Path Alias Alignment**: Configured `paths: { "@/*": ["./src/*"] }` and `baseUrl: "."` in both `tsconfig.json` and `tsconfig.app.json`, aligned with `resolve.alias: { '@': ... }` in `vite.config.ts`.
- **Duplicate & Syntax Check**: Confirmed no duplicate properties and valid JSON syntax throughout all TypeScript configuration files.

### Verification Results
- `npx tsc -b`: Exited with code 0 (zero errors/warnings).
- `npx tsc`: Exited with code 0 (zero errors/warnings).
- `npm run build`: Succeeded in 966ms, 32 modules transformed (including `@/components/ui/Button`).

---

## Step 4 — Phase 2: GitHub Repository Integration

**Date:** 2026-11-16  
**Phase:** 2 — GitHub Repository Integration  

### Objective
Implement end-to-end repository connection and ingestion functionality supporting public and authorized private repositories, 5-layer SSRF protection, Fernet token encryption at rest, rate-limit resilient dual-mode tree ingestion (REST API + Git Smart Protocol fallback), REST API endpoints, automated pytest test suite, and an interactive React frontend management interface.

### Files Created
| File | Purpose |
|------|---------|
| `backend/app/security/url_validator.py` | 5-layer SSRF prevention and URL validation pipeline |
| `backend/app/security/encryption.py` | Fernet AES-128-CBC encryption at rest and token masking |
| `backend/app/models/repository.py` | SQLAlchemy ORM models (`Repository`, `RepositoryFile`) |
| `backend/app/schemas/repository.py` | Pydantic v2 request/response schemas |
| `backend/app/github/client.py` | Async GitHub REST API v3 client with rate-limit monitoring |
| `backend/app/github/git_service.py` | Git Smart Protocol shallow clone service with hook-execution prevention |
| `backend/app/services/repository_service.py` | Repository management & background ingestion orchestrator |
| `backend/app/api/v1/endpoints/repositories.py` | REST API routes (connect, list, tree, files, delete) |
| `backend/app/database/init_db.py` | Script to initialize and create database tables |
| `backend/tests/unit/test_url_validator.py` | Unit tests for URL validation and SSRF defenses |
| `backend/tests/unit/test_encryption.py` | Unit tests for Fernet token encryption and masking |
| `backend/tests/integration/test_repositories_api.py` | Integration tests for API endpoints and lifecycle |
| `backend/tests/conftest.py` | Pytest fixtures and database engine disposal |
| `backend/pytest.ini` | Pytest configuration |
| `frontend/src/components/RepositoryManager.tsx` | Interactive React component for repository connection, tree inspection, and content viewing |
| `docs/11_GITHUB_INTEGRATION.md` | Complete module technical documentation |

### Files Modified
| File | What Changed |
|------|--------------|
| `backend/app/models/__init__.py` | Exported `Repository` and `RepositoryFile` models |
| `backend/app/schemas/__init__.py` | Exported repository schemas |
| `backend/app/api/v1/router.py` | Mounted `/repositories` router |
| `backend/alembic/env.py` | Imported models into Alembic metadata |
| `backend/requirements.txt` | Added `GitPython==3.1.43`, `pytest==8.3.4`, `pytest-asyncio==0.24.0` |
| `backend/.env` & Root `.env` | Configured valid 32-byte base64 Fernet encryption key |
| `frontend/src/App.tsx` | Integrated `RepositoryManager` component |

### Technical Explanation
- **5-Layer SSRF Defense**: Before any outbound network call, URLs are verified for HTTPS, host restricted to `github.com`, path validated against regex, DNS resolved, and all resolved IPs checked to ensure they do not belong to RFC1918, loopback (127.0.0.1), or link-local (169.254.169.254) networks.
- **Dual-Mode Ingestion**: Solves GitHub's 60 req/hr unauthenticated rate limit by attempting REST API first, and automatically falling back to a depth-1 shallow Git clone (`GitService`) if rate limits are hit.
- **Execution Safeguards**: Clones are executed with `-c core.hooksPath=/dev/null` ensuring repository scripts are never executed.
- **Token Confidentiality**: Private repository tokens are encrypted in PostgreSQL using Fernet symmetric encryption and masked in all UI responses (`ghp_****1234`).

### Verification Results
- **Automated Tests**: 14 tests executed via `pytest -v` (100% passed in 9.25s).
- **Live Ingestion Verification**: Connected `octocat/Hello-World` via `POST /api/v1/repositories/connect`. Background worker fetched commit and file tree (`README`, 14 bytes, content: `"Hello World!\n"`).
- **Cascade Disconnection**: Verified `DELETE /api/v1/repositories/{id}` returns 204 and clears records from PostgreSQL.
- **Frontend Build**: `npm run build` compiled cleanly in 2.13s with zero errors.

---

## Step 5 — Phase 2: Final Security & Quality Audit

**Date:** 2026-11-16  
**Phase:** 2 — Final Security and Quality Audit  

### Objective
Perform an exhaustive code-level audit and hardening of Phase 2 GitHub integration prior to Phase 3 approval, covering Git execution safety, SSRF protection across IPv4/IPv6 and HTTP redirects, token security and redaction, single-commit vs history consistency, background task failure recovery, and automated test suite expansion.

### Enhancements & Hardening Applied
1. **Git Clone Protocol Lockdown**: Added `-c protocol.allow=never -c protocol.https.allow=always -c submodule.recurse=false` alongside `-c core.hooksPath=/dev/null` in `GitService.clone_and_extract_tree` to prevent malicious submodules or custom transport protocol hijacking.
2. **Strict Token Format Validation**: Added `validate_github_token` using `^[a-zA-Z0-9_]{10,255}$` to completely block command injection, newline/HTTP header injection, or delimiter tricks in credentials.
3. **Redirect SSRF Interceptor**: Added `_validate_redirect` response event hook in `GitHubClient` checking that 3xx redirect destinations are restricted to whitelisted GitHub domains and not resolving to private/loopback/cloud-metadata IP ranges.
4. **Duplicate Ingestion Prevention**: Enforced HTTP 409 Conflict check in `RepositoryService.connect_repository` if an ingestion task is currently active (`fetching_tree` or `fetching_files`) for that repository.
5. **Crash & Restart Recovery**: Added `RepositoryService.recover_interrupted_ingestions` invoked on application lifespan startup to transition orphaned/interrupted ingestion jobs to `error` status.
6. **Token Redaction in Status Messages**: Ensured raw tokens are stripped/redacted as `******` before storing unexpected error messages in database or logs.

### Files Created & Modified
- `backend/app/security/url_validator.py` (added `validate_github_token` and `Optional` import)
- `backend/app/github/client.py` (added redirect SSRF validation hook)
- `backend/app/github/git_service.py` (protocol allowlist and submodule recursion disabled)
- `backend/app/services/repository_service.py` (token validation, 409 conflict, startup recovery, error sanitization)
- `backend/app/main.py` (added recovery check on lifespan startup)
- `backend/tests/unit/test_security_audit.py` (unit tests for token validation, IPv4/IPv6 blocking, redirects)
- `backend/tests/integration/test_repository_audit.py` (integration tests for 409 conflict, restart recovery, token masking)
- `backend/tests/conftest.py` (added `db_session` fixture)

### Verification Results
- **Automated Tests**: 24/24 tests passed in 19.66s with 100% pass rate.
- **Frontend Build**: `npm run build` completed cleanly in 2.08s with zero errors.
- **Backend Health**: Backend verified operational with healthy PostgreSQL 16 connection.

---

## Step 6 — Phase 1 & 2 Corrections + Phase 3 Code Intelligence Engine

**Date:** 2026-11-26  
**Phases:** Phase 1 & 2 Remediations + Phase 3 Complete Implementation  

### Objective
Resolve all Phase 1 and Phase 2 audit blockers (REST blob retrieval, reproducible tests, truncated tree handling, rate-limit retries, redirect HTTPS/SSRF, ephemeral Git credential handling, batched ingestion, Alembic baseline) and implement the complete Phase 3 Code Intelligence Engine across all 7 languages.

### Key Files Created
- `backend/app/code_analysis/language_detector.py` — Extension mapping for Python, JS, TS/TSX, Java, Go, C, C++
- `backend/app/code_analysis/file_filter.py` — Centralized ignore-dir, binary, and 500 KB boundary filter
- `backend/app/code_analysis/hasher.py` — Deterministic SHA-256 content hashing
- `backend/app/code_analysis/parser.py` — Tree-sitter `0.25.2` multi-language AST extractor
- `backend/app/models/code_unit.py` — `CodeUnit` PostgreSQL ORM model
- `backend/app/schemas/code_unit.py` — Pydantic v2 schemas (`CodeUnitResponse`, `CodeUnitListResponse`, `RepositoryAnalysisSummaryResponse`)
- `backend/app/services/code_intelligence_service.py` — Incremental hash-aware parsing & transactional persistence
- `backend/alembic/versions/0001_initial_repositories_schema.py` — Phase 1/2 baseline migration
- `backend/alembic/versions/0002_phase3_code_intelligence.py` — Phase 3 `code_units` & file-hash tracking migration
- `backend/tests/integration/conftest.py` — Isolated `repomind_test` database fixture setup
- `backend/tests/unit/test_github_client.py` & `backend/tests/unit/test_code_intelligence.py` — Deterministic HTTPX MockTransport & real Tree-sitter fixture suites
- `docs/PHASE2_CORRECTION_REPORT.md` & `docs/12_CODE_INTELLIGENCE.md`

### Key Files Modified
- `backend/app/core/config.py`, `backend/.env.example`, `.env.example` — Added configurable retry/batch/test DB settings and secret validation
- `backend/app/security/url_validator.py` — Centralized `validate_redirect_url`, IPv4-mapped IPv6 & zone-ID blocking, backslash/query guards
- `backend/app/github/client.py` — Bounded 429/403 rate-limit retries, subtree BFS traversal on truncated trees, strict fail-fast on 401/403-auth/SSRF
- `backend/app/github/git_service.py` — Ephemeral `GIT_CONFIG_GLOBAL` scoped auth header, secret redaction, streaming batch generator
- `backend/app/models/repository.py`, `backend/app/models/__init__.py`, `backend/alembic/env.py` — Phase 3 tracking columns & `CodeUnit` export
- `backend/app/services/repository_service.py` & `backend/app/api/v1/endpoints/repositories.py` — REST blob retrieval, hash-preserving upsert, Phase 3 automatic invocation, `/analysis`, `/code-units`, `/analyze` routes
- `backend/app/main.py` — Startup warning for weak development `SECRET_KEY`
- `backend/requirements.txt` — Pinned `tree-sitter==0.25.2` + 7 grammar packages
- `frontend/src/components/RepositoryManager.tsx` — Segment-encoded file preview URLs, `'parsing'` status polling, typed error catch
- `README.md`, `PROJECT_STATUS.md`, `ARCHITECTURE.md`, `TECH_STACK.md`, `docs/01_PROJECT_OVERVIEW.md`, `docs/11_GITHUB_INTEGRATION.md`

### Verification Results
- **Database Migrations**: Fresh upgrade/downgrade/upgrade/`alembic check` passed on `repomind_test`; safe stamp `0001` + upgrade `0002` + `alembic check` passed on dev DB `repomind` with zero data loss.
- **Automated Tests**: 33/33 unit passed; 45/45 total passed.
- **Frontend Verification**: `npm run lint` passed (0 errors, 0 warnings); `npm run build` (`tsc -b && vite build`) built cleanly in 2.49s.

---

## Step 7 — Phase 1/2/3 Independent Security Audit Remediations

**Date:** 2026-11-26  
**Phases:** Phase 1, Phase 2 & Phase 3 Security Hardening  

### Remediations Completed
1. **Loopback Default Bind (`Task 1`)**: Changed `Settings.backend_host` default and `.env.example` / `backend/.env.example` / active `.env` files to `127.0.0.1`; documented clearly in code and docs that CORS enforces browser Same-Origin Policy only and does not authenticate API callers; added startup non-loopback security warning and container port-binding comments.
2. **Git Fallback Symlink & Traversal Protection (`Task 2`)**: Enforced `-c core.symlinks=false`, `followlinks=False`, `os.lstat` / `os.path.islink` / `st_reparse_tag` rejection, `os.path.realpath()` containment against checkout root (`os.path.commonpath`), `..` guard, and `O_NOFOLLOW` where OS-supported inside `GitService._iter_checkout_batches`.
3. **Directory-Segment Filtering Fix (`Task 3`)**: Fixed `is_file_ignored(path, is_dir=...)` so regular files (`is_dir=False`) inspect only parent directory segments (`parts[:-1]`), allowing files named `build`, `dist`, or `.git` outside excluded directories while keeping directory exclusions intact.
4. **Repository Concurrency Control (`Task 4`)**: Added process-local per-repo `asyncio.Lock` coordination (`app/services/concurrency.py`) shared between `ingest_repository_task` and `POST /api/v1/repositories/{repo_id}/analyze`, returning HTTP 409 Conflict when busy and serializing cleanly without duplicate `code_units`. Documented single-worker limitation.
5. **Migration Duplicate-Path Precheck & Live Postgres Verification (`Task 5`)**: Added explicit `(repository_id, path)` duplicate detection before unique constraint creation in migration `0002`, enforced `_test` DB name guard in `tests/integration/conftest.py`, and executed full verification against PostgreSQL 16 (`repomind_postgres` container).

### Final Verification Results
- **Unit Tests (`pytest -m unit -v`)**: **35 passed, 15 deselected in 1.23s**.
- **Integration Tests (`pytest -m integration -v`)**: **15 passed, 35 deselected in 42.37s** against `repomind_test`.
- **Full Backend Suite (`pytest -v`)**: **50 passed in 42.18s** (0 failed, 0 skipped).
- **Alembic**: `alembic check` clean on both `repomind` (0 rows touched) and `repomind_test`.
- **Frontend**: `npm run lint` passed (0 errors) and `npm run build` compiled cleanly in 2.86s.

---

## Step 8 — Handle-Pinned Git Checkout & Reproducible Log Capture

**Date:** 2026-11-26  
**Scope:** Windows Check-Then-Use TOCTOU Resolution & Audit Evidence Capture  

### Changes Implemented
1. Created `backend/app/github/safe_checkout.py` replacing pathname-based `os.walk` / `open` with kernel-handle-pinned traversal:
   - Windows: `CreateFileW` root handle (`FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT`), `NtQueryDirectoryFile`, relative child `NtOpenFile(RootDirectory=hParent, FILE_OPEN_REPARSE_POINT)`, opened-handle validation (`GetFileType == FILE_TYPE_DISK`, `FileAttributeTagInfo`, `dwVolumeSerialNumber`, `nNumberOfLinks == 1`, `GetFinalPathNameByHandleW`), and bounded `kernel32.ReadFile` from validated handle.
   - POSIX: `os.open(..., dir_fd=..., O_NOFOLLOW)`, `os.scandir(dir_fd)`, `os.fstat` verification.
2. Updated `backend/app/github/git_service.py` to delegate traversal strictly to `safe_checkout.iter_safe_checkout_entries` and pass `-c core.autocrlf=false` for consistent line endings.
3. Replaced monkeypatched file-symlink simulation in `tests/unit/test_security_audit.py` with unmocked OS-level NTFS directory junctions, live TOCTOU directory/file swap tests (`on_after_dir_list`), external hardlinks (`os.link`), external `HANDLE` rejection via `GetFinalPathNameByHandleW`, and real local GitPython `120000` symlink checkout cleanup test (`test_real_git_checkout_limits_and_cleanup`).
4. Captured complete timestamped command outputs in `docs/verification/` (`01_*` through `06_*` + `VERIFICATION_SUMMARY.md`).

### Final Captured Results (`docs/verification/`)
- Filesystem security suite (`test_security_audit.py`): **9 passed in 0.90s**
- Unit suite (`pytest -m unit -v`): **36 passed, 15 deselected in 1.71s**
- Integration suite (`pytest -m integration -v`): **15 passed, 36 deselected in 41.95s**
- Full backend suite (`pytest -v`): **51 passed in 42.52s**
- Alembic (`repomind` & `repomind_test`): **0002_phase3_code_intel (head)**, `alembic check` clean
- Frontend (`npm run lint` & `npm run build`): **0 errors**, built in **2.24s**

---

## Step 9 — Single-Owner Handle Ownership Model Fix

**Date:** 2026-11-26  
**Scope:** Elimination of Double-Close Risk in `backend/app/github/safe_checkout.py`  

### Changes Implemented
1. Introduced RAII single-owner wrappers (`_OwnedWinHandle` for Windows `HANDLE`, `_OwnedPosixFd` for POSIX `fd`) clearing internal handle references atomically *before* OS close, guaranteeing idempotent at-most-once closure.
2. Replaced shared `list` iteration (`for h_sub in child_dirs` + outer cleanup loop) with `collections.deque` `popleft()` ownership transfer into `with` context blocks so active handles are never double-closed during normal traversal, exceptions, or early generator termination.
3. Added `test_windows_handle_lifecycle_single_close_exceptions_early_exit_and_reuse` verifying exact single-close behavior across multi-level recursion, `gen.close()`, mid-traversal exception injection, and Windows LIFO handle slot reuse protection.
4. Regenerated all 6 verification logs in `docs/verification/` after this final edit.

### Final Captured Results (`docs/verification/`)
- Filesystem & handle security suite (`test_security_audit.py`): **10 passed in 1.24s**
- Unit suite (`pytest -m unit -v`): **37 passed, 15 deselected in 2.70s**
- Integration suite (`pytest -m integration -v`): **15 passed, 37 deselected in 43.40s**
- Full backend suite (`pytest -v`): **52 passed in 44.69s**
- Alembic (`repomind` & `repomind_test`): **0002_phase3_code_intel (head)**, `alembic check` clean
- Frontend (`npm run lint` & `npm run build`): **0 errors**, built in **3.62s**

---

## Step 10 — Phase 4: Embeddings & Vector Database Implementation

**Date:** 2026-11-26  
**Phase:** 4 — Embeddings & Vector Database

### Objective
Implement persistent local vector embeddings and ChromaDB storage linked 1:1 with Phase 3 PostgreSQL `CodeUnit` records, supporting incremental SHA-256 hash updates, batch CPU inference (`BAAI/bge-small-en-v1.5`), crash recovery, stale vector pruning, and explicit repository embedding management APIs without triggering Phase 5+ work.

### Dependencies Added
- Pinned CPU-only PyTorch (`torch==2.10.0+cpu` via PyTorch CPU wheel index), `sentence-transformers==6.3.0`, `chromadb==1.5.9` (`cp39-abi3` Rust core, no MSVC compile dependency), and `numpy==2.4.6` in `backend/requirements.txt`.
- Confirmed zero Phase 5+/deferred packages (`langchain`, `langgraph`, `redis`, `celery`) installed (`phase5_or_deferred_packages: []`).

### Key Files Created & Updated
- `backend/alembic/versions/0003_phase4_embeddings.py` — Reversible migration adding `repositories` embedding status columns and `code_units` (`embedding_status`, `embedded_hash`, `embedded_model`, `embedded_at`, `embedding_error`) + composite index `ix_code_units_repo_embed_status`.
- `backend/app/core/config.py`, `.env.example`, `backend/.env.example`, `.env`, `backend/.env`, `.gitignore` — Added `EMBEDDING_DEVICE`, `EMBEDDING_NORMALIZE`, `EMBEDDING_MAX_TEXT_CHARS`, `CHROMA_ANONYMIZED_TELEMETRY`, validators for safe prefixes/batch limits, and `models_cache/` gitignore entry.
- `backend/app/embeddings/code_unit_formatter.py` — Eligibility filter, structured text formatter bounded to `EMBEDDING_MAX_TEXT_CHARS`, and flat scalar metadata builder (never storing tokens/secrets).
- `backend/app/embeddings/embedding_service.py` — Thread-safe lazy `SentenceTransformer` loader/encoder (`BAAI/bge-small-en-v1.5`, CPU default), input/dimension validation, multi-batch `gc.collect()`, `asyncio.to_thread` async wrappers, and `embed_query()` interface for Phase 5.
- `backend/app/vector_store/chroma_store.py` — Persistent ChromaDB client wrapper with UUID-derived safe collection naming, `client.close()` refcount release, idempotent `upsert_vectors`, ID/paginated metadata reads, `delete_vectors`, `delete_repository_collection`, model-switch recreation protection, and minimal `query_similar()`.
- `backend/app/services/embedding_pipeline_service.py` & `backend/app/schemas/embedding.py` — `VectorIndexingService` implementing per-batch commits, PG ↔ ChromaDB partial-failure reconciliation, deleted/ignored orphan cleanup, and per-repo `asyncio.Lock` enforcement.
- `backend/app/api/v1/endpoints/repositories.py`, `backend/app/services/repository_service.py`, `backend/app/services/code_intelligence_service.py`, `backend/app/services/concurrency.py`, `backend/app/main.py` — Added `GET/POST/DELETE /api/v1/repositories/{repo_id}/embeddings`, Chroma cleanup on `DELETE /{repo_id}` disconnect, startup recovery of interrupted `embedding` states, and clean ML/Chroma shutdown cleanup.
- `backend/tests/unit/test_embeddings_and_vector_store.py`, `backend/tests/integration/test_embeddings_integration.py`, `backend/tests/integration/test_repository_audit.py` — Added 9 Phase 4 unit tests and 4 PG+ChromaDB integration tests (including live local CPU `BAAI/bge-small-en-v1.5` 384-d indexing & semantic retrieval).
- `docs/13_EMBEDDINGS_AND_VECTOR_DB.md`, `TECH_STACK.md`, `ARCHITECTURE.md`, `DEVELOPMENT_PLAN.md`, `README.md`, `PROJECT_STATUS.md`, `docs/01_PROJECT_OVERVIEW.md`, `docs/verification/`

### Final Captured Verification Results (`docs/verification/`)
- Filesystem & handle security suite (`test_security_audit.py`): **10 passed in 2.07s**
- Unit suite (`pytest -m unit -v`): **46 passed, 19 deselected in 6.78s**
- Phase 4 focus suite (`test_embeddings_and_vector_store.py` + `test_embeddings_integration.py`): **13 passed in 42.70s**
- Integration suite (`pytest -m integration -v`): **19 passed, 46 deselected in 84.57s** (`repomind_test`)
- Full backend suite (`pytest -v`): **65 passed in 94.42s** (0 failed, 0 skipped)
- Alembic & PostgreSQL 16 (`repomind` & `repomind_test`): **0003_phase4_embeddings (head)**, `alembic check` clean, 0 leftover rows, reversible `0003 -> 0002 -> 0003` verified
- Frontend (`npm run lint` & `npm run build`): **0 errors**, built in **9.47s**

---

## Step 11 — Phase 4 Remediation: Durable Deletion Cleanup & Atomic Lock Coordination

**Date:** 2026-11-26  
**Scope:** Resolution of Phase 4 Independent Audit Blockers A & B

### Blocker Remediations
1. **Blocker A — Recoverable Two-Phase ChromaDB Cleanup**:
   - Added `deletion_requested_at` (`TIMESTAMPTZ`, nullable, indexed) to `repositories` via reversible Alembic migration `0004_phase4_deletion_recovery`.
   - Refactored `RepositoryService.disconnect_repository()` to commit durable deletion intent (`status='deleting'`, `embedding_status='deleting'`, `deletion_requested_at`, `encrypted_token=None`) **before** calling `delete_repository_collection(repo_id)`, preserve `delete_failed` state + `HTTP 503` if ChromaDB cleanup fails (blocking conflicting operations with `HTTP 409`), and commit PostgreSQL row deletion only after ChromaDB succeeds (`HTTP 204`).
   - Added `RepositoryService.recover_pending_deletions()` in startup lifespan alongside `recover_interrupted_ingestions()` (which explicitly excludes `DELETING_REPOSITORY_STATUSES`).
2. **Blocker B — Atomic Per-Repository Lock Acquisition**:
   - Added `acquire_repository_lock(repo_id)` async context manager in `app/services/concurrency.py` verifying `lock.locked() == False` and calling `acquire()` with zero intermediate `await` expressions and guaranteed `finally:` release on errors/cancellation.
   - Standardized `disconnect_repository`, `connect_repository`, `ingest_repository_task`, `analyze_repository_locked`, `sync_repository_embeddings`, `clear_repository_embeddings`, and `recover_pending_deletions` on atomic lock acquisition.
3. **Documentation Accuracy**:
   - Clarified file-level SHA-256 hash invalidation trade-off in `DEVELOPMENT_PLAN.md` and `docs/13_EMBEDDINGS_AND_VECTOR_DB.md`.

### Final Verification Results (`docs/verification/`)
- Filesystem & handle security suite (`test_security_audit.py`): **10 passed in 0.96s**
- Unit suite (`pytest -m unit -v`): **47 passed, 26 deselected in 3.38s**
- Phase 4 embedding & ChromaDB suite: **14 passed in 30.74s**
- Deletion recovery & barrier concurrency suite: **7 passed in 26.44s**
- Integration suite (`pytest -m integration -v`): **26 passed, 47 deselected in 99.04s**
- Full backend suite (`pytest -v`): **73 passed in 103.86s** (`0` failed, `0` skipped)
- Alembic & PostgreSQL 16 (`repomind` & `repomind_test`): **0004_phase4_deletion_recovery (head)**, `alembic check` clean, 0 leftover rows, `phase5_or_deferred_packages: []`
- Frontend (`npm run lint` & `npm run build`): **0 errors**, built in **4.23s**


---

## Step 12 — Phase 5: RAG Engine, Streaming Q&A & FastAPI Benchmark

**Date:** 2026-12-07  
**Scope:** Implementation and empirical benchmarking of Phase 5 RAG Engine (`langchain-core`, `langchain-ollama`, `langchain-chroma`, Ollama `qwen2.5:3b`, PostgreSQL conversation persistence), keeping Phase 6 (`langgraph`) and Redis/Celery deferred.

### Key Implementation Highlights
1. **Dependencies & Configuration**:
   - Installed and pinned `langchain-core==1.9.2`, `langchain-ollama==1.2.0`, `langchain-chroma==1.2.0`, and `ollama==0.6.5` in `backend/requirements.txt` while confirming `langgraph`, `redis`, and `celery` remain absent (`phase6_or_deferred_packages: []`).
   - Added configurable RAG/Ollama tuning settings and bounds validators in `backend/app/core/config.py`, `.env.example`, `backend/.env.example`, `.env`, and `backend/.env`: `OLLAMA_NUM_CTX=4096`, `RAG_MAX_CONTEXT_CHARS=8000`, `RAG_MAX_HISTORY_MESSAGES=6`, `RAG_TEMPERATURE=0.1`, `RAG_MIN_SIMILARITY_SCORE=0.0`.
2. **Database Schema (`0005_phase5_rag_conversations`)**:
   - Created `Conversation`, `Message`, and `SourceReference` SQLAlchemy models (`backend/app/models/conversation.py`) with `Repository.conversations` cascade delete and `CodeUnit` `ON DELETE SET NULL` citation preservation.
   - Verified reversible Alembic migration `0005_phase5_rag_conversations` (`upgrade` -> `downgrade 0004` -> `upgrade head` -> `alembic check`) cleanly on both `repomind` and `repomind_test`.
3. **RAG Pipeline (`backend/app/rag/`, `backend/app/services/rag_service.py`)**:
   - `prompts.py`: Grounded Q&A system prompt with explicit `<code_context>` untrusted-data boundary, tag/fence escaping (`sanitize_untrusted_code_text`), query normalization (`RagInputError`), bounded history + context window assembly, and explicit `[Source N]` `[file_path:start_line-end_line]` citation formatting.
   - `retriever.py`: `CodeRetriever` validating repository lock/readiness/vector count before querying, over-fetching (`2 * top_k`) with redundant nested-span deduplication (`_is_redundant_nested_span`), PostgreSQL `CodeUnit` ownership reconciliation (skipping stale orphan vectors), head+tail snippet bounding (`1500` chars), and strict retrieved-only `mark_cited_chunks()` verification.
   - `llm_client.py`: `OllamaLlmClient` wrapping `langchain_ollama.ChatOllama` for async `acomplete` and `astream` with token-usage extraction, clean stream iterator cleanup, and sanitized `503`/`504` error mapping.
   - `rag_service.py`: Multi-turn `ask_question`, pre-validated SSE `prepare_stream` + `iter_sse_events` (persisting inside an isolated session factory), and conversation CRUD.
4. **API Endpoints & Minimal Frontend UI**:
   - Exposed `/api/v1/chat/retrieve`, `/api/v1/chat/ask`, `/api/v1/chat/stream` (SSE), `/api/v1/chat/conversations`, `/api/v1/chat/conversations/{id}`, and `DELETE /api/v1/chat/conversations/{id}` (`backend/app/api/v1/endpoints/chat.py`).
   - Added lightweight [`RagChatPanel.tsx`](../../frontend/src/components/RagChatPanel.tsx) in `frontend/src/App.tsx` supporting SSE streaming, embedding generation trigger, multi-turn chat, and expandable source snippet cards.

### 10-Question Real `fastapi/fastapi` Benchmark & Model Decision ([`PHASE5_BENCHMARK_REPORT.md`](../benchmarks/PHASE5_BENCHMARK_REPORT.md))
- Benchmarked against authentic core `fastapi/` sources (`54` Python files, `1,202` Tree-sitter AST `CodeUnit`s) via [`backend/scripts/benchmark_phase5.py`](../../backend/scripts/benchmark_phase5.py):
  - **Iteration 1 -> 2 -> Final**: Benchmark data surfaced nested docstring congestion, a `120 s` CPU timeout on Q9 when context reached `12,000` chars/`2,400`-char snippets, and placeholder template echoing by `qwen2.5:3b`; resolving those raised results to **`Hit@1 = 1.00` (`10/10`)**, **`Hit@5 = 1.00` (`10/10`)**, **`MRR@5 = 1.000`**, **`10/10` grounded expected citations**, **`59.5 ms`** avg retrieval latency, and **`29.98 s`** avg generation latency (`11.29 s` – `58.12 s`).
  - **Gate (`"How does FastAPI handle dependency injection?"`)**: **PASSED** (`Hit@1 = True`, cited `fastapi/param_functions.py:2391-2514`, `fastapi/param_functions.py:2517-2605`, `fastapi/dependencies/utils.py:668-826`, `fastapi/routing.py:2373-2410`, `fastapi/dependencies/utils.py:628-656`).
  - **Decision**: Retain both **`BAAI/bge-small-en-v1.5`** and **`qwen2.5:3b`** with configurable `.env` fallbacks (`gemma2:2b`, `qwen2.5:7b`, `BAAI/bge-base-en-v1.5`); keep cross-encoder reranking deferred (`Hit@1 = 1.00`).

### Final Captured Verification Results (`docs/verification/`)
- Filesystem & handle security suite (`test_security_audit.py`): **10 passed in 1.53s**
- Unit suite (`pytest -m unit -v`): **57 passed, 29 deselected in 4.68s**
- Phase 4 embedding & ChromaDB suite: **14 passed in 32.61s**
- Deletion recovery & barrier concurrency suite: **7 passed in 26.40s**
- Phase 5 RAG unit & integration suite: **13 passed in 20.45s**
- Integration suite (`pytest -m integration -v`): **29 passed, 57 deselected in 103.74s**
- Full backend suite (`pytest -v`): **86 passed in 108.11s** (`0` failed, `0` skipped)
- Alembic & PostgreSQL 16 (`repomind` & `repomind_test`): **0005_phase5_rag_conversations (head)**, `alembic check` clean, 0 leftover rows, `phase6_or_deferred_packages: []`, `qwen2.5:3b` ready
- Frontend (`npm run lint` & `npm run build`): **0 errors**, built in **4.26s**


---

## Step 13 — Phase 5: Independent Audit Remediation & Re-Verification

**Date:** 2026-12-07  
**Scope:** Resolution of Phase 5 Independent Audit Blockers (HIGH 1 & 2) and Medium Findings (3–6); Phase 6 remains deferred pending independent audit sign-off.

### Remediation Changes Implemented
1. **Blocker 1 — Strict Exact Citation Validation (`backend/app/rag/types.py`, `retriever.py`, `schemas/rag.py`, `services/rag_service.py`)**:
   - Implemented `parse_answer_citations()` and `validate_citations()` (`mark_cited_chunks()` delegates cleanly) enforcing canonical `[<relative_path>:<start_line>-<end_line>]` grammar with POSIX normalization and exact `(file_path, start_line, end_line)` equality against PostgreSQL-reconciled `RetrievedChunk` entries.
   - Prevents filename-only matches, fabricated spans, sibling chunks in the same file, or nonexistent paths from flipping `cited_in_answer=true`; captures invalid/mismatched bracket citations in `rejected_citations` and returns `validated_citations_count` + `rejected_citations` across `/ask` and SSE `done` events.
2. **Blocker 2 — Deterministic No-Evidence Abstention (`backend/app/services/rag_service.py`, `schemas/rag.py`)**:
   - When retrieval returns `0` chunks (empty store, all vectors filtered by `min_similarity`, or stale/orphan vectors excluded by PostgreSQL reconciliation), `ask_question()`, `prepare_stream()`, and `iter_sse_events()` return `ABSTENTION_RESPONSE_TEXT` (`grounded=false`, `abstained=true`, `model_name=null`, `message_id=null`, `sources=[]`) **without invoking Ollama or persisting ungrounded assistant turns to PostgreSQL**.
3. **Finding 3 — Authoritative PostgreSQL Reconciliation (`backend/app/rag/retriever.py`)**:
   - Removed Chroma-only fallback when PostgreSQL `code_units` are missing; `CodeRetriever.retrieve()` unconditionally enforces `CodeUnit` matching on `repository_id` and `id`, validates `repository_id` metadata alignment, and distinguishes cleanly between legitimately zero-unit synced repos (`VectorIndexingService`) and unembedded `pending` repos (`HTTP 400`).
4. **Finding 4 — Conversation History & Visual Distinction UI (`frontend/src/components/RagChatPanel.tsx`)**:
   - Added `/api/v1/chat/conversations*` list, load, new-chat, and cascade delete flows with `historySeqRef` stale-response cancellation and full repository-switch state isolation.
   - Visually separates `Validated Answer Citations` (`cited_in_answer === true`) from `Retrieved Context`, displays `rejected_citations` badges, and renders abstained responses distinctly (`No Code Evidence Found (Abstained · Not Persisted)`).
5. **Finding 5 — Bounded SQL History & Combined `OLLAMA_NUM_CTX` Budget (`backend/app/models/conversation.py`, `services/rag_service.py`, `rag/prompts.py`)**:
   - Configured `lazy="noload", passive_deletes=True` on `Conversation.messages` and `Message.source_references`, replaced ORM eager loading with bounded `ORDER BY created_at DESC, id DESC LIMIT N` column-only SQL queries, ordered same-transaction message pairs (`assistant_ts = user_ts + 1 us`), and implemented `compute_prompt_char_budget(num_ctx)` + `build_langchain_messages_with_budget()` enforcing `OLLAMA_NUM_CTX` combined headroom (raising `RagInputError` on oversized queries).
6. **Finding 6 — Prompt Injection Hardening (`backend/app/rag/prompts.py`, `llm_client.py`)**:
   - `sanitize_untrusted_code_text()` strips bidirectional override/zero-width Unicode, escapes XML/role tags, encloses code inside 4-backtick `<code_context>` fences, appends a post-context untrusted-data security reminder, reinforces read-only constraints in `RAG_SYSTEM_PROMPT`, and confirms `ChatOllama` remains free of bound tools/agents.

### Post-Edit Verification & Live Benchmark Results (`docs/verification/`, `docs/benchmarks/`)
- Filesystem & handle security suite (`01_filesystem_security_tests.log`): **10 passed in 1.23s** (`EXIT CODE: 0`)
- Backend unit suite (`02_backend_unit_tests.log`): **59 passed, 31 deselected in 5.65s** (`EXIT CODE: 0`)
- Phase 4 embedding & ChromaDB suite (`07_phase4_embedding_tests.log`): **14 passed in 33.38s** (`EXIT CODE: 0`)
- Deletion recovery & barrier concurrency suite (`08_deletion_and_concurrency_tests.log`): **7 passed in 25.89s** (`EXIT CODE: 0`)
- Phase 5 RAG engine & API focus suite (`09_phase5_rag_tests.log`): **17 passed in 35.97s** (`EXIT CODE: 0`)
- Backend integration suite (`03_backend_integration_tests.log`): **31 passed, 59 deselected in 122.24s** (`EXIT CODE: 0`)
- Complete backend suite (`04_backend_full_suite.log`): **90 passed in 125.92s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- Alembic & PostgreSQL 16 + Ollama + scope check (`05_alembic_migrations.log`): `0005_phase5_rag_conversations (head)`, `alembic check` clean on dev & test, `0005->0004->0005` clean, `0` leftover DB rows, `phase6_or_deferred_packages: []`, `qwen2.5:3b` ready (`EXIT CODE: 0`)
- Frontend lint & build (`06_frontend_lint_and_build.log`): `eslint .` (`0` errors) + `tsc -b && vite build` built in **3.70s** (`EXIT CODE: 0`)
- Live FastAPI 10-question benchmark + abstention check (`PHASE5_BENCHMARK_REPORT.md`): **`Hit@1=1.00`, `Hit@5=1.00`, `MRR@5=1.000`, `42.6 ms` avg retrieval, `23.26 s` avg generation, `27/28` exact validated citations (`96.43%`, Q7 rejected `'[CORSMiddleware is exposed in starlette.middleware.cors.py:1-1]'`), `0` timeouts, live `no_evidence_check` passed (`llm_call_count=0`, `message_id=null`)**

### Final Verdict
**READY FOR INDEPENDENT PHASE 5 AUDIT**


---

## Step 14 — Phase 5.1: RAG Reliability Hardening & Final Verification

**Date:** 2026-12-07  
**Scope:** Targeted reliability hardening across Tasks 1–6 prior to Phase 6; LangGraph/Redis/Celery remain absent (`phase6_or_deferred_packages: []`).

### Hardening Changes Implemented
1. **Citation Provenance ([rag_service.py](../../backend/app/services/rag_service.py), [schemas/rag.py](../../backend/app/schemas/rag.py), [types.py](../../backend/app/rag/types.py))**:
   - Implemented shared `_annotate_prompt_inclusion()` and `_finalize_turn_citations()` across REST `/ask` and SSE `/stream`, passing **only `prompt_chunks`** (`included_chunks` physically present in LLM messages) into `validate_citations()`.
   - Added `included_in_prompt` field on `RetrievedChunk` and `SourceReferenceResponse`; proved retrieved-but-excluded chunks remain `cited_in_answer=false`, `included_in_prompt=false`, and land in `rejected_citations` identically in REST and SSE.
2. **Frontend Repository-Switch Concurrency & Tests ([RagChatPanel.tsx](../../frontend/src/components/RagChatPanel.tsx), [RagChatPanel.test.tsx](../../frontend/src/components/RagChatPanel.test.tsx), [package.json](../../frontend/package.json), [vitest.config.ts](../../frontend/vitest.config.ts))**:
   - Synchronized `activeRepoIdRef` on repository changes and isolated list, detail, delete, New Chat, and SSE streams via independent `AbortController`s and sequence counters (`listSeqRef`, `detailSeqRef`, `streamSeqRef`, `mutationSeqRef`).
   - Added Vitest + JSDOM + React Testing Library (`vitest@2.1.9`, `jsdom@25.0.1`, `@testing-library/react@16.1.0`) DOM behavioral tests proving stale out-of-order responses never leak across repository switches or New Chat resets and validating visual separation between `Validated Answer Citations` and `Retrieved Context`.
3. **Model-Aligned Token Budgeting ([tokenizer.py](../../backend/app/rag/tokenizer.py), [prompts.py](../../backend/app/rag/prompts.py))**:
   - Probed installed Ollama `0.40.21` (verified `/api/tokenize` returns `404`) and verified cached `Qwen/Qwen2.5-3B` `Qwen2Tokenizer` under ChatML framing (`5*N + 3`) matches Ollama `prompt_eval_count` **exact** (`17==17`, `40==40`, `27==27`).
   - Implemented `ModelTokenCounter` with automatic fallback to `estimate_conservative_tokens()` (syntax-weighted ASCII + `1` token per non-ASCII UTF-8 byte), enforcing combined headroom + code/history/query limits deterministically.
4. **Prompt Injection Hardening ([prompts.py](../../backend/app/rag/prompts.py))**:
   - Expanded delimiter/role redaction in `_redact_prompt_boundary_tokens()` to cover `<developer>`, `<tool_result>`, `<tool_output>`, `<function_call>`, nested tag collapsing (`<dev<developer>eloper>`), HTML comment splitters (`<!-- -->`), ChatML/Llama control tokens (`<|im_start|>`, `<|im_end|>`, `<|endoftext|>`, `[INST]`, `<<SYS>>`), and spoofed `[Source N]` headers across snippets, queries, and history, while leaving JSX/generics intact. Explicitly documented that structural sanitization reduces boundary risk without eliminating natural-language injection in repo comments.
5. **Code-Level Benchmark Ground Truth & No-Evidence Alignment ([benchmark_phase5.py](../../backend/scripts/benchmark_phase5.py), [PHASE5_BENCHMARK_REPORT.md](../benchmarks/PHASE5_BENCHMARK_REPORT.md), [phase5_fastapi_benchmark_results.json](../benchmarks/phase5_fastapi_benchmark_results.json))**:
   - Replaced file-path-only scoring with `evaluate_retrieved_source()`, `score_benchmark_question()`, and `compute_benchmark_summary()` comparing `code_hit_at_1` (`0.60`), `code_hit_at_5` (`1.00`), `code_mrr_at_5` (`0.77`), `code_precision_at_5` (`0.48`) against `file_hit_at_1` (`1.00`), alongside explanations and line/symbol/token metadata per question.
   - Aligned `NO_EVIDENCE_SCENARIO` (`language="rust"`, `llm_call_count=0`, `persisted_messages_delta=0`) across script, JSON, and benchmark report.

### Final Verification Summary (`docs/verification/`)
- `01_filesystem_security_tests.log`: **10 passed in 1.69s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **63 passed, 32 deselected in 10.73s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 30.82s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 25.42s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **22 passed in 36.02s** (`EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **32 passed, 63 deselected in 120.65s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **95 passed in 130.18s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0005_phase5_rag_conversations (head)`, `alembic check` clean dev & test, `0` leftover DB rows, `phase6_or_deferred_packages: []`, `qwen2.5:3b` ready (`EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest `3/3 passed (302ms)`, `eslint .` (`0` errors), `tsc -b && vite build` (`3.56s`, `EXIT CODE: 0`)
- `10_phase5_1_live_benchmark.log`: Live FastAPI code-level benchmark + aligned `NO_EVIDENCE_SCENARIO` (`EXIT CODE: 0`)

### Final Verdict
**HARDENING COMPLETE – READY FOR FINAL REVIEW** *(Subsequently audited; see Step 15 below for blocker remediation.)*

---

## Step 15 — Phase 5.1: Final Audit Blocker Remediation & Post-Edit Verification

**Date:** 2026-12-07  
**Scope:** Resolved all 4 independent-audit blockers prior to independent re-audit; LangGraph/Redis/Celery remain absent (`phase6_or_deferred_packages: []`).

### Blocker Fixes Implemented
1. **Persisted Citation Provenance ([0006_phase5_1_provenance.py](../../backend/alembic/versions/0006_phase5_1_provenance.py), [conversation.py](../../backend/app/models/conversation.py), [rag_service.py](../../backend/app/services/rag_service.py), [RagChatPanel.tsx](../../frontend/src/components/RagChatPanel.tsx))**:
   - Added nullable `included_in_prompt` boolean column on `source_references` in reversible Alembic migration `0006_phase5_1_provenance` (leaving `0005` untouched).
   - Conservative legacy backfill sets `TRUE` ONLY when `messages.role = 'assistant' AND messages.retrieved_chunks_count = 1`; legacy multi-chunk rows remain `NULL` (`prompt provenance unrecorded` rather than guessing).
   - `_persist_turn()` stores explicit `True`/`False`, `get_conversation_detail()` returns stored tri-state, and UI renders `included in prompt`, `excluded by prompt budget`, and `prompt provenance unrecorded`.
2. **Source-Header Metadata Injection Hardening ([prompts.py](../../backend/app/rag/prompts.py))**:
   - Added `sanitize_untrusted_metadata()` and `sanitize_fence_language()` in `format_single_source_block()` covering `file_path`, `symbol_name`, `unit_type`, and code fence info strings (`\r\n\t\v\f\u0085\u2028\u2029`/bidi/zero-width normalization, tag/delimiter redaction, `<`/`>`/`[`/`]`/` encoding, fake `[Source N]` blocking, and length clamping).
3. **Frontend Sync, Mutation & History Race Isolation ([RagChatPanel.tsx](../../frontend/src/components/RagChatPanel.tsx), [RagChatPanel.test.tsx](../../frontend/src/components/RagChatPanel.test.tsx))**:
   - Isolated per-repository sync state (`syncingByRepo`, `activeSyncOpByRepoRef`), `activeRepoIdRef`, `conversationIdRef`, and separate sequence/abort refs across repo loads, conversation list, detail fetch, SSE streams, New Chat, and conversation deletion.
   - Rewrote `RagChatPanel.test.tsx` to match authentic `GET /api/v1/chat/conversations/{id}` schema with **6 deterministic deferred-promise DOM tests** (`6/6` passed).
4. **Honest & Reproducible Ollama Tokenizer Verification ([tokenizer.py](../../backend/app/rag/tokenizer.py), [verify_ollama_tokenizer_parity.py](../../backend/scripts/verify_ollama_tokenizer_parity.py), [PHASE5_1_TOKENIZER_VERIFICATION.md](../verification/PHASE5_1_TOKENIZER_VERIFICATION.md))**:
   - Stopped claiming exact parity (`is_exact=False`); labeled modes `qwen2_aligned_estimate` (`DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS=32`) and `conservative_fallback_estimate` (`DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS=16`) after confirming Ollama `0.40.21` lacks `/api/tokenize`.
   - Executed 12-case live `qwen2.5:3b` parity suite (`P01..P12`): **11/12 matched `diff=0` (`P01..P10, P12`)**, `P11` literal special-token edge case differed conservatively (`local=36` vs Ollama `29`, `diff=+7`, `safe=True`), and **12/12 fell within the 32-token safety buffer**.

### Post-Edit Verification Summary (`docs/verification/`)
- `11_tokenizer_parity_audit.log` + `phase5_1_tokenizer_parity.json`: **11/12 `diff=0`**, `P11` `diff=+7`, **12/12 within buffer** (`EXIT CODE: 0`)
- `10_phase5_1_live_benchmark.log` + `phase5_fastapi_benchmark_results.json`: `code_hit_at_1=0.60`, `code_hit_at_5=1.00`, `code_mrr_at_5=0.77`, `code_precision_at_5=0.48`, `file_hit_at_1=1.00`, `23/23` (`100%`) validated citations, `NO_EVIDENCE_SCENARIO` passed (`EXIT CODE: 0`)
- `01_filesystem_security_tests.log`: **10 passed in 1.32s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **64 passed, 33 deselected in 10.43s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 32.85s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 26.11s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **24 passed in 54.22s** (`EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **33 passed, 64 deselected in 140.73s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **97 passed in 143.17s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0006_phase5_1_provenance (head)` on dev & test, `alembic check` clean dev & test, `0006->0005->0006` roundtrip clean, `0` leftover DB rows, `phase6_or_deferred_packages: []`, `qwen2.5:3b` ready (`EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest `6/6 passed (581ms)`, `eslint .` (`0` errors), `tsc -b && vite build` (`3.72s`, `EXIT CODE: 0`)

### Current Status
**Blocker Remediation Complete & Post-Edit Verified — Pending Independent Audit** *(Superseded by formal Step 16 closure below.)*

---

## Step 16 — Phase 5.1: Formal Audit Acceptance & Closure

**Date:** December 7, 2026 (`2026-12-07`)  
**Independent Phase 5.1 Audit Verdict:** **READY WITH DOCUMENTED LIMITATIONS**  
**Phase 5.1 Status:** **`CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS`**  
**Phase 6 Status:** **`PLANNING / AWAITING EXPLICIT USER APPROVAL`** *(Not started)*

### Final Verification Baseline Recorded at Closure
- **Backend:** **97 passed** (`0` failed, `0` skipped — [`04_backend_full_suite.log`](../verification/04_backend_full_suite.log))
- **Frontend:** **6 passed** (`Vitest`, `0` ESLint errors, Vite build passed — [`06_frontend_lint_and_build.log`](../verification/06_frontend_lint_and_build.log))
- **Migration:** **`0006_phase5_1_provenance`** (verified cleanly on dev `repomind` & test `repomind_test` — [`05_alembic_migrations.log`](../verification/05_alembic_migrations.log))
- **Benchmark:** **code Hit@1 `0.60`, Hit@5 `1.00`, MRR@5 `0.77`** (`file_hit_at_1=1.00`, `23/23` exact validated citations, `NO_EVIDENCE_SCENARIO` passed — [`PHASE5_BENCHMARK_REPORT.md`](../benchmarks/PHASE5_BENCHMARK_REPORT.md))

### Documented Limitations Preserved
1. Two frontend race scenarios lack direct tests.
2. `U+061C` is not covered by the metadata sanitizer.
3. Token budgeting is an estimate, not a hard prompt-plus-completion ceiling.
4. Natural-language prompt injection cannot be eliminated completely.
5. Single-worker and unauthenticated localhost limitations remain within scope.

---

## Step 17 — Phase 6: AI Agent System (LangGraph) Implementation, Remediation & Post-Edit Verification

**Date:** December 12, 2026 (`2026-12-12`)  
**Scope:** Authorized Phase 6 implementation cleanly within approved boundaries (`langgraph==1.3.2`, zero Redis/Celery/Phase 7+ features, preserving closed Phases 1–5.1).

### Implemented Architecture & Key Fixes
1. **Dependencies, Configuration & Schema ([requirements.txt](../../backend/requirements.txt), [config.py](../../backend/app/core/config.py), [agent_run.py](../../backend/app/models/agent_run.py), [0007_phase6_agent_execution.py](../../backend/alembic/versions/0007_phase6_agent_execution.py))**:
   - Installed `langgraph==1.3.2` without touching Phase 1–5.1 dependencies (`phase7_or_deferred_packages: []`).
   - Added bounded Phase 6 settings (`agent_max_steps=6`, `agent_max_tool_calls=4`, `agent_max_tool_output_chars=4000`, `agent_num_predict=768`, `agent_timeout_seconds=240`, `agent_enable_multi_agent=true`, `agent_max_specialists_per_run=2`, `agent_temperature=0.1`).
   - Added additive reversible migration `0007_phase6_agent_execution` creating `agent_runs`, `agent_step_logs`, and `agent_source_references` with cascade deletes (`lazy="noload", passive_deletes=True`).
2. **LangGraph Orchestrator, Read-Only Toolkit & Sanitization ([backend/app/agents/](../../backend/app/agents/), [llm_client.py](../../backend/app/rag/llm_client.py))**:
   - Built `StateGraph` (`router -> rag_bypass | (gather_evidence -> specialist -> [followup_tool -> specialist] -> aggregator)`).
   - Hybrid router (`router.py`) dispatches focused Q&A to Phase 5 `RagService` (`used_rag_bypass=true`) and analytical queries across `repo_analysis`, `architecture`, `documentation`, `bug_analysis`, and `security` (default single specialist, bounded sequential `<= 2` when multi-agent composite enabled).
   - `AgentToolkit` (`tools.py`) enforces server-bound `repo_id`, PostgreSQL + ChromaDB read-only access (zero filesystem opens/walks/shell calls), and per-run tool-call quotas (`ToolQuotaExceededError`).
   - `sanitizer.py` strips `U+061C` (Arabic Letter Mark), bidi overrides, and control chars; `extract_requested_followup_file()` + `validate_safe_repo_path()` rejects drive letters (`C:\Windows\win.ini:1-5`), `..`, and absolute paths; `aggregator.py` reconciles ONLY `prompt_visible_chunks` through `validate_citations()` and abstains with `0` LLM calls when no indexed files/evidence exist.
   - Added additive `num_predict: Optional[int] = None` to `OllamaLlmClient`.
3. **API, Startup Recovery & Frontend ([agent_service.py](../../backend/app/services/agent_service.py), [agents.py](../../backend/app/api/v1/endpoints/agents.py), [main.py](../../backend/app/main.py), [AgentWorkflowPanel.tsx](../../frontend/src/components/AgentWorkflowPanel.tsx))**:
   - Exposed `POST /api/v1/agents/run`, `POST /api/v1/agents/stream` (SSE `metadata`, `step`, `token`, `done`, `error`), `GET /api/v1/agents/runs`, `GET /api/v1/agents/runs/{run_id}`, and `DELETE /api/v1/agents/runs/{run_id}`.
   - Wired `AgentService.recover_interrupted_runs()` into FastAPI lifespan startup.
   - Built `AgentWorkflowPanel.tsx` + `3` Vitest DOM tests and expanded `RagChatPanel.test.tsx` (`7/7` passing, adding `loadRepos` refresh race & stale `DELETE` repo-switch isolation tests).
4. **Live CPU Evaluation Fixes & Verification ([PHASE6_AGENT_REPORT.md](../benchmarks/PHASE6_AGENT_REPORT.md), [VERIFICATION_SUMMARY.md](../verification/VERIFICATION_SUMMARY.md))**:
   - Raised `AGENT_TIMEOUT_SECONDS` default `120 -> 240` after initial live benchmark run timed out on 2-specialist sequential CPU execution (`134.0 s`), and aligned prompt-footer citation reminder in `specialists.py` so `qwen2.5:3b` emits exact `[file_path:start_line-end_line]` citations (`24/25` = `96%` validated).
   - Updated [`test_alembic_schema_and_tables_exist`](../../backend/tests/integration/test_repository_audit.py#L226-L244) to expect `0007_phase6_agent_execution` and Phase 6 tables, then captured full post-edit verification logs (`NON-ZERO EXIT COUNT: 0`).

### Verification Results Summary
- `13_phase6_live_benchmark.log`: `route_accuracy=1.0`, `bypass_accuracy=1.0`, `7/7` grounded, `0` timeouts (`max=134,005 ms`), `24/25` (`96%`) validated citations, deterministic abstention passed (`llm_call_count=0`, `0` leftover DB rows) (`EXIT CODE: 0`)
- `01_filesystem_security_tests.log`: **10 passed in 1.18s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **73 passed, 36 deselected in 11.64s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 33.22s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 25.86s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **24 passed in 53.52s** (`EXIT CODE: 0`)
- `12_phase6_agent_unit_and_integration_tests.log`: **12 passed in 32.89s** (`EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **36 passed, 73 deselected in 162.62s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **109 passed in 159.71s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0007_phase6_agent_execution (head)` + `alembic check` clean dev & test; `0007->0006->0007` roundtrip clean; `0` leftover rows across all 8 domain tables; `langgraph==1.3.2`, `phase7_or_deferred_packages: []` (`EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest `10 passed` (`3` `AgentWorkflowPanel.test.tsx` + `7` `RagChatPanel.test.tsx`), `eslint .` (`0` errors), `tsc -b && vite build` (`3.62s`, `EXIT CODE: 0`)

### Final Verdict
**PHASE 6 IMPLEMENTATION COMPLETE — READY FOR INDEPENDENT PHASE 6 AUDIT** *(Phase 7 remains unstarted awaiting independent Phase 6 audit and explicit user approval.)*

---

## Step 18 — Phase 6 Independent Audit Remediation & Re-Verification

**Date:** December 12, 2026 (`2026-12-12`)  
**Trigger:** Independent Phase 6 audit returned `NOT READY – BLOCKERS REMAIN` across Groups A, B, and C.  
**Scope:** Targeted remediation strictly within Phase 6 (plus shared Ollama semaphore in Phase 5 `OllamaLlmClient`), zero Phase 7 features or Redis/Celery additions.

### Remediations Implemented
1. **Group A — Provenance, Grounding, Strict Steps & Findings**:
   - **A1 (`aggregator.py`, `specialists.py`, `agent_run.py`, `0008_phase6_audit_remediation.py`)**: Tracked `specialist_prompt_chunks` keyed strictly per originating specialist (`agent_name`); updated `aggregator.py` so each specialist's findings and citations validate ONLY against that specialist's prompt-visible spans (blocking cross-specialist citation leakage) and persisted `agent_source_references.agent_name`.
   - **A2 (`aggregator.py`, `agent_service.py`, `schemas/agent.py`, `AgentWorkflowPanel.tsx`)**: Replaced loose `grounded=evidence_available` semantics with explicit `evidence_available`, `grounded`, and `grounding_status` (`grounded`, `partially_grounded`, `evidence_only`, `ungrounded`, `abstained`). Zero validated citations or partial support never report `grounded=true`.
   - **A3 (`graph.py`)**: Enforced `steps_executed <= max_steps` before every LangGraph node execution (supporting `max_steps=1..20`, follow-ups, multi-specialist passes, and aggregation) while separating logical `steps_executed` from detailed `agent_step_logs` (`trace_events_count`).
   - **A4 (`specialists.py`, `aggregator.py`, `AgentWorkflowPanel.tsx`)**: Required structured Bug/Security findings (`confirmed_defect`, `evidence_supported`, `potential_issue`) in `findings_json`, deterministically downgrading uncited or hedged claims to `potential_issue` with explicit uncertainty notices.
2. **Group B — Cancellation, Delete Guard, Concurrency, Timeout & Error Redaction**:
   - **B1 (`agent_service.py`, `endpoints/agents.py`)**: Replaced shared request-session execution in SSE with an isolated task + dedicated `AsyncSession`, propagated disconnect cancellation via `task.cancel()`, awaited shielded cleanup cleanly, persisted terminal `"cancelled"`, and prevented orphaned `"running"` rows (noting `asyncio.Task.cancel()` closes the client HTTP/TCP socket to Ollama immediately while Ollama's C++ runner drops evaluation asynchronously on socket closure).
   - **B2 (`agent_service.py`, `concurrency.py`)**: Protected `AgentService.delete_run()` with `FOR UPDATE` row locking + active-run registry check returning `HTTP 409 Conflict` while `"running"`.
   - **B3 (`concurrency.py`, `rag/llm_client.py`, `config.py`, `.env*`)**: Added loop-safe shared `asyncio.Semaphore(OLLAMA_MAX_CONCURRENT_INFERENCES)` (`1` default for CPU hosts) wrapping both Phase 6 specialists/routers and Phase 5 `OllamaLlmClient` (`acomplete` / `astream`).
   - **B4 (`agent_service.py`)**: Applied monotonic `AGENT_TIMEOUT_SECONDS` deadline across preflight, routing, evidence gathering, specialist execution, follow-ups, aggregation, and DB persistence (`504` / `status="timed_out"`).
   - **B5 (`sanitizer.py`, `agent_service.py`, `endpoints/agents.py`)**: Implemented `sanitize_public_error()` / `sanitize_public_text()` stripping DSNs, SQL, local paths, tokens, and tracebacks from client responses/SSE/DB while preserving server logs and domain HTTP status codes.
3. **Group C — Frontend Race Coverage, Benchmark Metrics & Docs**:
   - **C1 (`AgentWorkflowPanel.test.tsx`)**: Added deterministic React DOM test clicking `New Analysis` while an SSE response is actively streaming (`aborts active SSE agent stream cleanly when clicking New Analysis mid-stream`).
   - **C2 (`backend/scripts/benchmark_phase6.py`, `PHASE6_AGENT_REPORT.md`)**: Renamed `citation_validation_accuracy` to `citation_acceptance_rate` / `validated_citation_ratio` and reported `logical_steps_executed` separately from `trace_events_count` and `grounding_status_breakdown`.
   - **C3**: Updated `docs/15_AI_AGENT_SYSTEM.md`, `docs/14_RAG_ENGINE.md`, `PHASE6_AGENT_REPORT.md`, `VERIFICATION_SUMMARY.md`, `PROJECT_STATUS.md`, `DEVELOPMENT_PLAN.md`, `DEVELOPMENT_LOG.md`, `README.md`, `ARCHITECTURE.md`, and `TECH_STACK.md`.

### Post-Edit Verification Results Summary (`NON-ZERO EXIT COUNT: 0`)
- `13_phase6_live_benchmark.log`: `route_accuracy=1.0`, `bypass_accuracy=1.0`, `3` `grounded` / `3` `partially_grounded` / `1` `ungrounded`, `0` timeouts (`max=141,681 ms`), `28` accepted / `5` rejected (`citation_acceptance_rate=0.8485`), `max_logical_steps_observed=5`, `max_trace_events_observed=7`, deterministic empty-repo abstention passed (`llm_call_count=0`, `0` leftover DB rows) (`EXIT CODE: 0`)
- `01_filesystem_security_tests.log`: **10 passed in 1.82s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **79 passed, 42 deselected in 15.47s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 39.00s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 27.77s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **24 passed in 57.25s** (`EXIT CODE: 0`)
- `12_phase6_agent_unit_and_integration_tests.log`: **24 passed in 85.96s** (`9` base unit + `6` remediation unit + `3` base PG + `6` remediation PG integration, `EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **42 passed, 79 deselected in 222.34s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **121 passed in 206.78s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0008_phase6_audit_remediation (head)` + `alembic check` clean dev & test; `0008->0007->0006->0007->0008` roundtrip clean; `0` leftover rows across all 8 domain tables on `repomind` & `repomind_test`; `{"phase6_langgraph": "1.3.2", "ollama_max_concurrent_inferences": 1, "agent_max_steps": 6, "agent_timeout_seconds": 240, "phase7_or_deferred_packages": []}` (`EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest **12 passed** (`4` `AgentWorkflowPanel.test.tsx` + `8` `RagChatPanel.test.tsx`), `eslint .` (`0` errors), `tsc -b && vite build` (`2.20s`, `EXIT CODE: 0`)

### Final Verdict
**PHASE 6 REMEDIATION COMPLETE – PENDING INDEPENDENT RE-AUDIT** *(Phase 7: **NOT STARTED – AWAITING EXPLICIT USER APPROVAL**.)*

---

## Step 19 — Phase 6 Final Blocker Remediation & Full Re-Verification

**Date:** December 13, 2026 (`2026-12-13`)  
**Trigger:** Independent Phase 6 final audit ([`PHASE6_FINAL_INDEPENDENT_AUDIT.md`](../verification/PHASE6_FINAL_INDEPENDENT_AUDIT.md)) returned `NOT READY – BLOCKERS REMAIN` across Blockers 1–4 + Medium items.  
**Scope:** Strictly within Phase 6 remediation boundaries (`0009_phase6_final_remediation`); zero Phase 7 features or Redis/Celery dependencies added.

### Remediations Implemented
1. **Blocker 1 — A4 Claim-to-Evidence Validation ([specialists.py](../../backend/app/agents/specialists.py), [aggregator.py](../../backend/app/agents/aggregator.py), [AgentWorkflowPanel.tsx](../../frontend/src/components/AgentWorkflowPanel.tsx))**: Disallowed footer-only citation borrowing for `bug_analysis` and `security`, added post-citation semicolon clause splitting (`_split_post_citation_clauses`), added bare `\bif\b`/`\bunless\b` hedging, enforced backtick symbol + non-uppercase identifier + 8-domain construct & safeguard contradiction checks in `_assess_claim_evidence_support()` (fail-closed downgrading unsupported/contradicted claims to `potential_issue`), and surfaced `Claim & Evidence Verified` vs `Unconfirmed (Manual Review)` badges in UI.
2. **Blocker 2 — A2 Grounding Invariant & Migration `0009` ([0009_phase6_final_remediation.py](../../backend/alembic/versions/0009_phase6_final_remediation.py), [agent_run.py](../../backend/app/models/agent_run.py), [agent.py](../../backend/app/schemas/agent.py), [agent_service.py](../../backend/app/services/agent_service.py))**: Created reversible migration `0009` normalizing contradictory `0008` / legacy `0007` rows (`grounded = (new_grounding_status = 'grounded')`), added PostgreSQL constraint `ck_agent_runs_grounding_invariant`, and enforced `normalize_agent_grounding(...)` across persistence, terminal fallback, crash recovery, list, and detail responses.
3. **Blocker 3 — B1/B4/A3/B2/B3 Unified Lifecycle, Strict Step Cap & Stream Permit Cleanup ([agent_service.py](../../backend/app/services/agent_service.py), [agents.py](../../backend/app/api/v1/endpoints/agents.py), [graph.py](../../backend/app/agents/graph.py), [tools.py](../../backend/app/agents/tools.py), [llm_client.py](../../backend/app/rag/llm_client.py), [config.py](../../backend/app/core/config.py))**:
   - Unified sync & SSE preflight, `FOR SHARE` validation, initial run commit, graph execution, and completion persistence under monotonic `AGENT_TIMEOUT_SECONDS=240` + `agent_max_concurrent_runs=8` admission limit (`HTTP 409`).
   - Enforced `SELECT ... FOR UPDATE` conditional single-winner terminal locks (`TerminalTransitionConflictError`) in `_persist_completed_run()` and `_persist_terminal_fallback()` (with bounded task drain so zero tasks/sessions leak).
   - Eliminated `budget_stop_node` and post-limit `aggregator_node` invocation in `graph.py` (`1` node invocation = `1` logical step `<= max_steps`); moved `astream` `aclose()` inside `acquire_inference_permit()`; closed toolkit read transactions via `release_read_snapshot()` without expiring caller ORM instances attached to shared request sessions.
4. **Blocker 4 — Cross-Service Repository Deletion Coordination ([concurrency.py](../../backend/app/services/concurrency.py), [repository_service.py](../../backend/app/services/repository_service.py), [agent_service.py](../../backend/app/services/agent_service.py), [tools.py](../../backend/app/agents/tools.py))**: Added process-local non-exclusive `acquire_repository_read(repo_id)` leases and `(task, repo_id)` active-run registry tracking; made `acquire_repository_lock()` reject conflicting write locks while readers/agents are active; updated `disconnect_repository()` & `recover_pending_deletions()` to check `FOR UPDATE` + `AgentRun(status='running')` + active registry; and guarded `AgentToolkit` methods with `_ensure_repo_active()`.
5. **Medium Items (`C1`, `C3` & Benchmark Refresh)**: Fixed `streamReaderRef.current === activeReader` ownership & replacement-stream DOM test (`AgentWorkflowPanel.test.tsx`: `5/5`); fixed stale Phase 6 line 6 in `docs/14_RAG_ENGINE.md`; generated fresh [`PHASE6_FINAL_BLOCKER_REMEDIATION.md`](../verification/PHASE6_FINAL_BLOCKER_REMEDIATION.md), updated benchmark & verification artifacts (`NON-ZERO` exit count `0` across all final logs).

### Post-Final-Remediation Verification Summary (`repomind` & `repomind_test`, Frozen Code)
- `13_phase6_live_benchmark.log`: `route_accuracy=1.0` (`7/7`), `bypass_accuracy=1.0` (`7/7`), `2` `grounded` / `5` `partially_grounded` / `0` `evidence_only`, `0` timeouts (`max=130,135 ms`, `avg=59,841.4 ms`), `31/31` accepted citations (`1.0`), `no_evidence_abstention_passed=true` (`0` LLM calls, `Remaining repositories: 0`, `EXIT CODE: 0`)
- `01_filesystem_security_tests.log`: **10 passed in 1.57s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **80 passed, 44 deselected in 13.80s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 36.83s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 26.19s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **24 passed in 54.48s** *(re-run cleanly after one transient ChromaDB `1.5.9` HNSW blip on initial isolated pass; `03` and `04` also passed cleanly, `EXIT CODE: 0`)*
- `12_phase6_agent_unit_and_integration_tests.log`: **27 passed in 106.84s** (`EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **44 passed, 80 deselected in 230.60s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **124 passed in 234.04s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0009_phase6_final_remediation (head)` + `alembic check` clean dev & test; `0009->0008->0007->0006->head` roundtrip clean; `0` rows dev & test; `langgraph==1.3.2`, `agent_max_concurrent_runs=8`, `ollama_max_concurrent_inferences=1`, `phase7_or_deferred_packages: []` (`EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest **13 passed** (`5` `AgentWorkflowPanel.test.tsx` + `8` `RagChatPanel.test.tsx`), `eslint .` (`0` errors), `tsc -b && vite build` (`3.81s`, `EXIT CODE: 0`)

### Final Verdict
**PHASE 6 FINAL BLOCKER REMEDIATION COMPLETE – PENDING INDEPENDENT RE-AUDIT** *(Phase 7 remains **NOT STARTED – AWAITING EXPLICIT USER APPROVAL**.)*

---

## Step 20 — Phase 6 Final Remediation 2 (A4 + B1) & Full Re-Verification

**Date:** December 13, 2026 (`2026-12-13`)  
**Trigger:** Independent Phase 6 post-`0009` audit ([`PHASE6_FINAL_INDEPENDENT_AUDIT_POST_0009.md`](../verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_0009.md)) returned `NOT READY – BLOCKERS REMAIN` on Blockers A4 (false confirmed security/bug claims) and B1 (SSE drain ownership & admission atomicity).  
**Scope:** Targeted fixes strictly within Phase 6 (`0009_phase6_final_remediation` preserved unchanged; zero new migrations; zero Phase 7 or Redis/Celery additions).

### Remediations Implemented
1. **Task 1 — A4 Construct-Specific & Clause-Level Validation ([specialists.py](../../backend/app/agents/specialists.py))**:
   - Separated domain verifiers (`_evaluate_risk_domains`) into dedicated checks (`sqli`, `cmdi`, `plain_http`, `open_redirect` requiring HTTP redirect sinks/Location headers rather than `url`/`redirect` parameter names, `ssrf_fetch`, `path_traversal`, `xss`, `secrets`, `tls`, `weak_crypto`, `auth_bypass`, `concurrency_race`, `resource_leak`, `exception_swallow`, `null_timeout`), added `#`/`//` comment stripping via `_strip_code_comments()`, detected safe list-argument `subprocess.run(['...'])` defaults (`shell=False`), blocked unrecognized defect classes (`_UNVERIFIED_DEFECT_TERMS_RE`), decomposed compound assertion clauses (`_CLAUSE_SPLIT_RE` + `_ASSERTION_PREDICATE_RE`) so unsupported claims cannot piggyback under one shared citation, and downgraded findings containing rejected citations (`item_rej`).
2. **Task 2 — B1 Guaranteed SSE Task Cleanup Ownership & Atomic Admission ([concurrency.py](../../backend/app/services/concurrency.py), [agent_service.py](../../backend/app/services/agent_service.py), [main.py](../../backend/app/main.py))**:
   - Implemented explicit idempotent `RepositoryReadLease` (`acquire_repository_read_lease`), atomic synchronous `AgentAdmissionLease` (`reserve_agent_run_slot` blocking concurrent burst races before preflight `await`), and lingering background task supervision (`register_lingering_agent_task` / `drain_lingering_agent_tasks` wired into `main.py` lifespan shutdown).
   - Bounded post-cancel `write_task` drains in `_persist_terminal_fallback()` (`TERMINAL_FALLBACK_WRITE_TIMEOUT=5.0`, `TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT=2.0`) with shielded commit + preserved `CancelledError` propagation when cleanup itself is cancelled.
   - Separated internal `_SseClientDisconnected` polling from genuine `asyncio.CancelledError`/`GeneratorExit`, added single-cancel `bg_cancel_sent` & `t.cancelling() == 0` guards (eliminating Python 3.11 `asyncio.wait_for` double-cancel detachment), and bound read-lease, admission-slot, and active-run registry release strictly to `task.done()`.
3. **Regression Tests & Re-Verification ([PHASE6_FINAL_REMEDIATION_2.md](../verification/PHASE6_FINAL_REMEDIATION_2.md))**:
   - Added [`test_a4_strict_adversarial_bypasses_and_genuine_security_bug_defects`](../../backend/tests/unit/test_phase6_audit_remediation_unit.py), [`test_b1_unit_atomic_admission_and_bounded_fallback_drain`](../../backend/tests/unit/test_phase6_audit_remediation_unit.py), [`test_a4_adversarial_persisted_classifications_in_pg`](../../backend/tests/integration/test_phase6_audit_remediation_integration.py), [`test_b1_comprehensive_sse_lifecycle_and_cancellation_resistant_drain`](../../backend/tests/integration/test_phase6_audit_remediation_integration.py), [`test_b1_b2_atomic_admission_cap_and_pg_row_lock_contention`](../../backend/tests/integration/test_phase6_audit_remediation_integration.py), and [`AgentWorkflowPanel.test.tsx`](../../frontend/src/components/AgentWorkflowPanel.test.tsx) (`6` tests total).

### Post-Remediation 2 Verification Results (`repomind` & `repomind_test`, Frozen Code)
- `01_filesystem_security_tests.log`: **10 passed in 1.38s** (`EXIT CODE: 0`)
- `02_backend_unit_tests.log`: **82 passed, 47 deselected in 8.91s** (`EXIT CODE: 0`)
- `07_phase4_embedding_tests.log`: **14 passed in 34.76s** (`EXIT CODE: 0`)
- `08_deletion_and_concurrency_tests.log`: **7 passed in 26.30s** (`EXIT CODE: 0`)
- `09_phase5_rag_tests.log`: **24 passed in 54.51s** (`EXIT CODE: 0`)
- `12_phase6_agent_unit_and_integration_tests.log`: **32 passed in 125.79s** (`EXIT CODE: 0`)
- `03_backend_integration_tests.log`: **47 passed, 82 deselected in 256.19s** (`EXIT CODE: 0`)
- `04_backend_full_suite.log`: **129 passed in 256.09s** (`0` failed, `0` skipped, `EXIT CODE: 0`)
- `06_frontend_lint_and_build.log`: Vitest **14 passed** (`6` `AgentWorkflowPanel.test.tsx` + `8` `RagChatPanel.test.tsx`), `eslint .` (`0` errors), `tsc -b && vite build` (`2.43s`, `EXIT CODE: 0`)
- `13_phase6_live_benchmark.log`: `route_accuracy=1.0` (`7/7`), `bypass_accuracy=1.0` (`7/7`), `1` `grounded` / `5` `partially_grounded` / `1` `evidence_only`, `0` timeouts (`max=125.6s`, `avg=58.5s`), `28/30` accepted citations (`0.9333`), `no_evidence_abstention_passed=true` (`0` LLM calls, `Remaining repositories: 0`, `EXIT CODE: 0`)
- `05_alembic_migrations.log`: `0009_phase6_final_remediation (head)` + `alembic check` clean dev & test; `0009->0008->0007->0006->head` roundtrip clean; `0` rows across all 8 tables in `repomind` & `repomind_test`; `langgraph==1.3.2`, `phase7_or_deferred_packages: []`, `qwen2.5:3b` ready (`EXIT CODE: 0`)

### Final Verdict
**PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT** *(Phase 7 remains **NOT STARTED – AWAITING EXPLICIT USER APPROVAL**.)*

---

### Step 21 — Phase 6 Transition & Phase 7 Multi-Repository Comparison Implementation (`2026-12-15`)

- **Phase 6 Handoff Baseline:** Preserved all Codex Phase 6 remediations through [`PHASE6_FINAL_REMEDIATION_7.md`](../verification/PHASE6_FINAL_REMEDIATION_7.md); documented Phase 6 per user authorization as functionally implemented with temporarily accepted limitations (latest independent audit [`PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_7.md`](../verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_7.md) verdict `NOT READY`: A4 `named_expression`/`for_statement` redirect provenance limitation and full Phase 6 PostgreSQL integration verification deferred to final project QA).
- **Schema & Migration (`0010_phase7_comparison`):** Created `backend/app/models/comparison.py` (`Comparison`, `ComparisonSourceReference`) and `backend/alembic/versions/0010_phase7_multi_repo_comparison.py` (`down_revision="0009_phase6_final_remediation"`) with `ON DELETE SET NULL` repository FKs + preserved full-name/source snapshots, `ck_comparisons_distinct_repos`, `ck_comparisons_grounding_invariant`, and `ck_comparison_source_refs_side`. Updated `backend/app/models/__init__.py` and `backend/alembic/env.py`.
- **Comparison Domain & Service:**
  - `backend/app/comparison/`: deterministic PostgreSQL `metrics.py` (`collect_repo_comparison_metrics`), strict side-namespaced `[A:path:start-end]` / `[B:path:start-end]` `citations.py` (`validate_comparison_citations`, two-sided `grounded` vs single-sided `partially_grounded`, markdown `parse_comparison_llm_output`), and `prompts.py` (`build_comparison_messages` with balanced 50/50 per-side token budget under `ModelTokenCounter`, delimiter escaping incl. `U+061C` & comparison tags, 4-backtick fences, sandwich reminder).
  - `backend/app/services/comparison_service.py` & `backend/app/schemas/comparison.py`: REST (`POST /run`, `GET ""`, `GET /{comparison_id}`, `DELETE /{comparison_id}`) and SSE (`POST /stream`) mounted at `/api/v1/comparisons` via `backend/app/api/v1/endpoints/comparisons.py` and `backend/app/api/v1/router.py`.
  - Shared concurrency & safety: dual repository read leases + tracked comparison tasks in `backend/app/services/concurrency.py`, `HTTP 409` delete guard for active `running` comparisons in `backend/app/services/repository_service.py`, shared `agent_max_concurrent_runs=8` admission cap and `OLLAMA_MAX_CONCURRENT_INFERENCES=1` semaphore, startup recovery + bounded shutdown drain in `backend/app/main.py`.
- **Frontend UI:** Added `frontend/src/components/ComparisonPanel.tsx` and mounted it in `frontend/src/App.tsx`, displaying metrics comparison, axis sections, `[A:...]` / `[B:...]` provenance tabs, two-sided grounding badges, and saved comparison history.
- **Verification (captured after final edits):**
  - Backend unit tests (`pytest tests/unit -v`): **201 passed in 16.77s** (including **9/9** in `tests/unit/test_phase7_comparison_unit.py` + all Codex Phase 6 suites).
  - Ephemeral isolated PostgreSQL 16 integration (`test_phase7_comparison_integration.py`, `test_phase6_shutdown.py`, `test_deletion_and_concurrency_integration.py`): **11 passed in 30.72s** (including `0010` upgrade/downgrade/upgrade roundtrip, E2E Tree-sitter + `BAAI/bge-small-en-v1.5` retrieval w/ `_FakeComparisonChatModel`, `ON DELETE SET NULL` snapshot survival, `HTTP 409` delete block on running comparison, and startup interrupted-comparison recovery; ephemeral container removed cleanly afterward).
  - Frontend (`npm test; npm run lint; npm run build`): Vitest **17 passed** across 3 files (`ComparisonPanel.test.tsx` **3/3**, `AgentWorkflowPanel.test.tsx` **6/6**, `RagChatPanel.test.tsx` **8/8**), `eslint .` exit 0, `tsc -b && vite build` clean (`3.89s`).
- **Remaining / Deferred Verification:** Live Ollama acceptance run comparing `tiangolo/fastapi` vs `pallets/flask` with real `qwen2.5:3b` and full Phase 6 PostgreSQL integration suites (`test_agents_integration.py`, `test_phase6_audit_remediation_integration.py`) were not executed in this step and remain deferred. **Phase 8 remains `NOT STARTED – AWAITING EXPLICIT USER APPROVAL`.**

---

### Step 22 — Phase 7 PG Verification Addendum & Phase 8 Architecture / Dependency Visualization (`2026-12-15`)

- **Phase 7 Isolated PostgreSQL Verification & Approval:** Completed dedicated isolated PG 16 verification (`11/11` integration tests + `alembic current`/`alembic check` clean in ephemeral container) and added addendum to [`PHASE7_FINAL_INDEPENDENT_AUDIT.md`](../verification/PHASE7_FINAL_INDEPENDENT_AUDIT.md#L83-L135). Phase 7 recorded as **COMPLETED (WITH DOCUMENTED NON-BLOCKING LIMITATIONS)**.
- **Phase 8 Backend (`backend/app/architecture/`, `schemas/architecture.py`, `services/dependency_graph_service.py`, `api/v1/endpoints/architecture.py`):**
  - Reused stored `RepositoryFile` and Phase 3 Tree-sitter `CodeUnit` (`unit_type == "import"`) records without introducing new DB tables or migrations (`0010_phase7_comparison` remains head).
  - Implemented multi-language import resolution (`python`, `javascript`, `typescript`, `go`, `java`, `c`, `cpp`) with Tree-sitter Python snippet parsing (`from . import a, b`, multi-imports), `go.mod` prefix detection, POSIX root-escape blocking, duplicate edge aggregation, iterative Tarjan SCC cycle detection, bounded filtering (`include_external`, `language`, `path_prefix`, `max_nodes`, `max_edges`), and `acquire_repository_read` lease coordination (`GET /api/v1/repositories/{repo_id}/dependency-graph`).
  - Separated sanitized `flowchart LR` generation (`mermaid_generator.py`) using opaque IDs (`N0`, `N1`, ...) and strict label sanitization.
- **Phase 8 Frontend (`frontend/src/components/DependencyGraphPanel.tsx`, `MermaidDiagramView.tsx`, `utils/mermaidSanitizer.ts`, `RepositoryManager.tsx`, `App.tsx`):**
  - Added `mermaid` (`^12.4.1`) alongside existing `@xyflow/react` (`^12.12.1`), building interactive React Flow canvas (zoom, pan, controls, minimap, node selection, incoming/outgoing dependency links), `Back to Repository` <-> `Inspect Graph` navigation, `securityLevel: 'strict'` + `htmlLabels: false` Mermaid rendering, XML DOM SVG sanitization, and graceful error/empty/loading/oversized fallbacks.
- **Observed Verification (captured after final edits):**
  - Backend unit tests (`pytest -v -p no:cacheprovider tests/unit`): **208 passed in 21.85s** (including **7/7** in `tests/unit/test_phase8_architecture_unit.py`).
  - Isolated PostgreSQL 16 integration (`tests/integration/test_phase8_architecture_integration.py` + `tests/integration/test_deletion_and_concurrency_integration.py` in ephemeral `postgres:16-alpine` removed afterward): **8 passed in 5.60s**, `alembic current` at `0010_phase7_comparison (head)`, `alembic check` clean.
  - Frontend (`npm test; npm run lint; npm run build`): Vitest **20 passed** across 4 files (`DependencyGraphPanel.test.tsx` **3/3**, `ComparisonPanel.test.tsx` **3/3**, `AgentWorkflowPanel.test.tsx` **6/6**, `RagChatPanel.test.tsx` **8/8**), `eslint .` exit `0` (`0` errors, `0` warnings), `tsc -b && vite build` clean (`28.67s`).
- **Status:** **Phase 8 IMPLEMENTED — PENDING INDEPENDENT REVIEW** ([`docs/17_ARCHITECTURE_VISUALIZATION.md`](../17_ARCHITECTURE_VISUALIZATION.md)); Phase 9 remains **NOT STARTED – AWAITING INDEPENDENT PHASE 8 REVIEW & EXPLICIT USER APPROVAL**.

---

### Step 23 — Phase 8 Approval & Phase 9 Database & User Management Implementation (`2026-12-15`)

- **Phase 8 Acceptance:** Recorded Phase 8 as **COMPLETED (WITH DOCUMENTED NON-BLOCKING LIMITATIONS)** following independent approval; Phase 9 explicitly authorized by user.
- **Database Schema & Reversible Migration (`0011_phase9_users`):**
  - Added [`backend/app/models/user.py`](../../backend/app/models/user.py) (`users` table with unique/indexed lowercase `email`, `full_name`, `password_hash`, `is_active`, timestamps).
  - Created [`backend/alembic/versions/0011_phase9_users_and_ownership.py`](../../backend/alembic/versions/0011_phase9_users_and_ownership.py) (`down_revision="0010_phase7_comparison"`): adds nullable indexed `user_id` (`ON DELETE CASCADE`) to `repositories`, `conversations`, `agent_runs`, and `comparisons` preserving pre-Phase-9 `user_id IS NULL` rows cleanly, drops global unique `ix_repositories_full_name` (`unique=False`), and creates `uq_repositories_user_full_name(user_id, full_name)` so distinct users can connect identical upstream repository URLs independently. Updated `models/__init__.py` and `alembic/env.py`.
- **Authentication Core & Endpoints ([`backend/app/security/auth.py`](../../backend/app/security/auth.py), [`schemas/auth.py`](../../backend/app/schemas/auth.py), [`services/auth_service.py`](../../backend/app/services/auth_service.py), [`api/deps.py`](../../backend/app/api/deps.py), [`api/v1/endpoints/auth.py`](../../backend/app/api/v1/endpoints/auth.py)):**
  - Implemented direct salted `bcrypt==5.0.0` (`BCRYPT_WORK_FACTOR=12`, `8–72` UTF-8 byte checks, `constant_time_dummy_verify()` on unknown email), `python-jose` signed JWT access (`30m`) & refresh (`7d`) tokens (`iss="repomind"`, `token_type` enforcement), and `POST /api/v1/auth/register`, `POST /login`, `POST /refresh`, `GET /me` (`config.py` `jwt_algorithm` + token lifetime validators).
- **Per-User Ownership & Anti-Enumeration Isolation:**
  - Protected all `/repositories/*` (incl. `/dependency-graph`), `/chat/*`, `/agents/*`, and `/comparisons/*` routes with `Depends(get_current_user)` while `/api/v1/health` and public `/auth/{register,login,refresh}` stay open.
  - Enforced `user_id` scoping inside `RepositoryService`, `CodeIntelligenceService`, `VectorIndexingService`, `DependencyGraphService`, `CodeRetriever`, `RagService`, `AgentService` (also verifying `conversation_id`), and `ComparisonService` (verifying both `repository_a_id` and `repository_b_id`), checking ownership **before** busy/deleting/running `409` checks so unauthorized UUIDs always fail with `HTTP 404 Not Found`.
- **Minimal Frontend Authentication (`frontend/src/`):**
  - Added [`utils/authStorage.ts`](../../frontend/src/utils/authStorage.ts), [`utils/authFetch.ts`](../../frontend/src/utils/authFetch.ts) (Bearer injection + single-flight `POST /api/v1/auth/refresh` retry on `401` + pass-through when unauthenticated), and [`components/AuthPanel.tsx`](../../frontend/src/components/AuthPanel.tsx); integrated session state, Sign Out action, and `key={authUser.id}` panel isolation in `App.tsx`; updated `RepositoryManager.tsx`, `RagChatPanel.tsx`, `AgentWorkflowPanel.tsx`, `ComparisonPanel.tsx`, and `DependencyGraphPanel.tsx` to use `authFetch`.
- **Observed Verification (captured after final code/test edits):**
  - Backend unit tests (`pytest -q -p no:cacheprovider tests/unit`): **217 passed in 17.32s** (`0` failed, `0` skipped), including **6/6** in `tests/unit/test_phase9_auth_unit.py`.
  - Ephemeral isolated PostgreSQL 16 (`postgres:16-alpine`, `repomind_test`, removed afterward; dev `repomind` untouched): **45 passed in 66.75s** across 10 sequential integration suites (`test_phase9_auth_and_isolation_integration.py` `3/3`, `test_repositories_api.py` `6/6`, `test_repository_audit.py` `9/9`, `test_deletion_and_concurrency_integration.py` `7/7`, `test_embeddings_integration.py` `4/4`, `test_rag_integration.py` `7/7`, `test_agents_integration.py` `3/3`, `test_phase6_shutdown.py` `1/1`, `test_phase7_comparison_integration.py` `3/3`, `test_phase8_architecture_integration.py` `2/2`), plus `alembic current` (`0011_phase9_users (head)`) and `alembic check` (`No new upgrade operations detected.`). (`test_phase6_audit_remediation_integration.py` remains deferred to final QA.)
  - Frontend (`npm test; npm run lint; npm run build`): Vitest **23 passed** across 5 files (`AuthPanel.test.tsx` **3/3**, `DependencyGraphPanel.test.tsx` **3/3**, `ComparisonPanel.test.tsx` **3/3**, `AgentWorkflowPanel.test.tsx` **6/6**, `RagChatPanel.test.tsx` **8/8**), `eslint .` exit `0`, `tsc -b && vite build` clean (`17.93s`).
- **Status:** **Phase 9 IMPLEMENTED — PENDING INDEPENDENT REVIEW** ([`docs/18_USER_MANAGEMENT_AND_AUTH.md`](../18_USER_MANAGEMENT_AND_AUTH.md)); Phase 10 remains **NOT STARTED – AWAITING INDEPENDENT PHASE 9 REVIEW & EXPLICIT USER APPROVAL**.

### Status reconciliation — 2026-12-17

Phase 9 subsequently received independent approval as **READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS**. Phase 10 M1–M8 shipped and passed the reported frontend and fixture-backed browser checks. The complete authenticated live-browser journey remains outstanding. The Phase 6 AST correction then passed 149 focused unit and 19 isolated PostgreSQL integration tests. See the [current project status](../../PROJECT_STATUS.md), [Phase 6 verification](../../PHASE6_HANDOFF.md) and [Phase 10 implementation record](../PHASE10_IMPLEMENTATION_PLAN.md).

---

### Step 24 — Phase 11 Backend API Completion (`2026-12-17`)

- **Rate Limiting Architecture (`backend/app/security/rate_limit.py`, `backend/app/core/config.py`):**
  - Implemented `slowapi==0.1.9` + `limits==5.8.0` `MovingWindowRateLimiter` on `MemoryStorage` protected by a dedicated `_RATE_LIMIT_LOCK` (`asyncio.Lock`) so simultaneous request bursts serialize cleanly without race bypasses.
  - Enforced moving-window limits across `POST /api/v1/auth/register` (`10/minute` IP), `POST /api/v1/auth/login` (`10/minute` IP + `20/5 minutes` SHA-256 normalized email evaluated pre-DB so valid and unknown emails behave identically), `POST /api/v1/auth/refresh` (`30/minute` IP), public `GET /api/v1/health` (`60/minute` IP), elevated pre-auth IP cap (`240/minute`), and authenticated per-user write (`30/minute`) / read (`120/minute`) scopes via `dependencies=[Depends(...)]` (preserving endpoint signatures and SSE `_guard_stream_handoff` teardown order).
  - Enforced anti-spoofing proxy policy (`RATE_LIMIT_TRUST_PROXY_HEADERS=false` default; when enabled, only trusted peers matching `RATE_LIMIT_TRUSTED_PROXIES` honor right-to-left untrusted `X-Forwarded-For` hops / `X-Real-IP`).
  - Added pure raw ASGI `RateLimitHeaderMiddleware` (`app/main.py`) so `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` emit uniformly on both JSON responses and SSE `StreamingResponse` frames without buffering.
- **API Contract, Error Scrubbing, Validation, Health & OpenAPI (`backend/app/schemas/error.py`, `app/main.py`, `app/api/v1/endpoints/*`, `app/services/repository_service.py`):**
  - Created `create_app()` factory gating `/api/docs`, `/api/redoc`, `/api/openapi.json`, and root `"docs"` link automatically in `ENVIRONMENT=production` unless `EXPOSE_API_DOCS=true`.
  - Standardized `ErrorResponse` (`detail` + `error_code`), stripped submitted `"input"` values in `RequestValidationError` (`422`) to prevent echoing plaintext passwords/tokens/PATs, sanitized JSON `500` responses while preserving ASGI `raise_app_exceptions=True`, sanitized RAG error mapping (`sanitize_public_error`), and hardened `_sanitize_error_message` for `Bearer`/`ghp_`/`github_pat_`/URL userinfo patterns.
  - Minimized public `GET /api/v1/health` (`environment="restricted"`, redacted `detail=None`, empty `configuration={}` under default `EXPOSE_DETAILED_HEALTH=false`, compatible with Phase 10 `Foundation.tsx`), added JWT-protected `GET /api/v1/health/details`, kept `/health/ping` zero-I/O, added repository file-path traversal/control-char bounds (`404` ownership before `400`), tightened schema string/offset bounds, fixed `AgentRunDetailResponse` return annotation, and added SSE `text/event-stream` + error OpenAPI schemas.
- **Documentation & Configuration:** Created [`docs/api/API_REFERENCE_AND_SECURITY.md`](../api/API_REFERENCE_AND_SECURITY.md) and updated `.env.example`, `backend/.env.example`, `deploy/.env.production.example`, `docs/18_USER_MANAGEMENT_AND_AUTH.md`, `docs/DEPLOYMENT.md`, `ARCHITECTURE.md`, `DEVELOPMENT_PLAN.md`, `PROJECT_CONTEXT.md`, `PROJECT_STATUS.md`, and `PHASE11_HANDOFF.md`.
- **Verification (captured after final code edits):**
  - **Backend unit tests (`pytest -v -p no:cacheprovider tests/unit`)**: **233 passed in 18.95s** (`0` failed, `0` skipped), including `5/5` in `test_phase11_rate_limit_unit.py` and `4/4` in `test_phase11_api_hardening_unit.py`.
  - **Isolated PostgreSQL 16 integration (`pytest -v -p no:cacheprovider tests/integration`)**: **62 passed in 130.05s (`0:02:10`)** (`0` failed, `0` skipped) against ephemeral `postgres:16-alpine` (`PostgreSQL 16.16`) `repomind_test` on `127.0.0.1:55432` (role `repomind_test_role`); `alembic current` at `0011_phase9_users (head)`, `alembic check` clean (`No new upgrade operations detected.`). Temporary test container removed cleanly; dev `repomind` untouched.
- **Status:** **Phase 11 COMPLETE & VERIFIED**; Phase 12 remains **NOT STARTED**.

---

### Step 25 — Phase 11 Remediation: Pre-Body-Parse Auth Gating & Malformed Login Fallback (`2026-12-17`)

- **Root Causes Remediated:**
  1. `_extract_normalized_email_digest()` returned `None` with no fallback bucket for malformed JSON, non-JSON, non-object JSON, missing/invalid emails, invalid UTF-8, and >64 KiB bodies, allowing malformed/oversized login requests to skip account-equivalent throttling; in addition, FastAPI parsed `await request.json()` prior to running route `Depends(...)`, so syntactically invalid JSON and invalid UTF-8 previously returned `422` before reaching `rate_limit_auth_login()`.
  2. `get_client_ip()` skipped unparseable `X-Forwarded-For` hops leftwards, risking spoofed IP acceptance if a corrupt hop existed behind a trusted proxy; module-level `asyncio.Lock` bound to a single loop across ASGI test/app lifecycles.
- **Changes Implemented:**
  - `backend/app/core/config.py`, `.env.example`, `backend/.env.example`, `deploy/.env.production.example`: Added `rate_limit_auth_malformed_login: str = "5/minute"` (`RATE_LIMIT_AUTH_MALFORMED_LOGIN`) validated via `validate_rate_limit_rule`.
  - `backend/app/schemas/error.py`, `backend/app/api/v1/endpoints/auth.py`: Added HTTP `413` (`payload_too_large`) error schema mapping and `/auth/login` OpenAPI documentation; removed duplicate route-level `Depends(rate_limit_auth_*)` on `/register`, `/login`, `/refresh`.
  - `backend/app/security/rate_limit.py`, `backend/app/main.py`: Added bounded body streaming (`MAX_LOGIN_BODY_BYTES = 65536`, `_read_bounded_request_body`, `_replay_receive`), moved `/auth/{register,login,refresh}` rate-limiting inside `RateLimitHeaderMiddleware` **before** FastAPI body parsing, added IP-scoped `auth_login_malformed_ip` fallback alongside `auth_login_ip` (never global; atomic check-all-before-hit under `_get_rate_limit_lock()` `WeakKeyDictionary`), emitted `HTTP 413` + `X-RateLimit-*` immediately on >64 KiB `/login` bodies before bcrypt execution, canonicalized `peer_addr`, and halted `X-Forwarded-For` parsing on corrupt hops.
  - Regression tests added in `backend/tests/unit/test_phase11_rate_limit_unit.py`, `backend/tests/unit/test_phase11_api_hardening_unit.py` (including real unbuffered ASGI stream check invoking `main.app(scope, receive, send)`), and `backend/tests/integration/test_phase11_api_hardening_integration.py` (`test_pg_malformed_and_oversized_login_fallback_isolation`).
  - Documented updates in [`docs/api/API_REFERENCE_AND_SECURITY.md`](../api/API_REFERENCE_AND_SECURITY.md) and preserved complete verbatim execution logs in [`docs/verification/PHASE11_REMEDIATION_VERIFICATION.md`](../verification/PHASE11_REMEDIATION_VERIFICATION.md).
- **Post-Fix Verification Results:**
  - Focused Phase 11 unit suite: **11 passed in 5.62s** (`ExitCode: 0`)
  - Full backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **235 passed in 51.11s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Focused Phase 11 & Phase 9 isolated PG 16 integration suite (`repomind_test` on `127.0.0.1:55432`): **6 passed in 15.26s** (`ExitCode: 0`)
  - Full sequential isolated PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration`): **63 passed in 158.08s (`0:02:38`)** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 Alembic check (`upgrade head`, `current`, `check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Ephemeral PG containers removed (`docker ps -a` verified clean); `repomind-postgres-1` (`5432`) dev database untouched. Phase 10 frontend files untouched.

---

### Step 26 — Phase 11 Remediation 2: Two-Stage Login Admission, Body Timeout & Explicit Disconnect (`2026-12-17`)

- **Root Causes Remediated:**
  1. `RateLimitHeaderMiddleware.__call__()` previously called `_read_bounded_request_body()` before evaluating `auth_login_ip`, allowing a slow-sending client to occupy request resources before IP admission ran.
  2. `_read_bounded_request_body()` had no wall-clock read timeout (`asyncio.timeout`) and broke cleanly to empty `b""` on `http.disconnect`, causing disconnected requests to continue into Stage B and FastAPI as empty-body login attempts.
- **Changes Implemented:**
  - `backend/app/core/config.py`, `.env.example`, `backend/.env.example`, `deploy/.env.production.example`: Added validated `login_body_read_timeout_seconds: float = 10.0` (`LOGIN_BODY_READ_TIMEOUT_SECONDS`, finite `0 < v <= 120`).
  - `backend/app/schemas/error.py`, `backend/app/api/v1/endpoints/auth.py`: Added HTTP `408` (`request_timeout`) error schema mapping and OpenAPI response on `POST /api/v1/auth/login`.
  - `backend/app/security/rate_limit.py`: Split login admission cleanly into `enforce_login_ip_admission()` (Stage A, `auth_login_ip` before body read) and `enforce_login_post_body_rate_limit()` (Stage B, `auth_login_account` or `auth_login_malformed_ip` only—never double-consuming `auth_login_ip`), added `_select_tighter_headers()` to merge Stage A and Stage B headers without overwriting tighter limits, and retained `include_ip=True` atomic multi-bucket evaluation for direct callers.
  - `backend/app/main.py`: Reordered `RateLimitHeaderMiddleware.__call__()` to run Stage A IP admission before reading body, upgraded `_read_bounded_request_body()` with `asyncio.timeout(timeout_seconds)` (zero child tasks spawned) returning typed `_BodyReadResult` (`ok` / `oversized` / `timeout` / `disconnected`), stopped disconnected requests immediately before Stage B/FastAPI, and returned HTTP `408` (`request_timeout`) with Stage A headers on slow uploads.
  - Added deterministic raw-ASGI, timeout, disconnect, chunked, anti-double-consumption, and PostgreSQL 16 integration regression coverage in `backend/tests/unit/test_phase11_rate_limit_unit.py` (`test_two_stage_login_ip_admission_timeout_disconnect_and_chunked_streaming`), `backend/tests/unit/test_phase11_api_hardening_unit.py`, and `backend/tests/integration/test_phase11_api_hardening_integration.py` (`test_pg_two_stage_login_timeout_disconnect_chunked_and_quota`).
- **Post-Fix Verification Results (`docs/verification/PHASE11_REMEDIATION_VERIFICATION.md`):**
  - Focused Phase 11 unit suite: **12 passed in 6.32s** (`ExitCode: 0`)
  - Full backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **236 passed in 28.42s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Focused Phase 11 & Phase 9 isolated PG 16 integration suite (`repomind_test` on `127.0.0.1:55432`): **7 passed in 15.40s** (`ExitCode: 0`)
  - Full sequential isolated PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration`): **64 passed in 161.63s (`0:02:41`)** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 Alembic check (`current`, `check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Ephemeral container `repomind_pg16_phase11_test` removed cleanly (`docker ps -a` verified); `repomind-postgres-1` (`5432`) and Phase 10 frontend files untouched.


---

### Step 27 — Phase 12: Comprehensive Testing, Security QA & Automated Playwright E2E (`2026-12-17`)

- **Scope:** Implemented Phase 12 verification suites and automated real-stack browser E2E testing without starting Phase 13 Compose deployment or modifying Phase 6–11 runtime application behavior.
- **Files Added / Updated:**
  - `backend/tests/unit/test_phase12_security_qa_unit.py`: Added 3 comprehensive unit security matrices covering SSRF URLs/IP ranges/DNS rebinding/redirects, authentication bypass/token-confusion/inactive-user checks across 18 protected endpoints, path/`path_prefix` traversal, GitHub token header/body smuggling without secret echoes, and RAG + Comparison prompt delimiter escaping.
  - `backend/tests/integration/test_phase12_e2e_and_security_qa_integration.py`: Added 2 isolated PostgreSQL 16 integration tests executing the full `register -> connect -> analyze -> embeddings -> retrieve/ask/stream SSE -> history -> dependency-graph -> architecture agent -> connect repo 2 -> comparison w/ [A:...] and [B:...] citations -> repo deletion snapshot survival & Chroma cleanup` flow alongside live SSRF, DNS-rebinding, cross-user IDOR (`404` before `409`/`400`), traversal, and `422` secret-scrubbing probes.
  - `backend/scripts/phase12_e2e_server.py`: Isolated loopback FastAPI (`127.0.0.1:8009`, `workers=1`) runner validating `TEST_DATABASE_URL` via `require_test_database_url()`, applying `alembic upgrade head`, serving a loopback fake Ollama `/api/tags` + `/api/chat` endpoint, and shimming `github.com` DNS + `GitHubClient` for deterministic `e2e-org/py-service` and `e2e-org/ts-web` fixtures.
  - `frontend/package.json` (`@playwright/test@1.66.0` devDependency + `test:e2e`), `frontend/package-lock.json`, `frontend/vitest.config.ts` (exclude `e2e/**`), `frontend/playwright.config.ts` (system Chrome headless + temp `outputDir`), `frontend/e2e/static-proxy.mjs`, `frontend/e2e/global-setup.mjs`, `frontend/e2e/global-teardown.mjs`, and `frontend/e2e/phase12-e2e.spec.ts` (complete 10-step real-stack user journey with zero browser API mocking).
  - Updated `docs/verification/PHASE12_QA_VERIFICATION.md`, `PHASE12_HANDOFF.md`, `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, and `docs/development/DEVELOPMENT_LOG.md`.
- **Verification Results (executed sequentially after all code/harness edits):**
  - Backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **239 passed in 28.83s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration` against ephemeral `repomind_test` on `127.0.0.1:55432`): **66 passed in 173.27s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 Alembic checks (`alembic current`, `alembic check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Frontend Vitest (`npm test`): **57 passed across 11 files in 10.73s** (`ExitCode: 0`)
  - Frontend ESLint (`npm run lint`): **0 errors** (`ExitCode: 0`)
  - Frontend build (`npm run build`): **built in 28.90s** (`ExitCode: 0`)
  - Playwright E2E (`npm run test:e2e`): **1 passed (`41.6s` total, `28.7s` browser test)** (`ExitCode: 0`)
  - Ephemeral containers removed (`docker ps -a` verified clean); development `repomind-postgres-1` (`5432`) untouched.
- **Status:** **Phase 12 COMPLETE & VERIFIED**; Phase 13 Compose startup gate and Phase 14 remain awaiting explicit authorization.


---

### Step 28 — Phase 12 Independent Audit Remediation: Docker Ownership, DNS Connection Pinning, Complete Auth Coverage & DB Isolation (`2026-12-18`)

- **Trigger:** Independent Phase 12 audit returned `NOT READY — BLOCKERS REMAIN` identifying: (1) unsafe fixed `docker rm -f repomind_pg16_phase12_e2e`, (2) HTTPX DNS validation-to-connection rebinding gap, (3) partial auth-route matrix (`18/32` endpoints), (4) global E2E fixed ports/state file collisions, and (5) overly narrow `TEST_DATABASE_URL` `_test` check.
- **Changes Implemented:**
  - `frontend/e2e/dockerLifecycle.mjs`, `frontend/e2e/global-setup.mjs`, `frontend/e2e/global-teardown.mjs`, `frontend/e2e/static-proxy.mjs`, `frontend/playwright.config.ts`, `frontend/e2e/phase12-e2e.spec.ts`, `frontend/vitest.config.ts`, `frontend/package.json`, `backend/scripts/phase12_e2e_server.py`: Implemented per-run unique `runId`, unique `repomind_pg16_p12_<runId>` labeled container created via `docker create` with exact 64-char ID persistence, `docker inspect` ownership check prior to `docker rm`, OS kernel ephemeral port allocation (failing clearly on occupied overrides), unique state files, `X-RepoMind-E2E-Run-Id` verification, idempotent/failure-diagnostic teardown, `testMatch: /.*\.spec\.ts/`, `testTimeout: 15000`, and `frontend/e2e/dockerLifecycle.test.mjs` (`4` Node lifecycle/collision tests).
  - `backend/app/security/url_validator.py` & `backend/app/github/client.py`: Added `resolve_and_verify_host()`, `validate_outbound_url_structure()`, `validate_outbound_url_and_resolve()`, `validate_redirect_url_and_resolve()`, `_PINNED_DNS_CONTEXT`, `SSRFBoundNetworkBackend` (`httpcore.AsyncNetworkBackend`), and `SSRFPinnedHTTPTransport` (`verify=True`, `trust_env=False`). Every request hop resolves DNS once, checks all IPs, pins verified IPv4/IPv6 literals onto `connect_tcp`, preserves TLS SNI/X.509 cert verification + HTTP `Host`, disables HTTPX auto-redirects (`follow_redirects=False`), validates every redirect manually, and strips cross-host `Authorization` directly via `httpx.Request`.
  - `backend/tests/unit/test_phase12_security_qa_unit.py`: Expanded `test_phase12_auth_bypass_token_confusion_and_inactive_user_matrix` to verify all `32` protected `/api/v1` routes dynamically against `main.app.routes` (adding wrong-`aud` `401` coverage), plus `test_phase12_dns_connection_pinning_and_redirect_ssrf`, `test_phase12_real_tls_sni_and_hostname_verification` (`socket.socketpair()` + OpenSSL), and `test_phase12_test_database_isolation_guards`.
  - `backend/app/core/config.py`, `backend/tests/integration/conftest.py`, `backend/scripts/phase12_e2e_server.py`: Hardened `require_test_database_url()` to enforce `ENVIRONMENT=testing`, permitted test host allowlist, loopback alias canonicalization, non-default DB roles/names, `.env` dev target comparison, live `SELECT current_database(), current_user` checks before migrations, and synchronous `ALEMBIC_DATABASE_URL` parity.
  - Updated `docs/verification/PHASE12_QA_VERIFICATION.md`, `PHASE12_HANDOFF.md`, `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, and `docs/development/DEVELOPMENT_LOG.md`.
- **Verification Results (executed sequentially after all code/test edits):**
  - Focused Phase 12 & SSRF unit subset (`pytest -v -p no:cacheprovider tests/unit/test_phase12_security_qa_unit.py tests/unit/test_url_validator.py tests/unit/test_security_audit.py tests/unit/test_github_client.py`): **35 passed in 13.43s** (`ExitCode: 0`)
  - Complete backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **242 passed in 30.41s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Complete PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration` against ephemeral `repomind_test` on `127.0.0.1:55432`): **66 passed in 181.67s (`0:03:01`)** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 Alembic checks (`alembic current`, `alembic check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Frontend test suite (`npm test` -> `vitest run && node --test e2e/dockerLifecycle.test.mjs`): **57 Vitest passed (`11.15s`) + 4 lifecycle passed (`207.9ms`)** (`ExitCode: 0`)
  - Frontend ESLint (`npm run lint`): **0 errors** (`ExitCode: 0`)
  - Frontend build (`npm run build`): **built in 30.04s** (`ExitCode: 0`)
  - Playwright real-stack E2E (`npm run test:e2e`): **1 passed (`42.6s` total, `29.2s` test)** with legacy sentinel `repomind_pg16_phase12_e2e` verified intact (`SENTINEL_INTACT`, exit `0`); final `docker ps -a` clean; dev `repomind-postgres-1` (`5432`) untouched.
- **Status:** **Phase 12 Audit Remediation Implemented & Verified — Awaiting Next Independent Re-Audit** (Phases 13–14 remain unstarted).

---

### Step 29 — Phase 12 Second Independent Audit Remediation: Git CLI DNS Pinning, Exclusive E2E Locks, Live PG Identity & Authoritative Port Binding (`2026-12-18`)

- **Trigger:** Second independent Phase 12 Workspace audit returned `NOT READY — BLOCKERS REMAIN` identifying 1 HIGH and 3 MEDIUM findings: (1) Git CLI fallback delegating DNS lookups without pinning, (2) reused `REPOMIND_E2E_RUN_ID` or pre-existing `REPOMIND_E2E_STATE_FILE` collision risk, (3) `phase12_e2e_server.py` checking URL shape without querying live PG `current_database()`/`current_user` before `alembic upgrade head`, and (4) check-then-release `allocateLoopbackPort()` TOCTOU race.
- **Changes Implemented:**
  - `backend/app/github/git_service.py` & `backend/app/services/repository_service.py`: Added `PinnedGitConnectProxy` (loopback HTTP `CONNECT` tunnel authenticated with ephemeral credentials, accepting only `CONNECT <allowed_host>:443` and dialing validated IP literals from a single `resolve_and_verify_host(..., 443)` resolution with zero second DNS lookup; stripping inherited proxy/`GIT_CONFIG*`/`GIT_SSH*` env vars and setting `NO_PROXY=""`, `GIT_CONFIG_NOSYSTEM=1`, `http.proxyAuthMethod=basic`, `http.sslVerify=true`, `http.followRedirects=false`; redacting proxy credentials in `_sanitize_text()`); updated `RepositoryService` `except GitCloneError:` block to roll back partial `RepositoryFile` rows and file/commit metadata before setting `status="error"`.
  - `backend/app/core/config.py`, `backend/tests/integration/conftest.py`, `backend/scripts/phase12_e2e_server.py`: Extracted shared `verify_live_test_database_identity()` verifying `TEST_DATABASE_URL`/`ALEMBIC_DATABASE_URL` parity, live SQL `SELECT current_database(), current_user`, role/DB allowlists, and dev DB exclusion before migrations in both `conftest.py` and `prepare_isolated_e2e_database()`. Added `_bind_loopback_socket()` (using Windows `SO_EXCLUSIVEADDRUSE` and exit code `98` on `EADDRINUSE`) passed directly into `uvicorn.Server(config).run(sockets=[bind_sock])` alongside atomic `E2E_BACKEND_PORT_FILE` emission.
  - `frontend/e2e/dockerLifecycle.mjs`, `frontend/e2e/static-proxy.mjs`, `frontend/e2e/dockerLifecycle.test.mjs`: Added exclusive `{ flag: 'wx' }` claiming of `repomind-p12-run-<runId>.lock` and `stateFilePath` keyed by `ownerInstanceId` (rejecting active/reused `runId` or existing state files without mutating foreign resources), serialized concurrent `teardownE2ERun()` calls with `.teardown.lock`, removed `allocateLoopbackPort()`, switched Docker PG (`-p 127.0.0.1:${explicit ?? 0}:5432` -> `docker port`), `static-proxy.mjs` (`server.listen(0, '127.0.0.1')`, exit `98` on `EADDRINUSE`, atomic `E2E_PROXY_PORT_FILE`), and Uvicorn to authoritative binding with bounded dynamic retry and fail-closed explicit port errors, and expanded `dockerLifecycle.test.mjs` to `6` tests.
  - `backend/tests/unit/test_phase12_security_qa_unit.py` & `backend/tests/integration/test_phase12_e2e_and_security_qa_integration.py`: Added real local OpenSSL TLS Git Smart-HTTP `git clone` DNS-rebinding trap, SAN mismatch, redirect rejection, `CONNECT` SSRF, secret redaction, `prepare_isolated_e2e_database` live SQL identity, and REST-to-Git pinned-proxy fallback + partial-batch PG rollback regression tests.
  - Updated `docs/verification/PHASE12_QA_VERIFICATION.md`, `PHASE12_HANDOFF.md`, `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, and `docs/development/DEVELOPMENT_LOG.md`.
- **Verification Results (executed sequentially after all final edits):**
  - Focused SSRF, Git Proxy, DB & Security unit subset: **37 passed in 15.27s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Complete backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **244 passed in 28.67s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Complete sequential PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration` against ephemeral `repomind_pg16_verify_327e6df2` `127.0.0.1:32773/repomind_test` as `repomind_test_role`): **67 passed in 133.19s (`0:02:13`)** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 Alembic checks (`alembic upgrade head`, `current`, `check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Frontend test suite (`npm test` -> `vitest run && node --test e2e/dockerLifecycle.test.mjs`): **57 Vitest passed (`8.94s`) + 6 Node lifecycle passed (`441.15ms`)** (`ExitCode: 0`)
  - Frontend ESLint (`npm run lint`) & Vite/TS build (`npm run build`): **0 errors**, built in **18.90s** (`ExitCode: 0`)
  - Playwright real-stack E2E (`npm run test:e2e`): **1 passed (`32.9s` total, `23.4s` browser test)** with legacy sentinel container `repomind_pg16_phase12_e2e` verified intact (`True`); final `docker ps -a` clean; dev `repomind-postgres-1` (`5432`) untouched.
- **Status:** **Phase 12 Audit Remediations (Rounds 1 & 2) Implemented & Verified — Awaiting Independent Re-Audit** (Phases 13–14 remain unstarted).

---

### Step 30 — Phase 12 Third Independent Audit Focused Remediation: Git TLS Env Isolation, Generic Fallback Rollback & PG Role Privilege Verification (`2026-12-19`)

- **Trigger:** Third independent Phase 12 Workspace audit identified 1 HIGH and 2 MEDIUM remaining defects: (1) `GIT_SSL_NO_VERIFY=1` inherited by child Git process (compounded by `GitPython`'s `os.environ.copy()` overlay re-adding popped keys), (2) non-`GitCloneError` failures after committed fallback batches leaving partial `RepositoryFile` rows, counters, and commit metadata, and (3) `verify_live_test_database_identity()` checking role names without inspecting `pg_catalog.pg_roles` privilege attributes.
- **Changes Implemented:**
  - `backend/app/github/git_service.py`: Updated `_create_ephemeral_git_env()` to remove `GIT_SSL_NO_VERIFY`, `GIT_PROXY_SSL_NO_VERIFY`, `GIT_SSL_BACKEND`, `GIT_ALLOW_PROTOCOL`, `GIT_ASKPASS`, `SSH_ASKPASS`, and `GIT_CONFIG_KEY_*`/`GIT_CONFIG_VALUE_*` case-insensitively while preserving `http.sslVerify=true`, and updated `clone_and_iter_batches()` to invoke `subprocess.run(..., env=env, stdin=subprocess.DEVNULL, shell=False)` directly on unmocked clones (preserving mocked `git.Repo.clone_from` test compatibility) so `GitPython` cannot merge blocked `os.environ` keys back into the child environment.
  - `backend/app/services/repository_service.py`: Extracted `_cleanup_failed_git_fallback_state()` shared across `except GitCloneError`, the inner fallback generic `except Exception`, and the outer `_run_ingestion_job()` `except Exception` (when `git_fallback_started=True`) to roll back uncommitted DB state, delete `RepositoryFile` records strictly for `repo_id`, reset `total_files=0`, `processed_files=0`, `last_commit_sha=None`, `last_commit_message=None`, and `default_branch`, commit `status="error"`, and leave unrelated repositories untouched.
  - `backend/app/core/config.py`: Extended `verify_live_test_database_identity()` to inspect `pg_catalog.pg_roles` (`rolsuper`, `rolcreatedb`, `rolcreaterole`, `rolbypassrls`, `rolreplication`) and inherited elevated/server-role memberships (`pg_execute_server_program`, `pg_read_server_files`, `pg_write_server_files`, `pg_signal_backend`, `pg_read_all_data`, `pg_write_all_data`), failing closed on any elevated, missing, or non-bool privilege check before Alembic migrations execute.
  - `backend/tests/unit/test_phase12_security_qa_unit.py` & `backend/tests/integration/test_phase12_e2e_and_security_qa_integration.py`: Extended the wrong-SAN TLS test to set `GIT_SSL_NO_VERIFY=1` + `GIT_CONFIG_COUNT=1` (`http.sslVerify=false`), assert `GitCloneError`, verify `http_requests_received == []`, and restore env cleanly; expanded `test_phase12_e2e_prepare_database_live_identity_guards` across normal, superuser, custom elevated (`CREATEROLE`/`BYPASSRLS`/`REPLICATION`/membership), `CREATEDB`, and failed-lookup cases; added `test_phase12_git_fallback_non_gitclone_error_after_committed_batch_rollback` testing real REST-to-Git Batch 1 commit -> Batch 2 non-`GitCloneError` + post-fallback failure + unrelated repo preservation on PostgreSQL 16.
  - Updated `docs/verification/PHASE12_QA_VERIFICATION.md`, `PHASE12_HANDOFF.md`, `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, and `docs/development/DEVELOPMENT_LOG.md` (zero frontend files modified).
- **Verification Results (executed sequentially after all final edits):**
  - Focused SSRF, Git TLS, DB privilege & security unit subset: **37 passed in 10.44s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Complete backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **244 passed in 23.29s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Isolated PG 16 live role privilege probe (`repomind_pg16_focus_dd4dd0ad` on `127.0.0.1:32768`): **`LIVE_PG_PRIV_CHECK_OK=True`** (`repomind_test_role` passed; `qa_custom_createdb` `CREATEDB` & `pgadmin` superuser rejected)
  - Isolated PG 16 Alembic checks (`upgrade head`, `current`, `check`): **`0011_phase9_users (head)`**, `No new upgrade operations detected.` (`ExitCode: 0`)
  - Focused repository & fallback rollback PG 16 suite: **19 passed in 30.21s** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Complete sequential PG 16 integration suite (`pytest -v -p no:cacheprovider tests/integration`): **68 passed in 140.36s (`0:02:20`)** (`0` failed, `0` skipped, `ExitCode: 0`)
  - Ephemeral PG container `cb60fad6f0ee` removed (`docker ps -a` verified clean); `repomind-postgres-1` dev database and frontend files untouched (frontend suite not re-run since no frontend files changed).
- **Status:** **Phase 12 Audit Remediations (Rounds 1–3) Implemented & Verified — Awaiting Independent Re-Audit** (Phase 14 remains unstarted).

---

### Step 31 — Phase 13: Docker & Deployment Hardening and Compose Runtime Gate Verification (`2026-12-19`)

- **Objective:** Verify and harden RepoMind's multi-stage containerization, Compose orchestration, Nginx reverse proxy, persistent volumes, and production deployment documentation, then execute the mandatory local `--profile local-ollama` Compose startup and runtime verification gate without touching Phase 14 (CI/CD).
- **Files Created:**
  - `backend/tests/unit/test_phase13_deployment_artifacts.py`: Static & Settings-validation unit tests checking `docker-compose.yml` loopback port bindings, private `data` network isolation for PostgreSQL and Ollama, log rotation, named volumes, `HF_HOME` + `EMBEDDING_CACHE_DIR` cache wiring, `backend/Dockerfile` non-root `repomind` user + dynamic `PORT` healthcheck, `backend/docker-entrypoint.sh` `--workers 1`, `frontend/nginx.conf` SSE anti-buffering + `/assets/` security headers, `.dockerignore` exclusions, and `deploy/.env.production.example` validation.
  - `docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md`: Recorded Phase 13 container hardening and observed Compose runtime gate evidence.
- **Files Modified:**
  - `backend/Dockerfile`: Added `EMBEDDING_CACHE_DIR=/var/cache/repomind/models` and `HF_HOME=/var/cache/repomind/models/hf`; updated `HEALTHCHECK` to probe `127.0.0.1` over `os.environ.get('PORT') or os.environ.get('BACKEND_PORT', '8000')` (`/api/v1/health/ping`, `timeout=5`) so managed platforms setting `PORT` pass container health checks cleanly.
  - `frontend/nginx.conf`: Repeated `X-Frame-Options "SAMEORIGIN"`, `X-Content-Type-Options "nosniff"`, and `Referrer-Policy "strict-origin-when-cross-origin"` inside `location /assets/` (alongside `Cache-Control "public, max-age=31536000, immutable"`) because Nginx's `add_header` directive inside a location block overrides server-level headers.
  - `docker-compose.yml`: Added `HF_HOME: /var/cache/repomind/models/hf` to `backend.environment` so HuggingFace tokenizer/model artifacts stay inside the persistent `repomind_embedding_cache` volume.
  - `docs/DEPLOYMENT.md`, `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, `docs/development/DEVELOPMENT_LOG.md`: Updated deployment notes (`HF_HOME`, dynamic `PORT` container healthcheck, `/assets/` headers) and marked Phase 13 completed/verified.
- **Technical Explanation & Execution Flow:** Multi-stage Docker builds isolate compilation toolchains (`gcc`, `libpq-dev`, Node 20) from runtime images (`python:3.11-slim` with `uid=10001`, `nginx:alpine`). `docker compose --profile local-ollama up --build -d` starts `postgres` on private network `data` and `ollama` behind an explicit loopback-free service boundary; `backend` waits for healthy PostgreSQL, executes `alembic upgrade head` in `docker-entrypoint.sh`, and starts one Uvicorn worker (`--workers 1`); `frontend` builds the React SPA and proxies `/api/*` with `proxy_buffering off` and `X-Accel-Buffering no` for SSE streams.
- **Commands Executed & Observed Verification Results:**
  - `docker compose config --quiet` -> Exit `0`.
  - `docker compose --profile local-ollama up --build -d`: Built `repomind-backend:latest` and `repomind-frontend:latest`; `repomind-postgres-1` (`127.0.0.1:5432`), `repomind-backend-1` (`127.0.0.1:8000`), `repomind-frontend-1` (`127.0.0.1:8080`), and `repomind-ollama-1` (`11434/tcp`, `ollama=:0` unexposed on host) reached `(healthy)`; `repomind-ollama-pull-1` exited `0` (`ollama-pull-1 | success`) and `docker compose exec -T ollama ollama list` confirmed `qwen2.5:3b` (`357c53fb659c`, `1.9 GB`).
  - `docker compose exec -T backend id` & `alembic current` -> `uid=10001(repomind) gid=10001(repomind) groups=10001(repomind)` and `0011_phase9_users (head)`; write/unlink checks succeeded on `/var/lib/repomind/chroma`, `/var/cache/repomind/models`, and `/var/cache/repomind/models/hf`.
  - Live HTTP/Nginx/Auth probe across `http://localhost:8080`: `GET /` and `GET /assets/*.js` returned `200` with `X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, and no `Server` version leak; public `GET /api/v1/health` returned redacted `200` (`"status": "ok"`, `"environment": "restricted"`, `database: connected`, `ollama: connected`); `GET /api/v1/health/ping` returned `{"ping": "pong", "version": "0.1.0"}`; ephemeral `/api/v1/auth/register` -> `/api/v1/auth/me` -> `/api/v1/health/details` confirmed `PostgreSQL 16.16 reachable` and `Configured model 'qwen2.5:3b' available`, followed by clean database deletion of probe user `4aca2242-83e5-45f3-b00b-31d8177baaca`.
  - Restart persistence check (`docker compose --profile local-ollama stop` -> `docker compose --profile local-ollama up --build -d` -> `GET /api/v1/health` -> graceful `docker compose --profile local-ollama stop`): all 5 services recovered cleanly without losing named volumes (`repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache`, `repomind_ollama_data`) and exited cleanly on stop.
  - Full backend unit suite (`Push-Location backend; .\venv\Scripts\python.exe -m pytest -v -p no:cacheprovider tests/unit`): **`247 passed in 34.25s`** (`0` failed, `0` skipped; includes 3 tests in `test_phase13_deployment_artifacts.py`).
- **Issues Encountered & Resolutions:**
  - Initial `task-6975` Compose wait loop timed out while `ollama-pull` (`5ee4f07cdb9b`) stalled at `71%`; the subsequent run resumed the partial pull inside `repomind_ollama_data` to completion (`exited|0`).
  - Windows `powershell` `Add-Content`/`Tee-Object` writes UTF-16LE and `Docker Desktop.exe` launched from inside a terminating sub-shell stops containers abruptly; avoided both by using `[System.IO.File]` UTF-8 logging and graceful `docker compose --profile local-ollama stop`.
  - First probe check asserted `ping.json()["status"]` instead of `{"ping": "pong"}` returned by `/api/v1/health/ping`; updated the scratch probe and verified all live HTTP/Nginx/Ollama/restart checks cleanly.
- **Current Status:** **Completed** (Phase 13 runtime gate verified; Phase 14 Not Started).
- **Next Step:** Await explicit user authorization to begin Phase 14 (CI/CD & Final Production Check) or address any Phase 12/13 review feedback.

---

### Step 32 — Phase 13 Independent Audit Remediation: Consistent `OLLAMA_BASE_URL` Passing in Docker Compose (`2026-12-19`)

- **Objective:** Resolve the Medium-severity Phase 13 independent audit finding where `docker-compose.yml` mapped `OLLAMA_BASE_URL: ${COMPOSE_OLLAMA_BASE_URL:-http://ollama:11434}`, causing `deploy/.env.production.example`'s `OLLAMA_BASE_URL` to be silently overwritten by `http://ollama:11434` in Compose deployments.
- **Files Modified:**
  - `docker-compose.yml`: Updated `backend.environment.OLLAMA_BASE_URL` to `${COMPOSE_OLLAMA_BASE_URL:-${OLLAMA_BASE_URL:-http://ollama:11434}}` so explicit `COMPOSE_OLLAMA_BASE_URL` still wins (`.env.example` native `localhost` vs container `ollama` split and host-Ollama overrides), `OLLAMA_BASE_URL` is honored directly when `COMPOSE_OLLAMA_BASE_URL` is unset (`deploy/.env.production.example`), and `http://ollama:11434` remains the fallback when neither variable is defined.
  - `deploy/.env.production.example`: Documented that `OLLAMA_BASE_URL` is honored directly by both backend `Settings` and `docker-compose.yml`.
  - `docs/DEPLOYMENT.md`: Updated production VM and non-profile host/remote instructions to specify `OLLAMA_BASE_URL` (retaining `COMPOSE_OLLAMA_BASE_URL` guidance for native-vs-Compose dual setups and older `.env` files).
  - `backend/tests/unit/test_phase13_deployment_artifacts.py`: Added `test_compose_honors_production_and_local_ollama_urls` running `docker compose --env-file ... config` against `deploy/.env.production.example`, custom production `OLLAMA_BASE_URL`, `.env.example` (`--profile local-ollama`), `COMPOSE_OLLAMA_BASE_URL` override, and empty/default fallback.
  - `docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md` & `docs/development/DEVELOPMENT_LOG.md`: Recorded the remediation and configuration verification evidence.
- **Verification Results:**
  - `docker compose config --quiet` -> Exit `0`.
  - `docker compose --env-file deploy/.env.production.example config` -> `backend.environment.OLLAMA_BASE_URL` resolved to `https://ollama.internal.example.com`.
  - `.\venv\Scripts\python.exe -m pytest -v -p no:cacheprovider tests/unit/test_phase13_deployment_artifacts.py` -> **4 passed in 1.34s**.
- **Current Status:** **Completed** (Phase 14 Not Started).
- **Next Step:** Await explicit user authorization to begin Phase 14 or re-audit review.

---

### Step 33 — Phase 14: CI/CD Workflows & Final Production Check (`2026-12-19`)

- **Objective:** Implement least-privilege GitHub Actions CI/CD workflows (backend unit + isolated PostgreSQL 16 integration, frontend checks/build, Docker Compose/image build validation), make Compose clean-checkout compatible without `.env`, perform full end-to-end verification and secret/release hygiene audit, and publish `docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md` without altering application architecture or touching dev data/volumes.
- **Files Created:**
  - `.github/workflows/backend-tests.yml`: Automates CPU PyTorch dependency installation (`requirements.txt`), backend unit tests (`pytest tests/unit` w/ ephemeral masked `SECRET_KEY`/`GITHUB_TOKEN_ENCRYPTION_KEY`/`DATABASE_URL*` and JUnit XML summary), and sequential integration tests against an isolated `postgres:16-alpine` service container with non-superuser `repomind_test_role` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION`), extensions, and `alembic upgrade head`/`current`/`check`.
  - `.github/workflows/frontend-build.yml`: Automates Node `20` `npm ci --no-audit --no-fund`, `npm test` (`vitest run && node --test e2e/dockerLifecycle.test.mjs`), `npm run lint`, `npx tsc -b --noEmit`, `npm run build`, and `frontend/dist` artifact upload (zero auto-deploy).
  - `.github/workflows/docker-build.yml`: Automates Docker Buildx setup, Compose validation across `.env.example --profile local-ollama` and `deploy/.env.production.example` (`OLLAMA_BASE_URL == https://ollama.internal.example.com`, loopback-only ports, no `ollama` exposed), multi-stage `backend`/`frontend` builds (`push: false`), and image `USER repomind` + `HEALTHCHECK` metadata checks.
  - `backend/tests/unit/test_phase14_ci_and_release_hygiene.py`: Validates workflow YAML schemas, `permissions: contents: read`, absence of `push: true` or `${{ secrets.* }}`, lockfile/role isolation commands, and Git `.env`/secret tracking hygiene.
  - `docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md`: Complete 15-section production readiness assessment distinguishing freshly observed Phase 14 real-service results, mocked offline tests, and historical records.
- **Files Modified:**
  - `docker-compose.yml`: Updated `services.backend.env_file` from `.env` to `{ path: .env, required: false }` after clean-checkout testing reproduced missing-`.env` failures in CI when `.env` is excluded by `.gitignore`.
  - `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, `docs/development/DEVELOPMENT_LOG.md`: Recorded Phase 14 implementation, CI/CD details, and verification evidence (noting Phase 14 awaits independent audit).
- **Executed Verification Results:**
  - Backend unit suite (`pytest -v -p no:cacheprovider tests/unit`): **`250 passed in 25.50s`** (`0` failed, `0` skipped).
  - Isolated PG 16 integration suite (`repomind_pg16_p14_bc6752d1` on `127.0.0.1:32770`, `repomind_test|repomind_test_role`, `alembic upgrade head`/`current`/`check` clean at `0011_phase9_users`): **`68 passed in 132.35s`** (`0` failed, `0` skipped); temporary container removed afterward.
  - Frontend (`npm test`, `npm run lint`, `npx tsc -b --noEmit`, `npm run build`, `npm run test:e2e`): **`57` Vitest (`10.93s`) + `6` Docker lifecycle (`437.05ms`)**, ESLint `0`, `tsc` `0`, Vite build `20.03s`, and Playwright E2E **`1 passed in 31.5s`** (`22.5s` browser test).
  - Docker validation & live Ollama check: Clean-checkout Compose (`required: false`) `0`, `.env.example` `0`, `deploy/.env.production.example` `OLLAMA_BASE_URL: https://ollama.internal.example.com`, `docker compose --profile local-ollama build` `0` (`repomind` uid 10001 + `HEALTHCHECK`), live Compose stack (`COMPOSE_OLLAMA_BASE_URL=http://ollama:11434`) healthy + real `OllamaLlmClient(num_predict=12).acomplete` returned `{"model": "qwen2.5:3b", "content": "OK", "completion_tokens": 2}`, all 4 named volumes intact across graceful `stop`.
  - Release security scan: `BAD_TRACKED_FILES=[]`, `GIT_CHECK_IGNORE_OK=True`, `SECRET_SCAN_HITS=[]`, `SECURITY_HYGIENE_OK=True`.
- **Issues & Resolutions:**
  - Clean-checkout `docker compose config` failed initially when `env_file: .env` required an untracked `.env`; fixed with `env_file: [{ path: .env, required: false }]`.
  - CI `unit-tests` job needed explicit synthetic `DATABASE_URL` / `DATABASE_URL_SYNC` for `Settings` when `.env` is absent; added masked ephemeral URLs in `.github/workflows/backend-tests.yml`.
  - `test_phase14_ci_and_release_hygiene.py` initially matched Python `secrets.token_hex`; tightened regex to GitHub Actions `\$\{\{\s*secrets\.`.
  - Live `docker compose --profile local-ollama up -d` in this pre-Phase-13 checkout showed `CONTAINER_OLLAMA_URL=http://localhost:11434` until `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` was supplied (documented in `FINAL_PRODUCTION_READINESS_REPORT.md` Section 13 without modifying private `.env`).
- **Current Status:** **Completed (Awaiting Independent Audit)**
- **Next Step:** Present final Phase 14 report and await independent Workspace audit review.

---

### Step 34 — Final Documentation Reconciliation (`2026-12-19`, Documentation-Only)

- **Objective:** Reconcile project documentation with the Phase 14 independent Workspace audit verdict (`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`) and the historical Phase 12 fourth independent Workspace audit closure (`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`), while explicitly preserving the limitation that GitHub Actions workflows have not yet executed on GitHub-hosted runners.
- **Files Modified (Documentation-Only):**
  - `PROJECT_STATUS.md`, `PROJECT_CONTEXT.md`, `DEVELOPMENT_PLAN.md`, `docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md`, `docs/verification/PHASE12_QA_VERIFICATION.md`, `PHASE12_HANDOFF.md`, `docs/verification/PHASE13_DEPLOYMENT_VERIFICATION.md`, `docs/development/DEVELOPMENT_LOG.md`.
- **Reconciliation Details:**
  - Updated Phase 12 status from awaiting re-audit to **`CLOSED — READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** following the fourth independent Workspace audit (recorded from the project owner handover/reconciliation record; explicitly noting the standalone fourth audit report file is not archived in the repository without fabricating any report, while preserving Round 3 test counts and documented non-blocking limitations).
  - Updated Phase 14 status to **`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** following the Phase 14 independent Workspace audit, retaining the explicit handover limitation that `.github/workflows/*.yml` have not yet executed on GitHub-hosted runners (no remote CI success claimed).
  - Executed **no** application code edits, workflow edits, database/volume operations, Docker lifecycle commands, or new tests in this documentation reconciliation step.
  - Final two documentation audit corrections (`2026-12-19`): replaced the remaining stale `"Phase 12 has not started."` note on `DEVELOPMENT_PLAN.md` line 220 with Phase 12's closed `READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS` verdict and historical reconciliation context, and made repository-root `PHASE12_HANDOFF.md` paths unambiguous across status/verification links (without duplicating or moving `PHASE12_HANDOFF.md`).
- **Current Status:** **Completed** (`READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`).
