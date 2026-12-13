# RepoMind Technical Documentation – Module 14: RAG Engine (Phase 5 + Phase 5.1 Hardened)

> Document: `docs/14_RAG_ENGINE.md`  
> Phase: 5 / 5.1 – Retrieval-Augmented Generation (**CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS**, Independent Audit Verdict: **READY WITH DOCUMENTED LIMITATIONS**, December 7, 2026)  
> Date: 2026-12-07  
> Scope Note: Phase 5.1 hardens persisted citation provenance (`0006_phase5_1_provenance`), source-header metadata sanitization, frontend repository-switch/sync/delete concurrency, tokenizer-aligned conservative prompt budgeting, `<developer>`/chat-token injection sanitization, code-level benchmark scoring, and no-evidence telemetry alignment. Phase 6 AI Agent System builds upon this foundation and has completed final blocker remediation (`0009_phase6_final_remediation` — `PHASE 6 FINAL BLOCKER REMEDIATION COMPLETE – PENDING INDEPENDENT RE-AUDIT`), while Phase 7+, user auth (Phase 9), and Redis/Celery remain unstarted/deferred.

---

## 1. End-to-End RAG Architecture

```
Developer Question + repository_id (+ optional conversation_id)
  │
  ▼
Query & State Validation (`app/rag/prompts.py`, `app/rag/retriever.py`, `app/services/rag_service.py`)
  ├─ Strip control/bidi chars + redact boundary tags (`<developer>`, `<system>`, `<|im_start|>`, etc.)
  ├─ Reject empty / oversized (>4000 char) queries -> HTTP 400
  ├─ Enforce per-repo lock / lifecycle guards (deleting or busy -> HTTP 409; unready -> HTTP 400)
  ├─ Validate optional `conversation_id` existence & `repository_id` ownership (`HTTP 404` / `HTTP 400`)
  └─ Validate repo `VectorIndexingService` state (`ready`/`partial`) & ChromaDB collection count
  │
  ▼
Semantic Code Retrieval (`app/rag/retriever.py`)
  ├─ Zero-vector fast return when repo was legitimately synced with `0` eligible CodeUnits
  ├─ Local CPU query embedding via Phase 4 `EmbeddingService` (`BAAI/bge-small-en-v1.5`, 384-d)
  ├─ Top-k similarity search via Phase 4 `ChromaVectorStore.query_similar`
  ├─ Unconditional PostgreSQL `CodeUnit` reconciliation (`repository_id` + `id` match; stale/cross-repo rejected)
  └─ Hydrates authoritative `file_path`, `start_line`, `end_line`, `symbol_name`, and bounded snippet
  │
  ├──▶ Empty Evidence Path (`not chunks` -> ZERO LLM / DB writes)
  │      └─ Returns deterministic `ABSTENTION_RESPONSE_TEXT` (`grounded=false`, `abstained=true`,
  │         `model_name=null`, `message_id=null`, `sources=[]`) without invoking Ollama or writing PostgreSQL rows
  │
  ▼ Grounded Evidence Path (`chunks` non-empty)
Tokenizer-Aligned Budget & Injection Hardening (`app/rag/tokenizer.py`, `app/rag/prompts.py`)
  ├─ DB query loads ONLY `(Message.role, Message.content)` newest-first (`LIMIT RAG_MAX_HISTORY_MESSAGES`)
  ├─ `ModelTokenCounter`: cached `Qwen2Tokenizer` (`Qwen/Qwen2.5-3B`) mirroring Ollama ChatML framing (`mode="qwen2_aligned_estimate"`, `buffer=32`),
  │   automatic conservative UTF-8 + syntax-aware ASCII estimator fallback otherwise (`mode="conservative_fallback_estimate"`, `buffer=16`, `is_exact=false`)
  ├─ Reserves explicit generation headroom (`min(1024, max(192, num_ctx // 4))`) + safety buffer, accounting jointly for
  │   SystemMessage + wrapper + query + newest history + `<code_context>` (`counted_prompt_tokens <= available_input_tokens`)
  └─ Sanitizes header metadata (`sanitize_untrusted_metadata`, `sanitize_fence_language`) & tracks exact `included_chunks` physically rendered inside `<code_context>` + sandwich reminder
  │
  ▼
Local LLM Inference (`app/rag/llm_client.py`)
  ├─ `langchain_ollama.ChatOllama` (zero tools/agents bound) via `.env` (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT`, `OLLAMA_NUM_CTX`)
  ├─ Acquires shared app-wide `acquire_inference_permit()` semaphore (`OLLAMA_MAX_CONCURRENT_INFERENCES=1`) across RAG + Phase 6 Agents
  └─ Synchronous (`/ask`) and SSE streaming (`/stream`)
  │
  ▼
Prompt-Visible Citation Validation & Persistence (`app/rag/retriever.py`, `app/services/rag_service.py`)
  ├─ `_finalize_turn_citations()` passes ONLY `included_chunks` to `validate_citations()` (identical for REST & SSE)
  ├─ Retrieved-but-excluded chunks remain `included_in_prompt=false`, `cited_in_answer=false` and cannot be cited
  └─ Atomically persists `Conversation`, `Message` (`user` + `assistant`), and `SourceReference` rows (including persisted `included_in_prompt`)
```

---

## 2. Database Schema & Migrations (`0005` + `0006_phase5_1_provenance`)

Phase 5 introduces three relational tables in reversible Alembic migration [`0005_phase5_rag_conversations.py`](../backend/alembic/versions/0005_phase5_rag_conversations.py), extended by [`0006_phase5_1_provenance.py`](../backend/alembic/versions/0006_phase5_1_provenance.py):

- **`conversations`**: `id`, `repository_id` (`ON DELETE CASCADE`), `title`, `model_name`, `embedding_model`, `created_at`, `updated_at`.
- **`messages`**: `id`, `conversation_id` (`ON DELETE CASCADE`), `role`, `content`, `model_name`, `retrieved_chunks_count`, `latency_ms`, `prompt_tokens`, `completion_tokens`, `created_at` (with ordered same-transaction timestamps `assistant_ts = user_ts + 1us`).
- **`source_references`**: `id`, `message_id` (`ON DELETE CASCADE`), `repository_id` (`ON DELETE CASCADE`), `code_unit_id` (`ON DELETE SET NULL`), `rank`, `file_path`, `language`, `unit_type`, `symbol_name`, `start_line`, `end_line`, `similarity_score`, `snippet`, `cited_in_answer`, `included_in_prompt` (nullable boolean added in `0006`: `True`/`False` for persisted turns, `True` conservatively backfilled only when `role='assistant' AND retrieved_chunks_count=1`, `NULL` for legacy unknown multi-chunk rows), `created_at`.
- Both `Conversation.messages` and `Message.source_references` configure `lazy="noload", passive_deletes=True`.

---

## 3. API Endpoints (`/api/v1/chat`)

| Method | Path | Purpose | Error Semantics / Payload Notes |
|---|---|---|---|
| `POST` | `/api/v1/chat/retrieve` | Embed query and inspect top-k PG-reconciled retrieved chunks without calling Ollama | `400` / `404` / `409` / `503` |
| `POST` | `/api/v1/chat/ask` | Synchronous RAG answer + prompt-visible exact citation provenance | `400` / `404` / `409` / `503` / `504`; deterministic abstention if 0 evidence |
| `POST` | `/api/v1/chat/stream` | SSE stream (`metadata` -> `token` -> `done`/`error`) sharing `_finalize_turn_citations` with REST | Pre-validates repo/query (`400`/`404`/`409`) before streaming; includes `included_in_prompt` per source |
| `GET` | `/api/v1/chat/conversations` | List stored conversations (`?repository_id=&limit=`) ordered by `updated_at` | `200 OK` |
| `GET` | `/api/v1/chat/conversations/{conversation_id}` | Retrieve conversation history and verified `source_references` | Returns persisted `included_in_prompt` (`true`/`false`/`null`); `404` if missing |
| `DELETE` | `/api/v1/chat/conversations/{conversation_id}` | Delete conversation and cascade messages & citations | `204 No Content`, `404` missing conversation |

---

## 4. Phase 5.1 Reliability, Grounding & Security Controls

1. **Persisted Prompt-Only Citation Provenance (`0006_phase5_1_provenance`, `rag_service.py`)**: Both `ask_question()` and `iter_sse_events()` use `_finalize_turn_citations()`, passing ONLY `included_chunks` (the exact chunks emitted inside `<code_context>`) into `validate_citations()` and persisting `included_in_prompt` (`True`/`False`) in `source_references`. `get_conversation_detail()` returns the persisted tri-state (`True`/`False`/`None`) without fabricating legacy values.
2. **Tokenizer-Aligned Conservative Budgeting (`tokenizer.py`, `prompts.py`)**:
   - Because Ollama `0.40.21` returns `404` on `/api/tokenize`, `ModelTokenCounter` never claims universal exactness (`is_exact=False`).
   - **Qwen2-aligned estimate (`token_count_mode="qwen2_aligned_estimate"`)**: Uses cached `Qwen/Qwen2.5-3B` (`Qwen2Tokenizer`) modeling Ollama's Go ChatML template (`_OLLAMA_QWEN25_DEFAULT_SYSTEM`, leading-newline BPE merge behavior) plus `DEFAULT_ALIGNED_SAFETY_BUFFER_TOKENS=32`. Reproducible live parity across 12 cases matched **`11/12` `diff=0` (`P01..P10, P12`)**, with raw literal special-token edge case `P11` conservatively overcounting by `+7` (`12/12` within safety buffer; see [`PHASE5_1_TOKENIZER_VERIFICATION.md`](verification/PHASE5_1_TOKENIZER_VERIFICATION.md)).
   - **Conservative fallback (`token_count_mode="conservative_fallback_estimate"`)**: Syntax-weighted ASCII (`ascii_regular / 3.2 + punct_or_newline * 0.65`) plus `1` token per non-ASCII UTF-8 byte + `DEFAULT_FALLBACK_SAFETY_BUFFER_TOKENS=16`.
3. **Source-Header & Body Prompt Injection Hardening (`prompts.py`)**:
   - `sanitize_untrusted_metadata()` and `sanitize_fence_language()` normalize `file_path`, `symbol_name`, `unit_type`, and fence language inside `format_single_source_block()` against `\r\n\t\v\f\u0085\u2028\u2029`/bidi/zero-width control characters, `<!-- -->` HTML splitters, nested/role/XML delimiters (`<developer>`, `</code_context>`), ChatML tokens, fake `[Source N]` labels, and oversized payloads while keeping normal POSIX paths intact.
   - `_redact_prompt_boundary_tokens()` redacts control/role delimiters inside code snippets, queries, and conversation history. `ChatOllama` binds zero tools/agents.
4. **Frontend Race Isolation (`RagChatPanel.tsx`)**: Separates request ownership via `activeRepoIdRef`, `conversationIdRef`, per-repo `syncingByRepo` / `activeSyncOpByRepoRef`, and independent sequence/abort refs across repo loading, conversation listing, detail loading, SSE streaming, New Chat, and conversation deletion (`6/6` Vitest DOM tests). Renders persisted `included in prompt`, `excluded by prompt budget`, and `prompt provenance unrecorded` states cleanly.

---

## 5. Known Limitations & Residual Risk Boundaries

1. **Frontend Race Coverage Scope**: The Vitest DOM suite passes 6 key race/provenance tests, while two additional frontend race scenarios currently lack direct automated tests.
2. **Metadata Sanitizer Unicode Gap (`U+061C`)**: Source-header sanitization strips standard bidi/zero-width characters, **except `U+061C`** (Arabic Letter Mark), which is not currently covered.
3. **Token Budgeting Is an Estimate, Not a Hard Prompt-Plus-Completion Ceiling**: Ollama `0.40.21` lacks `/api/tokenize`; HuggingFace `Qwen2Tokenizer` parity is empirically verified (`11/12` `diff=0`, `P11` `diff=+7`, `12/12` within `32`-token safety buffer) on `qwen2.5:3b` (`conservative_fallback_estimate` for other models), functioning as a conservative budget estimate rather than a hard prompt-plus-completion runtime cap.
4. **Prompt Injection Residual Risk**: Delimiter/header sanitization, `<developer>`/ChatML redaction, and tool-free execution harden structural boundaries, **but natural-language prompt injection cannot be eliminated completely** when an LLM processes plain text inside repository comments or docstrings.
5. **Single-Worker & Unauthenticated Localhost Scope**: Single-worker process-local locking (`--workers 1`) and unauthenticated localhost execution (`BACKEND_HOST=127.0.0.1`) remain intentionally within pre-Phase 9 scope.
6. **CPU Inference Latency & Legacy Pre-0006 Rows**: On 16 GB RAM CPU hosts, `qwen2.5:3b` averaged `~36.25 s` generation (`13.43 s`–`62.88 s` total, `0` timeouts), and legacy pre-`0006` multi-chunk `source_references` rows preserve `included_in_prompt = NULL`.

---

## 6. Configuration Reference (`.env`)

- `OLLAMA_BASE_URL=http://localhost:11434`
- `OLLAMA_MODEL=qwen2.5:3b`
- `OLLAMA_TIMEOUT=120`
- `OLLAMA_NUM_CTX=4096`
- `OLLAMA_MAX_CONCURRENT_INFERENCES=1` (shared async permit semaphore across Phase 5 RAG and Phase 6 Agents)
- `RAG_TOP_K=5`
- `RAG_MAX_CONTEXT_CHARS=8000`
- `RAG_MAX_HISTORY_MESSAGES=6`
- `RAG_TEMPERATURE=0.1`
- `RAG_MIN_SIMILARITY_SCORE=0.0`

See [`docs/benchmarks/PHASE5_BENCHMARK_REPORT.md`](benchmarks/PHASE5_BENCHMARK_REPORT.md) for code-level vs. file-level FastAPI retrieval telemetry and deterministic no-evidence verification.
