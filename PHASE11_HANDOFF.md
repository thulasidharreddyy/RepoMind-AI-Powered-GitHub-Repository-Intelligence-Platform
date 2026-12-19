# RepoMind Phase 11 handoff and completion note

> Updated `2026-12-17` — **Phase 11 (Backend API Completion) is complete and verified** (`236` backend unit tests + `64` isolated PostgreSQL 16.16 integration tests passing after two-stage login admission and body-timeout remediation). Phase 12 has not started. See [API Reference & Security](docs/api/API_REFERENCE_AND_SECURITY.md), [Verification Record](docs/verification/PHASE11_REMEDIATION_VERIFICATION.md), and [Current status](PROJECT_STATUS.md).

Phases 0–11 are implemented. Phase 9 was independently approved as **READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS**. Phase 10 M1–M8 are complete. Phase 11 hardened rate limiting, API contracts, error scrubbing, public `/health` minimization, and production OpenAPI visibility without altering Phase 10 frontend work or Phase 6/9 behavior. Phase 12 requires explicit authorization before starting. [Current status](PROJECT_STATUS.md) · [Roadmap](DEVELOPMENT_PLAN.md)

The final Phase 6 correction passed 149 focused unit and 19 isolated PostgreSQL 16.16 integration tests. Assignment expressions and loop targets no longer inherit stale parameter provenance in the audited redirects. Ambiguous writes leave findings unverified, while genuine earlier aliases retain their provenance. Static analysis has bounded coverage, and historical findings retain their original classifications. Live Ollama inference was outside that run. [Phase 6 handoff](PHASE6_HANDOFF.md)

M8 recorded 57 frontend tests, ESLint, TypeScript and production build passing, plus browser checks with fixtures. The real API checks covered health and unauthenticated rejection. The authenticated registration-to-citation browser journey remains open because PostgreSQL was unavailable during M8. The later Phase 6 database run is separate evidence. [Phase 10 verification](docs/PHASE10_IMPLEMENTATION_PLAN.md#8-verification-and-release-risks)

## Architecture and routes

- **Backend.** Python 3.11, FastAPI and Uvicorn, async SQLAlchemy 2 and Alembic, PostgreSQL 16 for relational records, and persistent in-process ChromaDB for embeddings. Tree-sitter parses repository source. Sentence Transformers supplies CPU embeddings. LangChain/Ollama serves RAG, and LangGraph orchestrates bounded, read-only specialists. SSE carries chat, agent and comparison streams. [Architecture](ARCHITECTURE.md)
- **Phase 9 ownership.** Migration `0011_phase9_users` introduces users and user-scoped repository uniqueness. Nullable legacy ownership preserves historical rows and keeps them out of authenticated listings. Direct bcrypt verifies passwords. Signed JWTs use 30-minute access and seven-day refresh defaults. `get_current_user` checks the active account. Domain services enforce ownership and return cross-user `404` before busy `409`. Refresh is stateless and sign-out clears browser state. There is no server logout or revocation list. [Auth architecture](docs/18_USER_MANAGEMENT_AND_AUTH.md)
- **Phase 10 frontend.** React 18, TypeScript, Vite and Tailwind. `App.tsx` owns React Router, protected layouts and a TanStack Query client scoped by user ID, session ID and generation. `authFetch` handles single-flight refresh and stale-response protection. Preserve same-tab and cross-tab isolation, request cancellation and source attribution. Motion respects reduced-motion preferences. Prism, React Flow and deferred, sanitized Mermaid render source and graphs. [Frontend entry](frontend/src/App.tsx) · [Route map](docs/PHASE10_IMPLEMENTATION_PLAN.md#2-page-traceability)

| Area | Frontend routes |
|---|---|
| Public entry | `/`, `/login`, `/register` |
| Account workspace | `/dashboard`, `/repositories/new`, `/history`, `/compare`, `/settings` |
| Repository workspace | `/repositories/:repoId` with subroutes `/code`, `/chat`, `/agents`, `/docs`, `/security`, `/visualization`, `/dependencies` |
| Transitional tools | `/workspace` |

## Backend contracts and first Phase 11 work

The API prefix is `/api/v1`. FastAPI serves Swagger at `/api/docs` and OpenAPI JSON at `/api/openapi.json`. [Router](backend/app/api/v1/router.py) · [Schemas](backend/app/schemas)

| Contract | Existing behavior |
|---|---|
| Health and auth | `GET /health` and `/health/ping`. Public `POST /auth/register`, `/auth/login`, `/auth/refresh`. Protected `GET /auth/me`. |
| Repositories | `/repositories` lists owned records. `POST /repositories/connect` starts ingestion. Repository subroutes expose status, tree, files, code units, analysis, embeddings and dependency graphs. Disconnect and clearing embeddings are separate operations. |
| Chat and agents | `/chat/retrieve`, `/chat/ask`, `/chat/stream` and conversation history. `/agents/run`, `/agents/stream` and run history. Docs and Security are read-only specialist presets. |
| Comparison | `/comparisons/run`, `/comparisons/stream`, and saved comparisons. Preserve ordered repository IDs and side-specific citation provenance. Historical snapshots may outlive repository references. |

1. Define and test authentication and API rate limits, beginning with registration, login and refresh. Specify the identity key, trusted proxy policy, thresholds, `429` response and retry behavior. Preserve generic login errors and ownership protections. Keep request-rate policies distinct from agent admission and inference limits.
2. Review Pydantic validation, OpenAPI and existing success/error payloads against their callers. Cover valid and invalid requests, SSE/media types, authorization order and safe error details. Review which health and docs details should be reachable outside a trusted environment.
3. Keep Uvicorn on one worker while locks, read leases, shutdown recovery and inference permits are process-local. Preserve the existing API clients, schemas and migration history. Seek authorization for material contract changes. Redis/Celery and server-side JWT revocation remain deferred.

## Development and verification

- Use the existing local Compose stack or the documented manual setup. Compose publishes frontend `8080`, API `8000` and PostgreSQL `5432` on loopback by default. Vite listens on `5173` and proxies `/api` to the local backend. The optional `local-ollama` Compose profile keeps its Ollama port private. Host Ollama commonly listens on `11434`. Compose backend startup applies migrations. [Deployment guide](docs/DEPLOYMENT.md)
- Development entry points are `npm run dev` from `frontend/` and `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000` from `backend/` using the project Python environment. Start dependencies through the approved local workflow. Keep database credentials, signing keys and repository credentials in private environment configuration.
- Run relevant backend unit tests through `python -m pytest tests/unit` and targeted integration tests through the existing fixtures. Frontend checks use `npm test`, `npm run lint` and `npm run build` from `frontend/`. The build includes TypeScript. Preserve all assertions and distinguish fixture, database-backed and live inference evidence.
- Before any integration or migration test, set `TEST_DATABASE_URL` to an isolated PostgreSQL database ending in `_test` with its own role. Verify the host, port, live database and role, and confirm migration configuration targets that same database. Tests that share a database run sequentially. The verified Phase 6 example used a temporary PostgreSQL 16.16 instance at `127.0.0.1:55432/repomind_test`. Never point fixtures or cleanup at development `repomind` or its Docker volume. [Test fixtures](backend/tests/integration/conftest.py)
- Keep deployment on trusted local interfaces or behind an invite-only gateway while public hardening and release QA remain open. Keep PostgreSQL, Chroma and Ollama private. Treat CORS as browser policy. Treat repository text as untrusted. Keep agents read-only, sanitize public errors and preserve source provenance.
- **Preserve the existing working tree.** Inspect staged, unstaged and untracked work before editing. Preserve Codex and Antigravity changes, the lockfiles, migration history, tests and milestone records. Avoid resets, stashes, cleans, commits, pushes and data or volume changes without explicit authorization. Keep RepoMind-Studio separate. [Workspace instructions](AGENTS.md)
