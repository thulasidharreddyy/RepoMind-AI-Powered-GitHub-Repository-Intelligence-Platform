# RepoMind Phase 9 — Database & User Management

> Status: **READY WITH DOCUMENTED NON-BLOCKING LIMITATIONS**. The final independent review relied on historical PostgreSQL results. [Current status](../PROJECT_STATUS.md)
> Date: `2026-12-15`  
> Migration Head: `0011_phase9_users` (reversible to `0010_phase7_comparison`)

---

## 1. Overview

Phase 9 adds user accounts, bcrypt password hashing, JWT access/refresh authentication, and strict user-level ownership isolation across all protected API resources in RepoMind while preserving existing data and completed Phases 1–8 functionality.

Key design guarantees:
- **Zero plaintext credential storage:** Passwords are validated (`8–72` UTF-8 bytes) and hashed via direct `bcrypt` (`bcrypt==5.0.0`, cost factor 12, unique per-user salt).
- **Generic login failure responses & dummy timing defense:** Unknown email and wrong password both execute constant-time dummy bcrypt work when no user matches and return an identical HTTP `401 Unauthorized` response (`"Invalid email or password."`).
- **Signed JWT tokens:** Uses `python-jose` with configured secret (`SECRET_KEY`), `HS256` default (`JWT_ALGORITHM`), issuer `"repomind"`, `sub`, `jti`, `iat`, `exp`, and explicit `token_type` (`"access"` for 30 minutes; `"refresh"` for 7 days). Cross-type token misuse (e.g., sending a refresh token as a Bearer access token) is rejected with `401`.
- **Legacy data preservation:** Nullable `user_id` foreign keys (`ON DELETE CASCADE`) were added across `repositories`, `conversations`, `agent_runs`, and `comparisons` so pre-Phase-9 database rows survive upgrade intact with `user_id IS NULL`.
- **User-scoped duplicate repositories:** Drops the global unique index on `repositories.full_name` (`ix_repositories_full_name`, kept non-unique for lookup performance) and introduces `uq_repositories_user_full_name` over `(user_id, full_name)` so User A and User B can independently connect, analyze, embed, and disconnect the same upstream GitHub repository URL with isolated PATs and ChromaDB collections (`repomind_repo_<repo_id>`).

---

## 2. Database Schema & Migration (`0011_phase9_users`)

- **Model:** [`backend/app/models/user.py`](../backend/app/models/user.py)
  - `users`: `id` (UUID PK), `email` (String 320, NOT NULL, unique index `ix_users_email`), `full_name` (nullable String 200), `password_hash` (String 255, NOT NULL), `is_active` (Boolean, default `true`), `created_at`, `updated_at`.
- **Ownership Foreign Keys (Nullable, Indexed, `ON DELETE CASCADE`):**
  - `repositories.user_id` → `users.id` + `uq_repositories_user_full_name(user_id, full_name)` (`backend/app/models/repository.py`)
  - `conversations.user_id` → `users.id` (`backend/app/models/conversation.py`)
  - `agent_runs.user_id` → `users.id` (`backend/app/models/agent_run.py`)
  - `comparisons.user_id` → `users.id` (`backend/app/models/comparison.py`)
- **Migration:** [`backend/alembic/versions/0011_phase9_users_and_ownership.py`](../backend/alembic/versions/0011_phase9_users_and_ownership.py)
  - Reversible downgrade drops the `users` table, `user_id` ownership columns/indexes/foreign keys, and `uq_repositories_user_full_name`, then restores the global unique index `ix_repositories_full_name` on `repositories(full_name)` directly without running a pre-check or deleting user data. If multiple users have connected the same `full_name`, rolling back `0011 -> 0010` will fail transactionally with a PostgreSQL unique-index violation until duplicate `full_name` rows are reconciled beforehand.

---

## 3. Authentication & Security Flow

- **Public endpoints:**
  - `GET /api/v1/health`
  - `POST /api/v1/auth/register` (`201 Created`, `409` duplicate email, `422` validation)
  - `POST /api/v1/auth/login` (`200 OK`, `401` invalid credentials, `403` inactive user)
  - `POST /api/v1/auth/refresh` (`200 OK`, `401` invalid/expired/wrong-type refresh token, `403` inactive user)
- **Protected endpoints (`Depends(get_current_user)`):**
  - `GET /api/v1/auth/me`
  - All `/api/v1/repositories/*` endpoints (connect, list, detail, status, tree, file content, analysis, code units, analyze, embeddings status/sync/delete, dependency-graph, disconnect)
  - All `/api/v1/chat/*` endpoints (retrieve, ask, stream, conversations list/detail/delete)
  - All `/api/v1/agents/*` endpoints (run, stream, runs list/detail/delete)
  - All `/api/v1/comparisons/*` endpoints (run, stream, list, detail, delete)
- **Dependency Guard ([`backend/app/api/deps.py`](../backend/app/api/deps.py)):**
  - Enforces Bearer JWT (`HTTP 401` + `WWW-Authenticate: Bearer`) and `is_active` check (`HTTP 403`).

---

## 4. Ownership & Anti-Enumeration Enforcement

Backend services enforce ownership at the data boundary:
- [`RepositoryService`](../backend/app/services/repository_service.py), [`CodeIntelligenceService`](../backend/app/services/code_intelligence_service.py), [`VectorIndexingService`](../backend/app/services/embedding_pipeline_service.py), [`DependencyGraphService`](../backend/app/services/dependency_graph_service.py), [`CodeRetriever`](../backend/app/rag/retriever.py), [`RagService`](../backend/app/services/rag_service.py), [`AgentService`](../backend/app/services/agent_service.py), and [`ComparisonService`](../backend/app/services/comparison_service.py).
- **Anti-enumeration invariant:** Cross-user access by UUID verifies `user_id` ownership **before** busy/deleting/running conflict (`HTTP 409`) checks so unauthorized callers receive `HTTP 404 Not Found` and cannot probe lock or status transitions of another user's resources.
- **Conversation & Comparison isolation:** `AgentService` verifies optional `conversation_id` belongs to both the authenticated user and target repository; `ComparisonService` verifies the authenticated user owns both `repository_a_id` and `repository_b_id`.

---

## 5. Frontend Authentication Integration

- [`frontend/src/utils/authStorage.ts`](../frontend/src/utils/authStorage.ts): Session storage utilities and expiration event bus.
- [`frontend/src/utils/authFetch.ts`](../frontend/src/utils/authFetch.ts): Bearer header injection with single-flight `POST /api/v1/auth/refresh` retry on `401` and transparent pass-through when unauthenticated.
- [AuthPanel](../frontend/src/components/AuthPanel.tsx) handles login/registration. [App](../frontend/src/App.tsx) validates restored or externally changed sessions with `GET /api/v1/auth/me`, protects workspace routes and scopes the workspace and Query client by user ID, session ID and generation. [useSession](../frontend/src/utils/useSession.ts) reconciles same-tab and cross-tab changes.

---

## 6. Documented Phase 9 Scope & Residual Limitations

- **Access/refresh token revocation list:** Refresh tokens are stateless signed JWTs without a PostgreSQL/Redis token-revocation store (deferrable/explicit Phase 9 baseline without Redis). Sign-out clears client storage immediately; deactivated users (`is_active=false`) are rejected server-side on every request and refresh.
- **Rate limiting (completed in Phase 11):** Concurrency-safe in-memory moving-window rate limiting across `/auth/register`, `/auth/login`, `/auth/refresh`, `/health`, and authenticated endpoints with trusted-proxy controls is now active; see [API reference & security](api/API_REFERENCE_AND_SECURITY.md). Multi-worker/shared-Redis counters remain deferred.
- **Legacy pre-Phase-9 (`user_id IS NULL`) rows:** Preserved intact by migration `0011` and excluded from normal authenticated per-user listings cleanly (`WHERE user_id = current_user.id`).
- **Migration `0011` rollback constraint:** `alembic downgrade 0010_phase7_comparison` restores global uniqueness on `repositories.full_name` directly without pre-checking for duplicates or deleting user records. If multiple users own rows with the same `full_name`, PostgreSQL transactionally rejects the downgrade cleanly (`UniqueViolation` / `IntegrityError`) until duplicate rows are reconciled first.
- **Process-local concurrency controls:** Per-repository locks, read leases, and inference semaphores remain single-worker process-local (`--workers 1`).
