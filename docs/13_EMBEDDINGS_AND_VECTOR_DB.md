# RepoMind Technical Documentation – Module 13: Embeddings & Vector Database (Phase 4)

> Document: `docs/13_EMBEDDINGS_AND_VECTOR_DB.md`  
> Phase: 4 – Embeddings & Vector Database  
> Date: 2026-11-26  
> Scope Note: Phase 4 prepares semantic vectors for Phase 3 AST `CodeUnit` records and stores them persistently in ChromaDB. Natural-language RAG query answering (Ollama/LangChain) belongs to Phase 5.

---

## 1. Architecture & Data Flow

```
PostgreSQL (`code_units` + `repository_files`) [Phase 3]
  │
  ▼
Unit Eligibility & Bounded Text Formatter (`app/embeddings/code_unit_formatter.py`)
  ├─ Filters ignored/binary files, unsupported unit types, and whitespace-only text
  ├─ Builds structured plain-text representation (file path, lines, language, symbol, docstring, bounded source)
  └─ Builds sanitized scalar metadata (never stores tokens/secrets)
  │
  ▼
Local CPU Embedding Service (`app/embeddings/embedding_service.py`)
  ├─ Lazy thread-safe singleton (`SentenceTransformer`, baseline `BAAI/bge-small-en-v1.5`, 384-d)
  ├─ CPU execution (`EMBEDDING_DEVICE=cpu`), L2 normalization (`EMBEDDING_NORMALIZE=true`)
  ├─ Bounded batches (`EMBEDDING_BATCH_SIZE=32`) + `gc.collect()` between batches
  └─ Offloaded off FastAPI event loop via `asyncio.to_thread`
  │
  ▼
Persistent Vector Store (`app/vector_store/chroma_store.py`)
  ├─ ChromaDB `PersistentClient` (`CHROMA_PERSIST_DIR=./chroma_db`, telemetry disabled)
  ├─ Deterministic safe collection name: `<CHROMA_COLLECTION_PREFIX><repo_uuid_hex>`
  └─ Idempotent upsert keyed by stable `CodeUnit.id` UUID (prevents duplicates)
  │
  ▼
Incremental Hash & Partial-Failure Orchestrator (`app/services/embedding_pipeline_service.py`)
  ├─ Coordinates under per-repo `asyncio.Lock` (HTTP 409 on conflict)
  ├─ Compares `CodeUnit.file_hash` (SHA-256) + `embedding_model` in both PG and ChromaDB
  └─ Commits batches atomically and prunes stale/deleted/ineligible vectors
```

---

## 2. Database Schema & Migrations (`0003_phase4_embeddings`, `0004_phase4_deletion_recovery`)

Instead of introducing a parallel vector-metadata table, Phase 4 extends existing PostgreSQL models cleanly via reversible Alembic migrations [`0003_phase4_embeddings`](../backend/alembic/versions/0003_phase4_embeddings.py) and [`0004_phase4_deletion_recovery`](../backend/alembic/versions/0004_phase4_deletion_recovery.py):

- **`repositories`**:
  - `embedding_status` (`VARCHAR(50)`, default `'pending'`: `'pending' | 'embedding' | 'ready' | 'deleting' | 'delete_failed' | 'error'`) — tracks vector indexing and deletion cleanup states without colliding with Phase 2/3 ingestion/parsing states.
  - `embedding_status_message` (`TEXT`)
  - `embedded_units_count` (`INTEGER`, default `0`)
  - `last_embedded_at` (`TIMESTAMPTZ`)
  - `deletion_requested_at` (`TIMESTAMPTZ`, nullable, indexed in `0004`) — durable timestamp recorded when repository deletion intent is committed before ChromaDB cleanup.
- **`code_units`**:
  - `embedding_status` (`VARCHAR(30)`, default `'pending'`: `'pending' | 'embedded' | 'skipped' | 'error'`)
  - `embedded_hash` (`VARCHAR(64)`, indexed) — SHA-256 `file_hash` matching the persisted ChromaDB vector
  - `embedded_model` (`VARCHAR(150)`) — model identifier used for the stored vector
  - `embedded_at` (`TIMESTAMPTZ`)
  - `embedding_error` (`TEXT`)
  - Composite index `ix_code_units_repo_embed_status` on `(repository_id, embedding_status)`

---

## 3. Consistency, Incremental Sync & Partial-Failure Recovery

`VectorIndexingService.sync_repository_embeddings` maintains PostgreSQL ↔ ChromaDB consistency across crashes and incremental repository updates:

1. **Unchanged Files & Known File-Level Hash Scope**: Uses Phase 3's existing file-level SHA-256 `file_hash`. When a source file is unchanged (`CodeUnit.embedding_status == 'embedded'`, `embedded_hash == file_hash`, `embedded_model == active_model`, and ChromaDB metadata matches), `SentenceTransformer.encode()` and ChromaDB writes are skipped completely. *Known performance trade-off:* when any line inside a file changes, Phase 3 replaces all `CodeUnit` rows for that file with new UUIDs (`CodeUnit.id`) and a new `file_hash`, so unchanged sibling functions within the same modified file get re-embedded cleanly and their old vectors are pruned.
2. **Partial Failure (ChromaDB succeeded, PostgreSQL crashed before commit)**: Before invoking CPU inference, sync inspects persisted ChromaDB vector IDs + scalar metadata. Matching `(code_unit_id, content_hash, embedding_model)` entries reconcile PostgreSQL state directly without re-running model inference.
3. **Partial Failure (Batch N committed, Batch N+1 failed)**: Each batch commits to ChromaDB and PostgreSQL independently (`db.commit()`), preserving completed batches and marking failed batch units/repo cleanly as `'error'`. Re-running sync resumes cleanly at remaining `'pending'` / `'error'` units.
4. **Deleted or Modified Code Units**: Phase 3 `CodeIntelligenceService` deletes stale `CodeUnit` rows when source files change or disappear. Phase 4 reconciles ChromaDB IDs against the active eligible `CodeUnit.id` set and deletes orphaned/ineligible vector IDs in batches.
5. **Model Switching (`EMBEDDING_MODEL` changed)**: Collection metadata records `embedding_model`; switching to a model with different output dimensions safely recreates the repository collection and clears `embedded_hash` before re-indexing cleanly.
6. **Atomic Lock Coordination & Two-Phase Durable Repository Deletion**:
   - Every repository mutation (`ingest_repository_task`, `connect_repository`, `analyze_repository_locked`, `sync_repository_embeddings`, `clear_repository_embeddings`, `disconnect_repository`, and `recover_pending_deletions`) acquires `acquire_repository_lock(repo_id)` atomically (process-local `asyncio.Lock` suitable for `--workers 1`; HTTP `409 Conflict` if held).
   - `RepositoryService.disconnect_repository()` does **not** claim cross-database atomicity between PostgreSQL and ChromaDB; instead it uses durable two-phase state recovery:
     1. Atomically acquire the repository lock, verify no active ingestion/analysis/embedding is running, scrub `encrypted_token`, commit `status = 'deleting'`, `embedding_status = 'deleting'`, and `deletion_requested_at` to PostgreSQL **before** touching ChromaDB.
     2. Delete the ChromaDB collection idempotently. If ChromaDB cleanup raises an error, PostgreSQL preserves `status = 'delete_failed'` and `embedding_status = 'delete_failed'` (visible via `GET /repositories/{id}` and `/embeddings`), returns `HTTP 503`, and blocks concurrent `/connect`, `/analyze`, or `/embeddings` calls (`HTTP 409`).
     3. Delete the PostgreSQL `Repository` row **only** after ChromaDB cleanup succeeds (`HTTP 204`).
   - Startup lifespan executes both `recover_interrupted_ingestions()` (never overwriting `'deleting'`/`'delete_failed'` states) and `recover_pending_deletions()` to retry unresolved `'deleting'` / `'delete_failed'` cleanups safely across crashes and restarts.

---

## 4. API Endpoints (Phase 4 Additions)

All routes follow Phase 2/3 repository conventions and respect per-repository concurrency locks (`HTTP 409`):

- `GET /api/v1/repositories/{repo_id}/embeddings` — Returns PostgreSQL code-unit embedding counts and persisted ChromaDB vector count without loading ML models.
- `POST /api/v1/repositories/{repo_id}/embeddings?force=false` — Explicitly triggers incremental embedding synchronization (`HTTP 400` if repository status is not `'ready'`; `HTTP 409` if busy).
- `DELETE /api/v1/repositories/{repo_id}/embeddings` — Deletes the ChromaDB collection for the repository and resets PostgreSQL `code_units` embedding tracking without removing Phase 3 parsed code units.

---

## 5. Hardware, Security & Phase Boundaries

- **16 GB RAM / CPU-Only Tuning**: Uses CPU PyTorch (`torch+cpu`), local `BAAI/bge-small-en-v1.5` (~120 MB), `EMBEDDING_BATCH_SIZE=32`, bounded formatted text (`EMBEDDING_MAX_TEXT_CHARS=4000`), keyset/paginated DB reads, and explicit `gc.collect()` between batches.
- **Security**:
  - Collection names derive strictly from validated `UUID` values + regex-validated `CHROMA_COLLECTION_PREFIX` (`^[a-zA-Z0-9][a-zA-Z0-9_-]{1,39}$`).
  - ChromaDB stores only sanitized scalar metadata (`repository_id`, `code_unit_id`, `file_id`, `file_path`, `language`, `unit_type`, line numbers, `content_hash`, `embedding_model`) — never PAT tokens, credentials, or secrets.
  - Repository source code continues to be treated strictly as plain text and is never executed.
  - Backend remains bound to `127.0.0.1`.
- **Phase 5 Handoff**: See [`docs/14_RAG_ENGINE.md`](14_RAG_ENGINE.md) and [`docs/benchmarks/PHASE5_BENCHMARK_REPORT.md`](benchmarks/PHASE5_BENCHMARK_REPORT.md) for the downstream Phase 5 RAG Engine architecture and empirical retrieval benchmark (`Hit@1 = 1.00`, `59.5 ms` avg). LangGraph agents (Phase 6) and auth (Phase 9) remain deferred.
