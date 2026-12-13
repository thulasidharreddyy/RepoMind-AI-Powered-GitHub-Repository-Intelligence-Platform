# RepoMind project context

**Snapshot · 14 December 2026**  
RepoMind helps developers explore a GitHub repository, inspect its code structure, ask questions with source references and request specialist analysis. Phases 4, 5 and 5.1 are complete. **Phase 6 is open. Phase 7 has not started.** See the [Phase 6 handoff](PHASE6_HANDOFF.md) before planning agent work.

## How to read this snapshot

The architecture and verification infrastructure below come from inspection of local source, manifests, migrations and test fixtures. Defaults describe the code as written. No services, database state, installed versions or test results were checked at runtime for this snapshot. The history section attributes acceptance decisions and past results to dated reports. No Git metadata was present, so commit history, authorship and uncommitted changes could not be verified.

## Architecture verified in source

### Application boundaries

| Layer | Entry points | Responsibility |
| --- | --- | --- |
| Browser | [main.tsx](frontend/src/main.tsx), [App.tsx](frontend/src/App.tsx), [components](frontend/src/components) | React 18 and TypeScript 5 on Vite 5 with Tailwind CSS 3. The single application shell presents health, repository management, RAG chat and agent runs. Panels use React hooks, fetch and cancellation controls. |
| HTTP API | [main.py](backend/app/main.py), [v1 router](backend/app/api/v1/router.py), [endpoints](backend/app/api/v1/endpoints) | Python 3.11 container target, FastAPI and Uvicorn. Routes under `/api/v1` group health, repositories, chat and agents. Pydantic schemas define request and response contracts. |
| Services | [services](backend/app/services), [settings](backend/app/core/config.py) | Coordinate ingestion, analysis, indexing, Q&A and agent lifecycles. Settings provide environment-overridable defaults. Startup attempts recovery of interrupted ingestion, interrupted agent runs and pending deletions after a successful database check. |
| Storage | [session.py](backend/app/database/session.py), [models](backend/app/models), [Chroma store](backend/app/vector_store/chroma_store.py) | PostgreSQL holds repository content, code units, chat, runs and provenance. SQLAlchemy 2 uses asyncpg for application sessions. Persistent ChromaDB collections contain the searchable vector index. |

Use [backend requirements](backend/requirements.txt), [frontend package metadata](frontend/package.json) and the [npm lockfile](frontend/package-lock.json) for dependencies. Installed libraries alone are insufficient evidence of an implemented feature.

### From GitHub to searchable code

1. **Connect and ingest.** [RepositoryService](backend/app/services/repository_service.py) accepts public repositories and authorized private access. The [GitHub client and checkout code](backend/app/github) use REST trees and blobs first, with restricted Git fallback for eligible failures. [Security helpers](backend/app/security) validate inputs and encrypt stored GitHub tokens. A background ingestion job persists file batches and triggers analysis.
2. **Parse.** [Code analysis](backend/app/code_analysis) filters files, detects languages and tracks SHA-256 hashes. [CodeIntelligenceService](backend/app/services/code_intelligence_service.py) uses Tree-sitter to extract code units and line ranges for Python, JavaScript, TypeScript including TSX, Java, Go, C and C++. Unsupported languages are skipped by the parser pipeline.
3. **Index separately.** [Embedding sync](backend/app/services/embedding_pipeline_service.py) formats eligible code units and uses [Sentence Transformers](backend/app/embeddings/embedding_service.py) with CPU PyTorch. Defaults select normalized `BAAI/bge-small-en-v1.5` embeddings. The persistent cosine collection name defaults to `repomind_repo_<UUID hex>`. Code-unit IDs, content hashes and model metadata support incremental upserts, reconciliation after interrupted batches and removal of stale vectors.
4. **Coordinate mutations.** [Concurrency controls](backend/app/services/concurrency.py) mediate repository operations and active readers. Deletion records intent in PostgreSQL before removing the Chroma collection and completing relational deletion. Startup can retry unfinished cleanup. The stores do not share a transaction.

### Retrieval-augmented generation

- [CodeRetriever](backend/app/rag/retriever.py) embeds the question, searches a single repository's Chroma collection, checks candidates against PostgreSQL code units and removes duplicates and redundant nested spans. Default retrieval requests five results.
- [Prompt assembly](backend/app/rag/prompts.py) bounds history and code context, separates untrusted source material from instructions and reserves generation capacity. [ModelTokenCounter](backend/app/rag/tokenizer.py) estimates token use with a cached Qwen tokenizer when available or a conservative fallback. Both modes include a safety margin.
- [RagService](backend/app/services/rag_service.py) supports retrieval, direct answers, streamed answers and conversation history through the [chat routes](backend/app/api/v1/endpoints/chat.py). Empty retrieval produces an abstention without a generation call. [OllamaLlmClient](backend/app/rag/llm_client.py) uses the LangChain Ollama integration. Defaults select `qwen2.5:3b`, a 4,096-token context and one concurrent inference shared by chat and agents.
- Citation validation compares normalized paths and line ranges against chunks actually included in the prompt. Storage distinguishes retrieval, prompt inclusion and citation in the answer. Chat can return `grounded=true` for an answer generated with evidence even when no citation validates. Check the accepted count and rejected citations separately.

### Phase 6 agents

[AgentService](backend/app/services/agent_service.py) manages admission, deadlines, run history, persistence and server-sent events (SSE). The [agent routes](backend/app/api/v1/endpoints/agents.py) expose `/run`, `/stream` and `/runs` under `/api/v1/agents`.

- The [router](backend/app/agents/router.py) accepts explicit selection, scores clear intents deterministically and can use a bounded model fallback for ambiguous analytical queries. `general_rag` delegates to Phase 5. Specialist routes are `repo_analysis`, `architecture`, `documentation`, `bug_analysis` and `security`.
- The [LangGraph workflow](backend/app/agents/graph.py) gathers evidence, runs specialists sequentially, permits a bounded follow-up file request and aggregates findings. [AgentToolkit](backend/app/agents/tools.py) provides read-only `search_code`, `list_files`, `get_file_content` and `get_code_structure`. Default limits are six logical steps, four tool calls, two specialists, 240 seconds and eight admitted runs. Admission capacity and model inference concurrency are separate limits.
- [Specialists](backend/app/agents/specialists.py) classify claims. The [aggregator](backend/app/agents/aggregator.py) rechecks each specialist against its own prompt evidence. Run states distinguish `grounded`, `partially_grounded`, `evidence_only`, `ungrounded` and `abstained`. A valid citation alone cannot establish a defect.
- [RagChatPanel](frontend/src/components/RagChatPanel.tsx) receives streamed model output. [AgentWorkflowPanel](frontend/src/components/AgentWorkflowPanel.tsx) displays step events, chunks of the completed answer, findings and history. Its verification badges reflect backend fields. See [the open blockers](PHASE6_HANDOFF.md) before relying on them.

## Database and migration history

[database/init.sql](database/init.sql) initializes PostgreSQL extensions. [Alembic](backend/alembic/env.py) manages the application schema. The [revision files](backend/alembic/versions) form a single chain. The last revision on disk is `0009_phase6_final_remediation`. Checking the revision applied to a live database is a separate operation.

| Revision ID | Schema purpose |
| --- | --- |
| `0001_initial_repos` | `repositories` and `repository_files` |
| `0002_phase3_code_intel` | File analysis metadata and `code_units` |
| `0003_phase4_embeddings` | Repository and code-unit embedding state |
| `0004_phase4_deletion_recovery` | Durable deletion intent via `deletion_requested_at` |
| `0005_phase5_rag_conversations` | `conversations`, `messages` and `source_references` |
| `0006_phase5_1_provenance` | Nullable `included_in_prompt` for chat source provenance |
| `0007_phase6_agent_execution` | `agent_runs`, `agent_step_logs` and `agent_source_references` |
| `0008_phase6_audit_remediation` | Evidence availability, grounding status, structured findings and specialist attribution |
| `0009_phase6_final_remediation` | Reconciles legacy grounding fields and adds `ck_agent_runs_grounding_invariant` |

The last constraint requires any run marked `grounded=true` to have `grounding_status='grounded'`, evidence available and no abstention. It enforces consistency between fields. Semantic verification of each finding remains application logic.

## Deployment and limitations

- [Vite](frontend/vite.config.ts) serves development traffic on port 5173 and proxies `/api` to loopback port 8000. The [Compose definition](docker-compose.yml) publishes loopback ports 8080 for the [Nginx frontend](frontend/nginx.conf), 8000 for the API and 5432 for PostgreSQL 16 by default. Nginx disables API buffering for SSE.
- The optional `local-ollama` profile supplies a private Ollama service and model pull job. Otherwise configure a reachable Ollama endpoint. Named volumes persist PostgreSQL, Chroma, embedding cache and Ollama data. The [backend entrypoint](backend/docker-entrypoint.sh) applies Alembic upgrades before starting one Uvicorn worker. Starting this stack can change database state.
- Keep access trusted and local. Authentication and per-user isolation are unfinished. Locks, leases, inference permits and retry registries are process-local. Multiple workers or replicas would invalidate those assumptions. See [deployment notes](docs/DEPLOYMENT.md). No deployment smoke test was run for this handoff.
- CPU model latency, bounded context, estimated token counts and untrusted repository text limit answer quality. Phase 6 also has unresolved evidence and lifecycle defects. Exhausted terminal-write retries are recorded in memory and logs. A subsequent startup can reconcile persisted interrupted runs.

## Verification infrastructure

| Scope | Location and checks for future authorized changes |
| --- | --- |
| Backend | [pytest settings](backend/pytest.ini) and [tests](backend/tests) use pytest and pytest-asyncio. From `backend/`, use the project's Python environment with `python -m pytest tests/unit` for unit coverage. |
| Integration and migrations | [Integration fixtures](backend/tests/integration/conftest.py) use HTTPX ASGI transport, isolated async sessions and an Alembic upgrade. Confirm a separate PostgreSQL database such as `repomind_test` before `python -m pytest tests/integration` or the full `python -m pytest`. Some tests change schema revisions. Run sequentially on the isolated database. |
| Frontend | From `frontend/`, `npm test` uses [Vitest](frontend/vitest.config.ts), jsdom and Testing Library. `npm run lint` runs ESLint and `npm run build` runs TypeScript and Vite. Both chat and agent panels have lifecycle tests. |
| Live evaluation | [Backend scripts](backend/scripts) cover Phase 5 and Phase 6 benchmarks and tokenizer parity. They require separate environment checks and write generated evidence. Keep their results distinct from regression suites. |

## History from project records

The [development log](docs/development/DEVELOPMENT_LOG.md) and [project status](PROJECT_STATUS.md) record the following milestones. These are historical statements, with no new test execution implied.

- **26 November 2026 · Phase 4 completed.** Steps 10–11 describe local embeddings, persistent indexing, lock coordination and deletion recovery.
- **7 December 2026 · Phases 5 and 5.1 completed.** Steps 12–16 record RAG delivery, citation provenance, prompt hardening and UI lifecycle work. The final acceptance was **CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS**. The [tokenizer report](docs/verification/PHASE5_1_TOKENIZER_VERIFICATION.md) records 11 exact matches in 12 cases and all 12 within the safety margin.
- **12–13 December 2026 · Phase 6 remains open.** Steps 17–20 record LangGraph delivery, early audit fixes and the first two final remediation rounds. The [Remediation 3 report](docs/verification/PHASE6_FINAL_REMEDIATION_3.md) follows those summaries. The [independent audit after round 3](docs/verification/PHASE6_FINAL_INDEPENDENT_AUDIT_POST_REMEDIATION_3.md) supersedes the older pending-review status in the README, project status and verification summary. Its verdict is **NOT READY – BLOCKERS REMAIN**. Phase 7 requires separate explicit approval.

## Baseline protection review

The root [ignore rules](.gitignore) and [frontend rules](frontend/.gitignore) cover real environment files, common keys, dependency trees, caches, local databases, build output and logs. The verification logs are therefore excluded even when Markdown links refer to them. Preserve reviewed templates, the npm lockfile, initialization SQL and Alembic history.

Before any authorized baseline commit, review the candidate paths and contents for credentials, private source, local paths and generated data. The current rules leave three generated outputs eligible for staging.

- `docs/benchmarks/phase5_fastapi_benchmark_results.json`
- `docs/benchmarks/phase6_agents_benchmark_results.json`
- `docs/verification/phase5_1_tokenizer_parity.json`

Consider excluding `docs/benchmarks/*_benchmark_results.json` and `docs/verification/phase5_1_tokenizer_parity.json` from the baseline. Review any decision to publish those outputs as historical evidence separately. Additional preventive patterns include `backups/`, `*.dump`, `*.backup`, `*.sql.gz`, `*.sqlite*-wal`, `*.sqlite*-shm`, `*.db-wal`, `*.db-shm`, `.pgpass`, `*.p12`, `*.pfx`, `frontend/coverage/` and `.coverage.*`. This review made no Git or ignore-rule changes.
