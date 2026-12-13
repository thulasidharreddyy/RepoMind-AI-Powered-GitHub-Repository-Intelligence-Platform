# RepoMind – Intelligent Codebase Assistant

> An AI-powered GitHub Repository Intelligence Platform that helps developers understand, analyze, compare and explore software repositories using Code Intelligence (Tree-sitter), Retrieval-Augmented Generation (RAG), Vector Databases, and AI Agents.

> [!WARNING]
> **Trusted Local Use Only (Pre-Phase 9 Notice):** User authentication, JWT authorization, and per-user repository isolation are scheduled for **Phase 9**. Until Phase 9 is completed, bind RepoMind strictly to `127.0.0.1` / `localhost` for trusted local development and do not expose it to untrusted users or public networks.

---

## Key Features

| Feature | Status | Description |
|---------|--------|-------------|
| 🔗 GitHub Integration | ✅ **Ready (Phase 2 Hardened)** | Connect public and authorized private repos with 5-layer SSRF defense, redirect validation, bounded rate-limit retries, REST blob retrieval, and locked-down Git fallback |
| 🔍 Code Intelligence | ✅ **Ready (Phase 3 Complete)** | Tree-sitter AST parsing across 7 languages (Python, JS, TS, Java, Go, C, C++), centralized file filtering, SHA-256 incremental hash tracking, PostgreSQL `code_units` storage |
| 🧠 Embeddings & Vector Search | ✅ **Ready (Phase 4 Complete)** | Local CPU `BAAI/bge-small-en-v1.5` (`sentence-transformers`) + persistent ChromaDB collections (`repomind_repo_<hex>`) + incremental hash sync & crash recovery |
| 💬 RAG Engine | ✅ **CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS** *(Audit: Dec 7, 2026)* | Local LLM Q&A via Ollama (`qwen2.5:3b`, `langchain-ollama`, shared `OLLAMA_MAX_CONCURRENT_INFERENCES=1` limiter), SSE streaming, persisted citation provenance (`0006_phase5_1_provenance`), source-header & delimiter sanitization, conservative `ModelTokenCounter` estimate, race-safe UI (`8/8` Vitest DOM tests) |
| 🤖 AI Agents | 🔍 **PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT** | `langgraph==1.3.2` hybrid router + `general_rag` bypass, 5 read-only specialists, per-specialist provenance (`0008` + `0009_phase6_final_remediation` + `ck_agent_runs_grounding_invariant`), construct-specific & clause-level A4 validation, strict `1`-node-per-step budget, bounded SSE/fallback cancel drain with `RepositoryReadLease` + atomic `AgentAdmissionLease`, `FOR UPDATE` terminal locks, `agent_max_concurrent_runs=8`, shared Ollama semaphore, `AgentWorkflowPanel.tsx` (`6/6` Vitest), `129/129` backend tests, live `fastapi` benchmark `route_accuracy=1.0` & `citation_acceptance_rate=0.9333` (`28/30`) |
| ⚡ Repo Comparison | ⬜ **NOT STARTED – AWAITING EXPLICIT USER APPROVAL** *(Phase 7)* | Side-by-side multi-repository comparison |
| 📊 Dependency Visualization | ⬜ Planned (Phase 8) | Interactive React Flow dependency graphs |
| 🔒 Auth & User Isolation | ⬜ Planned (Phase 9) | Sign-in and per-user repository protection are not implemented yet |
| 🐳 Docker & Deployment | 🟡 **Prepared (Phase 13)** | Docker Compose stack and deployment guide added; public access still requires authentication and data isolation |

---

## Technology Stack

| Layer | Technology |
|-------|-----------|
| Frontend | React 18, TypeScript 5, Vite 5, Tailwind CSS 3 |
| Backend | Python 3.11, FastAPI, SQLAlchemy 2 (Async), Alembic |
| Code Intelligence | Tree-sitter (`0.25.2`) across Python, JavaScript, TypeScript/TSX, Java, Go, C, C++ |
| Embeddings & Vector Store | `BAAI/bge-small-en-v1.5` via `sentence-transformers==6.3.0` (`torch+cpu`) + persistent `chromadb==1.5.9` |
| App DB | PostgreSQL 16 (`postgres:16-alpine` via Docker) |
| LLM / RAG / Agents | **Phases 5.1–6**: Ollama (`qwen2.5:3b`), `langchain-core==1.9.2`, `langchain-ollama==1.2.0`, `langchain-chroma==1.2.0`, **`langgraph==1.3.2`**, `Qwen2Tokenizer` estimate + safety buffer |

---

## Quick Start with Docker Compose

> Prerequisite: Docker Desktop (Windows/macOS) or Docker Engine with the Compose plugin (Linux).

For a new installation, copy `.env.example` to `.env` and set a unique URL-safe `POSTGRES_PASSWORD`. Both database URLs reference that setting. Generate the two development keys below and put them in the matching `CHANGE_ME` fields. Keep existing installations' passwords and encryption keys unchanged.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
py -c "import base64,secrets; print('SECRET_KEY='+secrets.token_hex(32)); print('GITHUB_TOKEN_ENCRYPTION_KEY='+base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Build and start the stack with local Ollama inference:

```powershell
docker compose --profile local-ollama up --build -d
docker compose logs -f ollama-pull
```

When the model download finishes, open `http://localhost:8080`. API docs are at `http://localhost:8080/api/docs`. The first build and model downloads are large. PostgreSQL, ChromaDB, embeddings, and Ollama models use persistent Docker volumes. `docker compose down` preserves them; `docker compose down --volumes` deletes them.

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for hosted deployments, a Render setup outline, HTTPS, domain routing, persistent storage, and the current authentication limitation.

> **Public deployment:** The app does not have sign-in or user data isolation yet. Keep it local or behind an invite-only access gateway until Phase 9 authentication and authorization are implemented.

### Manual development without the full Compose app

The backend can also run directly with Python 3.11 and the frontend with Node.js. Start PostgreSQL with Compose, copy `backend/.env.example` to `backend/.env`, configure its database and Ollama URLs, install dependencies, run `alembic upgrade head`, then start Uvicorn on `127.0.0.1` and Vite with `npm run dev`. This option is useful for code changes; the Compose workflow above is the easiest full-stack run.

### Running Tests (Reproducible Offline Suite)

Unit tests use temporary keys and need no PostgreSQL server or real `.env`. The tokenizer parity assertions require the `Qwen/Qwen2.5-3B` tokenizer files in the local Hugging Face cache under `backend/models_cache` (or `EMBEDDING_CACHE_DIR`). To prepare a fresh checkout, install the backend requirements and run the following from `backend/`. The first command downloads tokenizer files and can be omitted when they are already cached.
```powershell
.\venv\Scripts\python.exe -c "from transformers import AutoTokenizer; AutoTokenizer.from_pretrained('Qwen/Qwen2.5-3B', cache_dir='./models_cache')"
.\venv\Scripts\python.exe -m pytest tests/unit -v
```

Integration tests apply migrations. Use a dedicated PostgreSQL role with a unique test password and a separate database ending in `_test`. Set `TEST_DATABASE_URL` in the test process or private `backend/.env` using the asyncpg format in `backend/.env.example`. The integration suite and live Phase 5 and 6 benchmarks require this setting.

For a fresh local Compose instance, the following optional setup runs from the project root. The role creation command prompts for the test password.
```powershell
docker compose exec postgres createuser -U repomind --pwprompt test_role
docker compose exec -T postgres createdb -U repomind -O test_role repomind_test
Get-Content database\init.sql | docker compose exec -T postgres psql -U repomind -d repomind_test

cd backend
.\venv\Scripts\pytest.exe -v
```

---

## Project Status

> **Phase 5.1 — `CLOSED — ACCEPTED WITH DOCUMENTED LIMITATIONS`** (Dec 7, 2026). **Phase 6 — `PHASE 6 FINAL REMEDIATION 2 COMPLETE – PENDING INDEPENDENT RE-AUDIT`** (Dec 13, 2026). Verification baseline: **129** backend tests passed (`82` unit + `47` integration), **14** frontend Vitest tests passed (`6` `AgentWorkflowPanel` + `8` `RagChatPanel`), Alembic migration **`0009_phase6_final_remediation`**, live Phase 6 FastAPI benchmark **`route_accuracy=1.0`, `bypass_accuracy=1.0`, `0` timeouts, `citation_acceptance_rate=0.9333` (`28/30`), `1` grounded / `5` partially_grounded / `1` evidence_only**. Phase 7 (`NOT STARTED – AWAITING EXPLICIT USER APPROVAL`) remains unstarted pending independent Phase 6 re-audit and explicit user approval. See [PROJECT_STATUS.md](PROJECT_STATUS.md) and [docs/verification/PHASE6_FINAL_REMEDIATION_2.md](docs/verification/PHASE6_FINAL_REMEDIATION_2.md).

---

## Documentation

| Document | Description |
|---------|-------------|
| [DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md) | Phase-by-phase implementation plan |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System architecture diagrams and data flow |
| [TECH_STACK.md](TECH_STACK.md) | Technology choices and pinned versions |
| [docs/PHASE2_CORRECTION_REPORT.md](docs/PHASE2_CORRECTION_REPORT.md) | Phase 1 & Phase 2 audit remediation summary |
| [docs/11_GITHUB_INTEGRATION.md](docs/11_GITHUB_INTEGRATION.md) | GitHub integration, SSRF defense, rate limiting, credential security |
| [docs/12_CODE_INTELLIGENCE.md](docs/12_CODE_INTELLIGENCE.md) | Phase 3 Tree-sitter parsing, filtering, hashing, schema documentation |
| [docs/13_EMBEDDINGS_AND_VECTOR_DB.md](docs/13_EMBEDDINGS_AND_VECTOR_DB.md) | Phase 4 local embeddings, persistent ChromaDB store, incremental sync & recovery |
| [docs/14_RAG_ENGINE.md](docs/14_RAG_ENGINE.md) | Phase 5 RAG retrieval, grounded prompt isolation, Ollama SSE streaming & conversation schema |
| [docs/15_AI_AGENT_SYSTEM.md](docs/15_AI_AGENT_SYSTEM.md) | Phase 6 LangGraph agent routing, 5 read-only specialists, remediation bounds & migrations `0007`–`0009` |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Docker Compose workflow, hosting options, Ollama, persistent storage, domains, HTTPS, logging, and public access limits |
| [docs/benchmarks/PHASE5_BENCHMARK_REPORT.md](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md) | Phase 5 10-question FastAPI retrieval & LLM benchmark telemetry and model decision |
| [docs/benchmarks/PHASE6_AGENT_REPORT.md](docs/benchmarks/PHASE6_AGENT_REPORT.md) | Phase 6 live FastAPI LangGraph routing, multi-specialist CPU latency & citation benchmark |
| [docs/development/DEVELOPMENT_LOG.md](docs/development/DEVELOPMENT_LOG.md) | Continuous engineering step log |

---

## License

MIT License — Free for personal and commercial use.
