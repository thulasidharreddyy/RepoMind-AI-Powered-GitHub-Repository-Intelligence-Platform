# RepoMind API Reference & Phase 11 Hardening

> Current through **Phase 11 — Backend API Completion** (`2026-12-17`).  
> Base Prefix: `/api/v1` | Swagger UI (dev/test default): `/api/docs` | ReDoc: `/api/redoc` | OpenAPI JSON: `/api/openapi.json`

---

## 1. Rate Limiting Architecture (`app/security/rate_limit.py`)

RepoMind enforces sliding-window rate limiting across public and protected endpoints using **`slowapi==0.1.9`** and **`limits==5.8.0`** (`MovingWindowRateLimiter` on `MemoryStorage`), matching the documented single-worker deployment (`uvicorn --workers 1`).

### Key Guarantees & Concurrency Model
- **Two-Stage Pre-Body Auth Gating & Concurrency Safety:** `RateLimitHeaderMiddleware` runs rate limiting in pure ASGI before FastAPI parses JSON bodies on `POST /api/v1/auth/{login,register,refresh}`. For `POST /api/v1/auth/login`, **Stage A** atomically enforces `auth_login_ip` before awaiting any request body bytes (preventing slowloris/stalled uploads from occupying resources past IP quota); `_read_bounded_request_body` then enforces `MAX_LOGIN_BODY_BYTES = 65536` and a total wall-clock `LOGIN_BODY_READ_TIMEOUT_SECONDS` (`10.0` s default, returning `HTTP 408` `request_timeout` with zero leaked child tasks) while stopping immediately on `http.disconnect` without entering FastAPI; **Stage B** evaluates only `auth_login_account` or `auth_login_malformed_ip` (never double-consuming `auth_login_ip`). All rate checks and increments execute atomically under per-loop `asyncio.Lock` (`_get_rate_limit_lock()`), testing every bucket prior to incrementing any bucket.
- **No Signature Disruption:** Protected endpoints keep endpoint signatures untouched via `dependencies=[Depends(...)]` (`_guard_stream_handoff` / `_guard_comparison_stream_handoff` stay outermost on SSE routes).
- **SSE & Standard Response Headers:** Allowed JSON, `204`, `408`, `413`, `422`, `401`, and unbuffered `text/event-stream` `StreamingResponse` routes receive `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` via `RateLimitHeaderMiddleware` (merging tightest remaining across Stage A/B). Rejected requests return `HTTP 429` with `Retry-After` and `X-RateLimit-*` headers.
- **Non-Enumerating Brute-Force & Fallback Guard:** `POST /api/v1/auth/login` enforces `auth_login_ip` at Stage A and either a SHA-256 normalized-email digest window (`auth_login_account`) for valid extractable emails (`<= 64 KiB`) or an IP-scoped stricter bucket (`auth_login_malformed_ip`, `5/minute` default — never a shared global bucket) at Stage B; oversized (`> 64 KiB`) login bodies under the rate limit fail fast with `HTTP 413` before password verification.

### Trusted Proxy & Client IP Policy (`get_client_ip`)
- `RATE_LIMIT_TRUST_PROXY_HEADERS` defaults to **`false`**. When `false`, `X-Forwarded-For` and `X-Real-IP` headers are completely ignored and only the canonicalized socket peer IP (`request.client.host`) is keyed.
- When `RATE_LIMIT_TRUST_PROXY_HEADERS=true`, forwarded headers are honored **only** if `request.client.host` falls within a CIDR/IP in `RATE_LIMIT_TRUSTED_PROXIES` (default `127.0.0.1,::1`). `X-Forwarded-For` is parsed right-to-left, stripping trusted proxy hops until reaching the rightmost untrusted client IP and halting immediately on unparseable/corrupt hops.

### Configurable Default Policies

| Env Setting | Default | Scope / Identity Key | Endpoints |
|---|---|---|---|
| `RATE_LIMIT_ENABLED` | `true` | Global toggle | All rate-limited routes |
| `RATE_LIMIT_AUTH_REGISTER` | `10/minute` | Client IP | `POST /api/v1/auth/register` |
| `RATE_LIMIT_AUTH_LOGIN` | `10/minute` | Client IP | `POST /api/v1/auth/login` |
| `RATE_LIMIT_AUTH_LOGIN_ACCOUNT` | `20/5 minutes` | SHA-256(lowercase email) | `POST /api/v1/auth/login` (valid email, `<= 64 KiB`) |
| `RATE_LIMIT_AUTH_MALFORMED_LOGIN` | `5/minute` | Client IP | `POST /api/v1/auth/login` (malformed/oversized fallback) |
| `LOGIN_BODY_READ_TIMEOUT_SECONDS` | `10.0` | Total login body deadline | `POST /api/v1/auth/login` (slowloris `HTTP 408` guard) |
| `RATE_LIMIT_AUTH_REFRESH` | `30/minute` | Client IP | `POST /api/v1/auth/refresh` |
| `RATE_LIMIT_PUBLIC_HEALTH` | `60/minute` | Client IP | `GET /api/v1/health` |
| `RATE_LIMIT_PREAUTH_IP` | `240/minute` | Client IP (pre-JWT flood ceiling) | All `Depends(get_current_user)` routes |
| `RATE_LIMIT_AUTHENTICATED_WRITE` | `30/minute` | Verified `user.id` | Repository/Embedding/Chat/Agent/Comparison writes & AI runs |
| `RATE_LIMIT_AUTHENTICATED_READ` | `120/minute` | Verified `user.id` | `/auth/me`, `/health/details`, list/detail/tree/files/graph reads |

### Known Deployment Limitation
Because counters reside in in-process memory (`limits.storage.MemoryStorage`), limits assume **`--workers 1`**, reset on worker restart, and do not share state across multiple backend replicas. Multi-worker or horizontal scaling requires replacing `MemoryStorage` with shared Redis storage.

---

## 2. Error Response & Secret-Scrubbing Contract (`app/schemas/error.py`, `app/main.py`)

All HTTP error responses preserve `detail` compatibility with the Phase 10 React frontend while returning uniform `error_code` metadata:

```json
{
  "detail": "Authentication required.",
  "error_code": "unauthorized"
}
```

- **HTTP `422` (`validation_error`):** `RequestValidationError` handlers strip submitted `"input"` values and non-serializable `"ctx"` objects (`clean_validation_errors`), ensuring rejected `password`, `refresh_token`, or GitHub PAT `token` values are never echoed back in error payloads.
- **HTTP `429` (`rate_limit_exceeded`):** Returns safe generic `detail` + `Retry-After` and `X-RateLimit-*` headers.
- **HTTP `500` (`internal_server_error`):** Unhandled exceptions return sanitized JSON (`{"detail": "Internal server error.", "error_code": "internal_server_error"}`) rather than raw Starlette tracebacks, while preserving exception propagation when `ASGITransport(..., raise_app_exceptions=True)` is used in tests.
- **Credential Redaction:** Error helpers (`sanitize_public_error` across Chat/Agents/Comparisons and `_sanitize_error_message` in `RepositoryService`) strip embedded credentials (`https://user:pass@`), `Bearer` tokens, and `ghp_`/`github_pat_` strings before persistence or client delivery.

---

## 3. Health & OpenAPI Exposure Controls

| Resource | Default in Dev / Test | Default in Production (`ENVIRONMENT=production`) | Override Env Var |
|---|---|---|---|
| `GET /api/v1/health/ping` | Public minimal liveness (`{"ping": "pong", "version"}`) | Same | Always public (zero I/O) |
| `GET /api/v1/health` | Public readiness (`status`, `version`, `database.status`, `ollama.status`); `environment="restricted"`, `detail=null`, `configuration={}` | Same (never exposes PG banners, raw exceptions, CLI hints, or config) | `EXPOSE_DETAILED_HEALTH=true` |
| `GET /api/v1/health/details` | `Depends(get_current_user)` – sanitized PG version/reachability, Ollama summary, configuration | Same | Always JWT-protected (`401`/`403`) |
| `/api/docs`, `/api/redoc`, `/api/openapi.json` | Enabled (`200`) | **Disabled (`404`)** | `EXPOSE_API_DOCS=true\|false` |

---

## 4. Complete `/api/v1` Endpoint Surface

### Public & Operational
- `GET /` — API root metadata (omits `"docs"` when `should_expose_api_docs=false`)
- `GET /api/v1/health/ping` — Liveness probe (`200`)
- `GET /api/v1/health` — Public dependency readiness summary (`200`, `429`)
- `GET /api/v1/health/details` — Authenticated diagnostics (`200`, `401`, `403`, `429`)

### Authentication (`/api/v1/auth`)
- `POST /api/v1/auth/register` — Account registration (`201`, `409`, `422`, `429`)
- `POST /api/v1/auth/login` — Email/password login (`200`, `401`, `403`, `408`, `413`, `422`, `429`)
- `POST /api/v1/auth/refresh` — Refresh JWT exchange (`200`, `401`, `403`, `422`, `429`)
- `GET /api/v1/auth/me` — Active authenticated profile (`200`, `401`, `403`, `429`)

### Repositories, Code Intelligence & Architecture (`/api/v1/repositories` — `Depends(get_current_user)`)
- `POST /api/v1/repositories/connect` (`201`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `502`)
- `GET /api/v1/repositories` (`200`, `401`, `403`, `429`)
- `GET /api/v1/repositories/{repo_id}` (`200`, `401`, `403`, `404`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/status` (`200`, `401`, `403`, `404`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/tree` (`200`, `401`, `403`, `404`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/files/{file_path:path}` (`200`, `400` traversal/invalid path after ownership `404`, `401`, `403`, `404`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/analysis` (`200`, `401`, `403`, `404`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/code-units` (`200`, `401`, `403`, `404`, `422`, `429`; bounded `offset <= 100000`, `limit <= 1000`)
- `POST /api/v1/repositories/{repo_id}/analyze` (`200`, `401`, `403`, `404`, `409`, `422`, `429`)
- `GET /api/v1/repositories/{repo_id}/embeddings` (`200`, `401`, `403`, `404`, `422`, `429`, `503`)
- `POST /api/v1/repositories/{repo_id}/embeddings` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `503`)
- `DELETE /api/v1/repositories/{repo_id}/embeddings` (`200`, `401`, `403`, `404`, `409`, `422`, `429`, `503`)
- `GET /api/v1/repositories/{repo_id}/dependency-graph` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`)
- `DELETE /api/v1/repositories/{repo_id}` (`204`, `401`, `403`, `404`, `409`, `422`, `429`, `503`)

### Chat & RAG (`/api/v1/chat` — `Depends(get_current_user)`)
- `POST /api/v1/chat/retrieve` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `503`)
- `POST /api/v1/chat/ask` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `503`, `504`)
- `POST /api/v1/chat/stream` — `text/event-stream` SSE (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `503`, `504`)
- `GET /api/v1/chat/conversations` (`200`, `401`, `403`, `422`, `429`)
- `GET /api/v1/chat/conversations/{conversation_id}` (`200`, `401`, `403`, `404`, `422`, `429`)
- `DELETE /api/v1/chat/conversations/{conversation_id}` (`204`, `401`, `403`, `404`, `422`, `429`)

### AI Agents (`/api/v1/agents` — `Depends(get_current_user)`)
- `POST /api/v1/agents/run` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `500`, `503`, `504`)
- `POST /api/v1/agents/stream` — `text/event-stream` SSE (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `500`, `503`, `504`)
- `GET /api/v1/agents/runs` (`200`, `401`, `403`, `422`, `429`)
- `GET /api/v1/agents/runs/{run_id}` (`200`, `401`, `403`, `404`, `422`, `429`)
- `DELETE /api/v1/agents/runs/{run_id}` (`204`, `401`, `403`, `404`, `409`, `422`, `429`)

### Comparisons (`/api/v1/comparisons` — `Depends(get_current_user)`)
- `POST /api/v1/comparisons/run` (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `500`, `503`, `504`)
- `POST /api/v1/comparisons/stream` — `text/event-stream` SSE (`200`, `400`, `401`, `403`, `404`, `409`, `422`, `429`, `500`, `503`, `504`)
- `GET /api/v1/comparisons` (`200`, `401`, `403`, `422`, `429`)
- `GET /api/v1/comparisons/{comparison_id}` (`200`, `401`, `403`, `404`, `422`, `429`)
- `DELETE /api/v1/comparisons/{comparison_id}` (`204`, `401`, `403`, `404`, `409`, `422`, `429`)
