# Phase 13 — Docker & Deployment Verification Record

> Updated `2026-12-19` after completing Phase 13 hardening adjustments and executing the full local Docker Compose (`--profile local-ollama`) build, runtime health, HTTP/Nginx proxy, persistent volume, restart persistence, and backend unit test suite.
> **Status:** **Independently Approved — `READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS`** *(Includes post-audit `OLLAMA_BASE_URL` remediation below; historical note: Phases 12 and 14 also hold `READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS` verdicts in [`FINAL_PRODUCTION_READINESS_REPORT.md`](FINAL_PRODUCTION_READINESS_REPORT.md)).*

---

## Artifacts Verified & Hardened in Phase 13

| Component | Path | Key Phase 13 Properties & Adjustments Verified |
|---|---|---|
| Backend Dockerfile | [`backend/Dockerfile`](../../backend/Dockerfile) | Multi-stage `python:3.11-slim` builder + minimal runtime (`git`, `libpq5`, `libgomp1`, CPU PyTorch `2.10.0+cpu`), non-root runtime user `repomind` (`uid=10001`), `EMBEDDING_CACHE_DIR=/var/cache/repomind/models`, `HF_HOME=/var/cache/repomind/models/hf`, dynamic `HEALTHCHECK` reading `PORT` -> `BACKEND_PORT` -> `8000` over `127.0.0.1` `/api/v1/health/ping` (`timeout=5`). |
| Backend Entrypoint | [`backend/docker-entrypoint.sh`](../../backend/docker-entrypoint.sh) | Executes `alembic upgrade head` before launching single-worker `uvicorn app.main:app --workers 1` on `"${PORT:-${BACKEND_PORT:-8000}}"`. |
| Frontend Dockerfile | [`frontend/Dockerfile`](../../frontend/Dockerfile) | Multi-stage `node:20-alpine` (`npm ci --no-audit --no-fund && npm run build`) + `nginx:alpine` serving static assets via `/etc/nginx/templates/default.conf.template` (`BACKEND_URL=http://backend:8000`, `NGINX_PORT=80`). |
| Nginx Configuration | [`frontend/nginx.conf`](../../frontend/nginx.conf) | `server_tokens off`, `client_max_body_size 10m`, SSE `/api/` proxying (`proxy_buffering off`, `X-Accel-Buffering no`), SPA fallback `try_files`, and security headers (`X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`) preserved in both `server` and `location /assets/` (`Cache-Control: public, max-age=31536000, immutable`). |
| Compose Stack | [`docker-compose.yml`](../../docker-compose.yml) | Loopback host bindings only (`127.0.0.1:8080`, `127.0.0.1:8000`, `127.0.0.1:5432`), private `data` network isolating PostgreSQL and Ollama from `edge`, no host port on `ollama`, optional `local-ollama` profile + `ollama-pull` (`qwen2.5:3b`), `HF_HOME: /var/cache/repomind/models/hf`, `json-file` log rotation, and named volumes (`repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache`, `repomind_ollama_data`). |
| Templates & DB Init | [`.env.example`](../../.env.example), [`backend/.env.example`](../../backend/.env.example), [`deploy/.env.production.example`](../../deploy/.env.production.example), [`deploy/nginx/repomind.conf.example`](../../deploy/nginx/repomind.conf.example), [`database/init.sql`](../../database/init.sql), [`backend/.dockerignore`](../../backend/.dockerignore), [`frontend/.dockerignore`](../../frontend/.dockerignore) | Safe non-secret placeholders (`CHANGE_ME` rejected by `Settings` in production), production Nginx TLS proxy reference, extension initialization SQL, and `.dockerignore` exclusions preventing `.env`, tests, logs, and local caches from entering build contexts. |
| Phase 13 Tests | [`backend/tests/unit/test_phase13_deployment_artifacts.py`](../../backend/tests/unit/test_phase13_deployment_artifacts.py) | Validates Compose loopback bindings, private network isolation, log rotation, `HF_HOME`/cache env wiring, Dockerfile `HEALTHCHECK`/non-root/`--workers 1`, Nginx SSE & asset security headers, `.dockerignore` exclusions, and `deploy/.env.production.example` `Settings` validation. |

---

## Executed Runtime Gate & Verification Summary

| Check | Command / Action | Actual Result |
|---|---|---|
| Compose Schema Check | `docker compose config --quiet` | Exit `0` |
| Full Stack Build & Startup | `docker compose --profile local-ollama up --build -d` | Built `repomind-backend:latest` and `repomind-frontend:latest`; `repomind-postgres-1`, `repomind-backend-1`, `repomind-frontend-1`, and `repomind-ollama-1` all reached `(healthy)`; `repomind-ollama-pull-1` exited `0` (`ollama-pull-1 \| success`). |
| Host Port & Isolation Check | `docker compose port ...` / `docker compose ps -a` | `frontend=127.0.0.1:8080`, `backend=127.0.0.1:8000`, `postgres=127.0.0.1:5432`, `ollama=:0` (no host port exposure). |
| Non-Root Backend & Migrations | `docker compose exec -T backend id` & `alembic current` | `uid=10001(repomind) gid=10001(repomind) groups=10001(repomind)`; `0011_phase9_users (head)`. |
| Persistent Volume Writability | Write/unlink probe in `/var/lib/repomind/chroma`, `/var/cache/repomind/models`, `/var/cache/repomind/models/hf` + `docker volume ls --filter name=repomind_` | `WRITABLE_VOLUMES_OK=True`; all 4 named volumes present (`repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache`, `repomind_ollama_data`). |
| Ollama Model Inside Compose | `docker compose exec -T ollama ollama list` | `qwen2.5:3b` (`357c53fb659c`, `1.9 GB`) pulled and available inside `repomind-ollama-1`. |
| Live HTTP / Nginx / Auth Probes | `http://localhost:8080/`, `/assets/*.js`, `/api/v1/health`, `/api/v1/health/ping`, `POST /api/v1/auth/register`, `GET /api/v1/auth/me`, `GET /api/v1/health/details` | `GET /` `200` with `X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, no Server version banner; `/assets/*.js` `200` with `nosniff` + `immutable`; public `/health` redacted (`"environment": "restricted"`, `"configuration": {}`, `database: connected`, `ollama: connected`); `/ping` `{"ping": "pong", "version": "0.1.0"}`; authenticated `/health/details` `200` reporting `PostgreSQL 16.16 reachable` and `Configured model 'qwen2.5:3b' available`. Ephemeral probe user deleted cleanly after check. |
| Restart Persistence Check | `docker compose --profile local-ollama stop` -> `docker compose --profile local-ollama up --build -d` (volumes retained) -> `http://localhost:8080/api/v1/health` -> graceful `stop` | All 5 services recovered (`postgres`, `backend`, `frontend`, `ollama` healthy; `ollama-pull` exited `0`); `/api/v1/health` returned `200` (`"status": "ok"`); graceful `stop` left volumes intact without destructive `--volumes`. |
| Full Backend Unit Suite (Post-Final-Edit) | `Push-Location backend; .\venv\Scripts\python.exe -m pytest -v -p no:cacheprovider tests/unit` | **`247 passed in 34.25s`** (`0` failed, `0` skipped), including `3` new tests in `tests/unit/test_phase13_deployment_artifacts.py`. |

---

## Scope & Documented Operational Notes

- PostgreSQL integration tests (`tests/integration`) and Phase 12 Playwright E2E checks were not re-run in Phase 13 because no Python application routes/services, database models/migrations, or `frontend/src/*` components changed during Phase 13 (multi-stage frontend Vite compilation `npm ci && npm run build` executed inside the `repomind-frontend` Docker build and live served output passed HTTP/Nginx probes).
- Compose binds services strictly to `127.0.0.1` and deploys one backend Uvicorn worker (`--workers 1`) matching process-local repository locks, inference semaphores, rate-limit `MemoryStorage`, and local ChromaDB storage constraints documented in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Independent Audit Remediation Addendum (`2026-12-19` — Production `OLLAMA_BASE_URL` Consistency)

- **Finding:** `deploy/.env.production.example` configured `OLLAMA_BASE_URL=https://ollama.internal.example.com`, while `docker-compose.yml` mapped `OLLAMA_BASE_URL: ${COMPOSE_OLLAMA_BASE_URL:-http://ollama:11434}` — causing Compose to overwrite `OLLAMA_BASE_URL` with `http://ollama:11434` when `COMPOSE_OLLAMA_BASE_URL` was unset.
- **Resolution:**
  - Updated [`docker-compose.yml`](../../docker-compose.yml) to `OLLAMA_BASE_URL: ${COMPOSE_OLLAMA_BASE_URL:-${OLLAMA_BASE_URL:-http://ollama:11434}}`, preserving `COMPOSE_OLLAMA_BASE_URL` precedence (`.env.example` native-vs-Compose split and host overrides), honoring `OLLAMA_BASE_URL` directly when `COMPOSE_OLLAMA_BASE_URL` is unset (such as `deploy/.env.production.example`), and retaining the `http://ollama:11434` fallback when neither variable is defined.
  - Clarified usage in [`deploy/.env.production.example`](../../deploy/.env.production.example) and [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md) (plus migration note for pre-Phase-13 `.env` files that set `OLLAMA_BASE_URL=http://localhost:11434` without `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434`).
  - Added `test_compose_honors_production_and_local_ollama_urls` to [`backend/tests/unit/test_phase13_deployment_artifacts.py`](../../backend/tests/unit/test_phase13_deployment_artifacts.py) exercising `docker compose --env-file ... config` across `deploy/.env.production.example`, custom production `OLLAMA_BASE_URL`, `.env.example` (`--profile local-ollama`), `COMPOSE_OLLAMA_BASE_URL` override, and empty/default configuration.
- **Verification:** `docker compose config --quiet` exited `0`, `docker compose --env-file deploy/.env.production.example config` emitted `OLLAMA_BASE_URL: https://ollama.internal.example.com`, and `tests/unit/test_phase13_deployment_artifacts.py` passed (`4 passed in 1.34s`).
