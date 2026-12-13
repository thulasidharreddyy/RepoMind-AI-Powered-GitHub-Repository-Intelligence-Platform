# RepoMind Technical Documentation – Module 15: AI Agent System (Phase 6 – LangGraph)

> Document: `docs/15_AI_AGENT_SYSTEM.md`  
> Phase: 6 – AI Agent System (**PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT**, Date: `2026-12-13`)  
> Migrations: [`0007_phase6_agent_execution.py`](../backend/alembic/versions/0007_phase6_agent_execution.py) + [`0008_phase6_audit_remediation.py`](../backend/alembic/versions/0008_phase6_audit_remediation.py) + [`0009_phase6_final_remediation.py`](../backend/alembic/versions/0009_phase6_final_remediation.py)  
> Scope Note: Implements hybrid intent routing, `general_rag` bypass to closed Phase 5 `RagService`, 5 bounded read-only specialist agents orchestrated via `langgraph==1.3.2`, per-specialist citation provenance isolation, PostgreSQL `CHECK`-enforced explicit grounding semantics (`grounded` / `partially_grounded` / `evidence_only` / `ungrounded` / `abstained`), strict `1`-node-per-step logical limit enforcement (`steps_executed <= max_steps`), fail-closed construct-specific & clause-level A4 claim-to-evidence validation (`confirmed_defect` / `evidence_supported` / `potential_issue`), unified preflight/init/SSE/graph/persistence `AGENT_TIMEOUT_SECONDS` deadline, `FOR UPDATE` atomic terminal state locks (`TerminalTransitionConflictError`), bounded SSE/fallback cancel drain with `RepositoryReadLease` + atomic `AgentAdmissionLease` + lingering task supervision (`drain_lingering_agent_tasks`), `HTTP 409` active-run delete guard, per-repository read leases blocking conflicting repo deletions (`HTTP 409`), `agent_max_concurrent_runs=8`, application-wide shared Ollama inference semaphore (`OLLAMA_MAX_CONCURRENT_INFERENCES=1` across Agents and RAG), public error sanitization, startup crash recovery, and minimal UI (`AgentWorkflowPanel`). Redis/Celery, Phase 7 multi-repo comparison, Phase 8 dependency visualization, and Phase 9 auth remain unstarted/deferred (`Phase 7: NOT STARTED – AWAITING EXPLICIT USER APPROVAL`).

---

## 1. LangGraph Architecture (`backend/app/agents/`)

```
User Query + repository_id (+ optional requested_agent, enable_multi_agent)
  │
  ▼
AgentService._validate_request_params & pre-flight (HTTP 400 / 404 / 409)
  │
  ▼
router_node (`app/agents/router.py`)
  ├─ Explicit `requested_agent` in {general_rag, repo_analysis, architecture, documentation, bug_analysis, security}
  ├─ Deterministic fast-path scoring across specialist patterns vs focused Q&A patterns
  └─ Bounded `qwen2.5:3b` LLM classifier fallback if ambiguous (`general_rag` on error/parse failure)
  │
  ├──▶ `general_rag` -> Phase 5 `RagService` bypass (`used_rag_bypass=true`, zero extra overhead)
  │
  ▼ Specialist Graph (`app/agents/graph.py` – LangGraph `StateGraph`)
gather_evidence_node (`AgentToolkit`, immutable `repo_id`, PostgreSQL + ChromaDB ONLY)
  ├─ `get_code_structure` -> Phase 3 AST `CodeUnit` summary
  ├─ `list_files`         -> bounded PostgreSQL `RepositoryFile` tree
  ├─ `search_code`        -> Phase 5 `CodeRetriever` (PostgreSQL `CodeUnit` reconciled)
  └─ `get_file_content`   -> bounded line slice from `RepositoryFile` when <3 chunks found
  │
  ▼
specialist_node (`app/agents/specialists.py`)
  ├─ Enforces `steps_executed <= max_steps` before executing every node (including multi-specialist & followup passes)
  ├─ 0 files & 0 chunks -> deterministic `AGENT_ABSTENTION_TEXT` (`llm_calls=0`, `abstained=true`, `grounding_status="abstained"`)
  ├─ `build_specialist_messages()` enforces `ModelTokenCounter` headroom + `num_predict` cap
  ├─ Tracks exact prompt-visible chunks separately per specialist (`agent_name`) for strict isolation
  ├─ Acquires shared app-wide inference semaphore (`acquire_inference_permit`, `OLLAMA_MAX_CONCURRENT_INFERENCES=1`)
  ├─ Up to `agent_max_specialists_per_run=2` specialists run sequentially when `enable_multi_agent=true`
  └─ Single bounded `followup_tool_node` -> second `specialist_node` pass (`<= 1` cycle) for `NEED_FILE:` (when step budget permits)
  │
  ▼
aggregator_node (`app/agents/aggregator.py`)
  ├─ Dedupes & validates citations STRICTLY against each specialist's own `prompt_visible_chunks` (blocks cross-specialist leakage)
  ├─ Enforces Bug/Security structured evidence discipline (downgrades uncited/hedged claims to `potential_issue`)
  ├─ Computes explicit grounding semantics (`grounded`, `partially_grounded`, `evidence_only`, `ungrounded`, `abstained`)
  └─ Persists `AgentRun`, `AgentStepLog`, and per-specialist `AgentSourceReference` rows to PostgreSQL
```

---

## 2. Database Schema (`0007` + `0008` + `0009_phase6_final_remediation`)

Defined in [`backend/app/models/agent_run.py`](../backend/app/models/agent_run.py), [`0007_phase6_agent_execution.py`](../backend/alembic/versions/0007_phase6_agent_execution.py), [`0008_phase6_audit_remediation.py`](../backend/alembic/versions/0008_phase6_audit_remediation.py), and [`0009_phase6_final_remediation.py`](../backend/alembic/versions/0009_phase6_final_remediation.py):

- **`agent_runs`**: `id`, `repository_id` (`ON DELETE CASCADE`), `conversation_id` (`ON DELETE SET NULL`), `query`, `requested_agent`, `routed_agent`, `routing_reason`, `used_rag_bypass`, `evidence_available`, `grounded` (default `false`), `grounding_status` (`grounded` / `partially_grounded` / `evidence_only` / `ungrounded` / `abstained`), `abstained`, `status` (`running` / `completed` / `abstained` / `cancelled` / `failed` / `timed_out`), `final_answer`, `error_message`, `steps_executed` (logical graph steps, `<= max_steps`), `tool_calls_count`, `model_name`, `total_latency_ms`, `prompt_tokens`, `completion_tokens`, `rejected_citations_json`, `findings_json`, `created_at`, `completed_at`, protected by PostgreSQL constraint `ck_agent_runs_grounding_invariant`: `(NOT grounded) OR (grounding_status = 'grounded' AND NOT abstained AND evidence_available)`.
  - *Reconciled `0007 -> 0008 -> 0009` backfill*: Preserves verified grounded runs while normalizing contradictory `evidence_only`/`partially_grounded`/`ungrounded`/`abstained`/zero-evidence rows (`grounded = (grounding_status = 'grounded')`) and normalizing responses uniformly via `normalize_agent_grounding(...)`.
- **`agent_step_logs`**: `id`, `run_id` (`ON DELETE CASCADE`), `step_index`, `node_name`, `agent_name`, `tool_name`, `tool_args_json`, `summary`, `latency_ms`, `status`, `created_at` (detailed trace events list; UI & telemetry distinguish `steps_executed` logical steps from `trace_events_count`).
- **`agent_source_references`**: `id`, `run_id` (`ON DELETE CASCADE`), `repository_id` (`ON DELETE CASCADE`), `code_unit_id` (`ON DELETE SET NULL`), `agent_name` (originating specialist identifier), `rank`, `file_path`, `language`, `unit_type`, `symbol_name`, `start_line`, `end_line`, `similarity_score`, `snippet`, `cited_in_answer`, `included_in_prompt`, `source_tool`, `created_at`.

Both `AgentRun.steps` and `AgentRun.source_references` configure `lazy="noload", passive_deletes=True`. Startup lifespan calls `AgentService.recover_interrupted_runs()` in [`main.py`](../backend/app/main.py) to mark orphaned `"running"` runs as `"failed"`.

---

## 3. API Endpoints (`/api/v1/agents`)

Implemented in [`backend/app/api/v1/endpoints/agents.py`](../backend/app/api/v1/endpoints/agents.py) and [`backend/app/services/agent_service.py`](../backend/app/services/agent_service.py):

| Method | Path | Purpose | Error Semantics |
|---|---|---|---|
| `POST` | `/api/v1/agents/run` | Synchronous routing + RAG bypass or specialist workflow under complete `AGENT_TIMEOUT_SECONDS` deadline | `400` / `404` / `409` / `503` / `504` |
| `POST` | `/api/v1/agents/stream` | Real-time SSE (`metadata`, `step`, `token`, `done`, `error`) with background task cancellation on client disconnect | Pre-validates (`400` / `404` / `409` / `504`), cancels & awaits background graph task on disconnect, persists terminal `"cancelled"` |
| `GET` | `/api/v1/agents/runs` | List stored agent runs (`?repository_id=&limit=`) | `200 OK` |
| `GET` | `/api/v1/agents/runs/{run_id}` | Full run trace (`steps`), `findings`, `grounding_status`, and per-specialist citation provenance (`sources`) | `200 OK` / `404 Not Found` |
| `DELETE` | `/api/v1/agents/runs/{run_id}` | Delete terminal agent run (`FOR UPDATE` row lock + active registry guard) | `204 No Content` / `404` missing / **`409 Conflict` if `running`** |

---

## 4. Security, Concurrency & Resource Controls

- **Read-Only Repository Isolation & Cross-Service Deletion Coordination**: `AgentToolkit` queries PostgreSQL and ChromaDB scoped to server-validated `repo_id`, verifying active repository status (`_ensure_repo_active`) on every tool call and releasing read snapshots cleanly via `release_read_snapshot()`. Zero filesystem opens (`open`), OS walks, subprocesses, or network calls exist in `tools.py`. `AgentService` acquires non-exclusive `acquire_repository_read(repo_id)` leases and PostgreSQL `with_for_update(read=True)` row locks, preventing `RepositoryService.disconnect_repository()` from deleting repositories while agents execute (`HTTP 409`). Conversely, `disconnect_repository()` acquires `acquire_repository_lock(repo_id)` and blocks new agent runs (`HTTP 409`) once deletion starts (`deleting` / `delete_failed`).
- **Per-Specialist Provenance, Grounding Invariant & Claim-to-Evidence Verification**: Specialist A cannot cite chunks seen only by Specialist B; `bug_analysis` and `security` claims must pair inline citations (zero rejected citations in the claim) with comment-stripped construct/symbol evidence across separated domains (`SQLi`, `CMDi/Eval/YAML/Pickle` with list-arg `shell=False` default detection, `plain_http`, `open_redirect` requiring HTTP redirect sinks rather than `url`/`redirect` parameter names, `ssrf_fetch`, `path_traversal`, `xss`, `secrets`, `tls`, `weak_crypto`, `auth_bypass`, `concurrency_race`, `resource_leak`, `exception_swallow`, `null_timeout`), without contradiction, conditional hedging (`if`/`might`/`could`), unrecognized defect terms, or piggybacked sub-clauses, otherwise downgrading deterministically to `potential_issue` (`evidence_verified=false`). Static verification does not prove runtime exploitability. PostgreSQL `ck_agent_runs_grounding_invariant` and `normalize_agent_grounding(...)` prevent `grounded=true` on non-grounded outcomes.
- **Sanitization & Public Error Redaction (`app/agents/sanitizer.py`)**: Strips `U+061C` (Arabic Letter Mark), bidirectional overrides, and control characters from agent metadata and `NEED_FILE:` path arguments; rejects traversal (`..`), drive letters (`C:\`), null bytes, and absolute paths via `validate_safe_repo_path()`; `sanitize_public_error()` / `sanitize_public_text()` strip PostgreSQL DSNs, SQL fragments, local filesystem paths, credentials (`ghp_`, `github_pat_`, Bearer tokens), and stack traces from HTTP, SSE, and DB error strings while keeping full diagnostics in server logs.
- **Process-Wide Ollama Concurrency Limiter (`app/services/concurrency.py`)**: Loop-scoped `asyncio.Semaphore(OLLAMA_MAX_CONCURRENT_INFERENCES)` (default `1` for CPU-only 16 GB RAM hosts) shared across Phase 6 LangGraph agents and Phase 5 `OllamaLlmClient` RAG generation (`acomplete` / `astream`), preventing concurrent CPU inference thrashing while avoiding nested deadlocks across sequential specialists.
- **Complete-Run Timeout, Bounded Drain & Atomic Admission Mechanics (`app/services/agent_service.py`, `concurrency.py`)**: `AGENT_TIMEOUT_SECONDS` (default `240`) bounds preflight, routing, gather, specialist inference, follow-ups, aggregation, and persistence via monotonic deadline (`504` / `status="timed_out"`). Both `run_agent()` and `prepare_stream()` atomically reserve `AgentAdmissionLease` (`reserve_agent_run_slot`) before awaiting preflight queries (`HTTP 409` on burst limit `agent_max_concurrent_runs=8`). Both `_persist_terminal_fallback()` (`TERMINAL_FALLBACK_WRITE_TIMEOUT=5.0`, `TERMINAL_FALLBACK_CANCEL_DRAIN_TIMEOUT=2.0`) and `iter_sse_events()` (`SSE_TASK_DRAIN_TIMEOUT=5.0`, single-cancel `bg_cancel_sent` guard, internal `_SseClientDisconnected` separated from external `CancelledError`/`GeneratorExit`) transfer `RepositoryReadLease`, active-run unregistration, and `AgentAdmissionLease` release to `task.done()` callbacks while tracking slow-draining tasks (`register_lingering_agent_task` / lifespan `drain_lingering_agent_tasks`), so Ollama's native C++ runner dropping closed sockets asynchronously never releases safety locks early.
- **Resource Caps (`backend/app/core/config.py`)**: `agent_max_steps=6` (range `1..20`, strictly `1` node invocation per logical step with zero post-limit `budget_stop`/`aggregator` nodes), `agent_max_tool_calls=4`, `agent_max_tool_output_chars=4000`, `agent_num_predict=768`, `agent_max_concurrent_runs=8` (range `1..64`), `agent_timeout_seconds=240` (`ollama_timeout=120`), `ollama_max_concurrent_inferences=1` (`1..16`), `agent_enable_multi_agent=true`, `agent_max_specialists_per_run=2`, `agent_temperature=0.1`. Also wraps `astream` `aclose()` inside `acquire_inference_permit()` and enforces `SELECT ... FOR UPDATE` single-winner terminal state locks across `_persist_completed_run()` and `_persist_terminal_fallback()`.
