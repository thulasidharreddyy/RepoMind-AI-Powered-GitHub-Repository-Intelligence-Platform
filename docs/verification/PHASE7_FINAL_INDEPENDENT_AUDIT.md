# RepoMind Phase 7 — Final Independent Technical Audit

**Audit date:** 15 December 2026  
**Verdict: NOT READY**

Phase 7 implementation is present and the source reviewed here shows sound separation of repository evidence, side-scoped citation checks, and lifecycle protections. Independent offline regression checks passed. I could not independently verify migration behavior, persistence, deletion retention, or database-backed API workflows because this workspace has no configured `TEST_DATABASE_URL`. The project instructions prohibit substituting the development database. The PostgreSQL results described in project records remain historical and unverified in this audit. Phase 7 should remain open until those checks are rerun against the isolated test database.

This verdict reflects an important verification gap, not a reproduced implementation defect. No critical blocker or genuine functional defect was established by the source review or executed offline checks. The live Ollama gate was not run; it is optional under the audit request.

## Scope and files inspected

Read project context, status, development plan, architecture, development log, and the latest Phase 6 independent audit (`PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_7.md`). Phase 6 remains open with its documented `named_expression` / `for_statement` limitation and deferred PostgreSQL verification; this audit does not reopen or resolve those items.

Inspected Phase 7 implementation and verification files:

- `backend/app/models/comparison.py`, `backend/app/models/__init__.py`, `backend/alembic/env.py`, and `backend/alembic/versions/0010_phase7_multi_repo_comparison.py`
- `backend/app/comparison/metrics.py`, `citations.py`, and `prompts.py`
- `backend/app/services/comparison_service.py`, `backend/app/services/concurrency.py`, `backend/app/services/repository_service.py`, and `backend/app/main.py`
- `backend/app/schemas/comparison.py`, `backend/app/api/v1/endpoints/comparisons.py`, and `backend/app/api/v1/router.py`
- `frontend/src/components/ComparisonPanel.tsx`, `frontend/src/components/ComparisonPanel.test.tsx`, and `frontend/src/App.tsx`
- `backend/tests/unit/test_phase7_comparison_unit.py`, `backend/tests/integration/test_phase7_comparison_integration.py`, and `backend/tests/integration/conftest.py`
- `docs/development/DEVELOPMENT_LOG.md` and Phase 7 status/verification statements in the project documents above

## Findings

### Critical blockers

**No implementation blocker reproduced.** Database-backed behavior remains unverified in this audit; see the readiness gap below.

### Genuine functional defects

**None established by this audit.** The following observations are source-review findings, not runtime proof:

- Each repository is validated and retrieved through a separate PostgreSQL session in `_gather_side_evidence`; dual retrieval labels results A and B independently. Prompt assembly keeps separate context blocks and divides code-context budget between the two sides.
- Citation parsing requires an A/B namespace and validates exact normalized path and line-span keys only against the corresponding prompt-included side. A fabricated or cross-side citation is rejected. Full grounding requires at least one valid citation on each side and no rejected citations; one-sided evidence is partial.
- Comparison rows preserve repository full-name snapshots. The migration and ORM specify nullable repository foreign keys with `ON DELETE SET NULL`, comparison-source repository/code-unit links with `SET NULL`, source-reference cascade on comparison deletion, distinct repository and grounding constraints, and reverse-order downgrade operations.
- Dual read leases are acquired in sorted UUID order and returned in request order. Comparison tasks participate in the shared admission and task registries. Repository deletion checks active comparisons; both comparisons and agents use the shared Ollama inference semaphore. SSE cleanup tracks the worker task and retains leases while it is still running. Startup recovery handles interrupted comparison rows.
- Comparison routes expose run, stream, list, detail, and delete workflows. The frontend contract includes A/B source attribution, grounding state, history, errors, and cancellation handling. TypeScript and the frontend tests passed (see execution record).

### Readiness gap — isolated PostgreSQL verification unavailable

The integration fixture refuses to run migrations unless `TEST_DATABASE_URL` is explicitly set to a dedicated database whose name ends in `_test`; its safety guard prevents matching the configured development database. The current backend configuration reports `TEST_DATABASE_URL` unset, while the development database name is `repomind`. I therefore did not run integration tests or Alembic against any database.

This means migration upgrade/downgrade/upgrade, PostgreSQL constraint behavior, `ON DELETE SET NULL` retention, persisted grounding classifications, active-comparison deletion conflicts, startup recovery, and database-backed REST/SSE workflows were not independently observed. Source inspection cannot substitute for these checks. Re-run the Phase 7 integration suite against an explicitly isolated PostgreSQL 16 test database, confirm the target before execution, and record its migration roundtrip and workflow results before closing Phase 7.

### Acceptable documented limitations / optional checks

- Live Ollama comparison benchmarking was not executed. The request marks it optional; no quality or latency result is asserted here.
- Process-local concurrency remains scoped to the project's single-worker deployment model, as already documented.
- Phase 6's accepted/deferred limitation remains unchanged and out of this audit's scope.

## Independent execution record

Executed on 15 December 2026 from the repository workspace:

| Check | Command | Result |
|---|---|---|
| Backend unit suite | From `backend/`: `venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/unit` | **201 passed** in 19.67s; exit 0 |
| Frontend tests | From `frontend/`: `npm test -- --run` | **17 passed** across 3 files; exit 0 |
| Frontend lint | `npm run lint` | Exit 0 |
| Production frontend build | `npm run build` | TypeScript and Vite build succeeded; 3.55s; exit 0 |
| Isolated PostgreSQL integration | Not run | Blocked safely: `TEST_DATABASE_URL` unset |
| Live Ollama benchmark | Not run | Optional; not needed to resolve the database verification gap |

The command text in the backend row is PowerShell syntax; its executable and arguments were `venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/unit` with `backend/` as the working directory.

## Previously reported results not independently verified here

The 15 December project status and development log report **11 PostgreSQL integration tests passed** on an ephemeral PostgreSQL 16 `repomind_test` database, including migration roundtrip and lifecycle cases. They also report the same 201 backend unit tests and 17 frontend tests, lint, and build. This audit independently reproduced the offline unit and frontend results, but did not reproduce the integration results. Earlier reports are historical evidence only and are not counted as this audit's database verification.

## Database and Phase 6 regression notes

Migration `0010_phase7_comparison` declares `0009_phase6_final_remediation` as its parent. Its downgrade drops comparison-source indexes and table before comparison indexes and table; no Phase 6 table or migration is edited by `0010`. Model registration includes both new ORM classes. These are source-level observations only; the migration chain was not applied in this audit.

Phase 6 remains as documented: open, with the latest independent Phase 6 audit verdict **NOT READY**, the AST redirect-provenance limitation temporarily accepted, and full Phase 6 PostgreSQL verification deferred. The Phase 7-only unit selection passed within the full 201-test unit suite; the complete Phase 6 PostgreSQL suite was not run.

## Recommendation

Keep Phase 7 open. Independently rerun `backend/tests/integration/test_phase7_comparison_integration.py` against a verified isolated PostgreSQL 16 `_test` database, including its migration roundtrip and deletion/recovery cases. If that suite passes without changing development data, update this report with the exact command and observed result, then review the audit before approving Phase 7 closure.

---

## PostgreSQL Verification Addendum (15 December 2026)

> **Addendum Scope Notice:** The original audit header verdict (**NOT READY**) above is intentionally preserved unchanged pending final reviewer assessment. This addendum records the isolated PostgreSQL 16 verification subsequently executed on 15 December 2026 without modifying application source code, existing tests, `.env`, or the `repomind` development database. **Phase 7 remains open pending review.**

### 1. Database Isolation & Target Verification Evidence

- **Temporary container:** Started ephemeral container `repomind-pg16-audit` (`postgres:16-alpine`, reported version `PostgreSQL 16.16 on x86_64-pc-linux-musl`) with `--tmpfs /var/lib/postgresql/data:rw` (no Docker named volume created), loopback-only binding `-p 127.0.0.1:55432:5432`, dedicated role `repomind_test_role`, dedicated database `repomind_test`, and read-only initialization script `database/init.sql`.
- **PostgreSQL extensions verified (`psql`):** `pg_trgm` (`1.6`), `plpgsql` (`1.0`), `uuid-ossp` (`1.1`).
- **Session-only environment configuration:** `TEST_DATABASE_URL=postgresql+asyncpg://repomind_test_role:<ephemeral-password>@127.0.0.1:55432/repomind_test` and `ALEMBIC_DATABASE_URL=postgresql+psycopg2://repomind_test_role:<ephemeral-password>@127.0.0.1:55432/repomind_test` were set solely in the temporary execution shell session (`.env` remained unmodified).
- **Pre-migration target verification output:** Validated `TEST_DATABASE_URL` against `.env` application URLs with `app.core.config.require_test_database_url(...)` and queried the live `asyncpg` TCP target (`127.0.0.1:55432`):
  - `TARGET_VERIFIED db=repomind_test user=repomind_test_role port=5432 dev_target=localhost:5432/repomind` *(container-internal port `5432` exposed strictly via host loopback `127.0.0.1:55432`, distinct from development `localhost:5432/repomind`)*.
- **Development database & existing container preservation:** Existing `repomind-postgres-1` (`StartedAt=2026-12-14T13:09:21.4718967Z`, `Up 8 hours (healthy)`, `127.0.0.1:5432->5432/tcp`) and exited container `wonderful_hamilton` were left completely untouched.

### 2. Executed Commands & Observed Results

From `backend/` (with session `TEST_DATABASE_URL` and `ALEMBIC_DATABASE_URL` targeting `127.0.0.1:55432/repomind_test`):

1. **Isolated PostgreSQL 16 integration suites (sequential execution):**
   ```powershell
   .\venv\Scripts\python.exe -B -m pytest -v -p no:cacheprovider tests/integration/test_phase7_comparison_integration.py tests/integration/test_phase6_shutdown.py tests/integration/test_deletion_and_concurrency_integration.py
   ```
   - **Result:** **`11 passed in 27.68s`** (`PYTEST_EXIT=0`, `0` failed, `0` skipped):
     - `tests/integration/test_phase7_comparison_integration.py` (**3/3 passed**):
       - `test_migration_0010_upgrade_downgrade_roundtrip_and_constraints` — **PASSED** *(verified `alembic downgrade 0009_phase6_final_remediation` -> `alembic upgrade head` -> `alembic_version = 0010_phase7_comparison`, plus DB-level `IntegrityError` on `ck_comparisons_distinct_repos` and `ck_comparisons_grounding_invariant`)*
       - `test_phase7_e2e_comparison_citations_and_on_delete_set_null` — **PASSED** *(verified real PostgreSQL 16 + Tree-sitter + `BAAI/bge-small-en-v1.5` embeddings with deterministic `_FakeComparisonChatModel`; same-repo HTTP `400`; `POST /api/v1/comparisons/run` two-sided `[A:...]`/`[B:...]` -> `grounded=True`, `grounding_status="grounded"`; single-sided -> `grounded=False`, `grounding_status="partially_grounded"`; SSE `/stream` events `metadata`/`metrics`/`token`/`done`; `GET /api/v1/comparisons`; `RepositoryService.disconnect_repository` retaining historical `Comparison` with `repository_a_id=None`, `repository_a_full_name` preserved, `grounded=True`, and `len(sources) >= 2` via `ON DELETE SET NULL`; `DELETE /api/v1/comparisons/{id}` returning `204`)*
       - `test_phase7_running_comparison_blocks_repo_delete_409_and_startup_recovers` — **PASSED** *(verified `DELETE /api/v1/repositories/{id}` for both Repo A and Repo B and `DELETE /api/v1/comparisons/{id}` return `HTTP 409` while a `status="running"` comparison exists; `ComparisonService.recover_interrupted_comparisons(db_session)` transitions the interrupted row to `failed`, `grounded=False` with restart message, unblocking `204` comparison deletion)*
     - `tests/integration/test_phase6_shutdown.py` (**1/1 passed**):
       - `test_startup_recovers_only_running_markers_after_concurrent_completion` — **PASSED**
     - `tests/integration/test_deletion_and_concurrency_integration.py` (**7/7 passed**):
       - `test_deletion_failure_before_pg_intent_leaves_repo_and_vectors_intact` — **PASSED**
       - `test_chromadb_cleanup_failure_marks_delete_failed_and_allows_idempotent_retry` — **PASSED**
       - `test_disconnect_releases_lock_on_cancellation_and_errors` — **PASSED**
       - `test_startup_recovery_finishes_pending_deletions_across_boundaries` — **PASSED**
       - `test_deletion_blocked_while_embedding_sync_holds_lock` — **PASSED**
       - `test_deletion_blocked_while_ingestion_holds_lock` — **PASSED**
       - `test_sync_analyze_and_competing_deletion_blocked_while_deletion_holds_lock` — **PASSED**

2. **Post-test Alembic consistency checks against `repomind_test`:**
   ```powershell
   .\venv\Scripts\alembic.exe current
   .\venv\Scripts\alembic.exe check
   ```
   - **Observed output:** `0010_phase7_comparison (head)` and `No new upgrade operations detected.` (`ALEMBIC_EXIT=0`).

3. **Post-test cleanup & teardown verification:**
   - Queried `repomind_test` before container teardown: `repositories=0`, `comparisons=0`, `comparison_source_references=0`, `agent_runs=0`, `alembic_head=0010_phase7_comparison`.
   - Stopped and removed only the temporary container (`docker stop repomind-pg16-audit`, `docker rm repomind-pg16-audit`).
   - Verified via `docker ps -a`, `docker inspect`, and `git status -s` that `repomind-postgres-1` (`StartedAt=2026-12-14T13:09:21.4718967Z`, `Up 8 hours (healthy)`) remained untouched, `repomind-pg16-audit` was removed, and no application source code, existing tests, or `.env` files were modified.

### 3. Scope Notes Remaining for Final Review

- **LLM generation in integration tests:** `test_phase7_e2e_comparison_citations_and_on_delete_set_null` exercised real PostgreSQL 16, real Tree-sitter analysis, and real `BAAI/bge-small-en-v1.5` embeddings alongside deterministic `_FakeComparisonChatModel`; live Ollama inference benchmarking remains unexecuted and optional under the Phase 7 verification scope.
- **Pending reviewer decision:** This addendum resolves the missing PostgreSQL execution evidence only; formal audit verdict update and Phase 7 closure remain for independent reviewer sign-off.
