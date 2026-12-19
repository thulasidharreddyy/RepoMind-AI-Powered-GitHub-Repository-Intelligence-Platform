# RepoMind – Technology Stack

> Stack verified through Phase 14 · 19 December 2026. Exact pinned dependencies live in [`backend/requirements.txt`](backend/requirements.txt) and [`frontend/package-lock.json`](frontend/package-lock.json). See [`PROJECT_STATUS.md`](PROJECT_STATUS.md).

---

## Why These Choices?

Every technology below was chosen to satisfy three constraints:
1. **Completely free and open-source**
2. **Runnable on a 16 GB RAM / no discrete GPU machine**
3. **Industry-standard and production-worthy**

---

## Backend

| Technology | Version | Purpose | Why Selected |
|-----------|---------|---------|-------------|
| Python | 3.11+ | Primary backend language | Strongest AI/ML ecosystem |
| FastAPI | Latest | REST API framework | Async, fast, auto-docs via OpenAPI |
| Pydantic v2 | Latest | Data validation & schemas | Native FastAPI integration |
| SQLAlchemy | 2.x | ORM for PostgreSQL | Industry standard, async support |
| Alembic | Latest | Database migrations | Official SQLAlchemy migration tool |
| Uvicorn | Latest | ASGI server | FastAPI's recommended server |
| python-jose | Latest | JWT token handling | Lightweight JWT library |
| passlib + bcrypt | Latest | Password hashing | bcrypt is the gold standard |
| httpx | Latest | Async HTTP client | For GitHub API calls |
| GitPython | Latest | Git repo operations | Cloning & traversal |
| python-dotenv | Latest | Env variable loading | Standard .env management |

> [!NOTE]
> **Redis and Celery are deferred.** Per the revised plan, background task infrastructure
> is not introduced until the core indexing and RAG workflow is proven to work correctly.
> When background workers become genuinely necessary, they will be added with full
> documentation of exactly why they were needed. FastAPI's built-in `BackgroundTasks`
> will handle lightweight async work in the interim.

---

## Generative AI

| Technology | Version | Purpose | Why Selected |
|-----------|---------|---------|-------------|
| Ollama | `0.40.21` | Local LLM server | Verified locally on Windows 11; no API key cost |
| **Qwen2.5:3b** | `357c53fb659c` (`1.9 GB`) | Primary local LLM (**retained post-Phase 5.1**) | `10/10` file hit (`6/10` code H@1, `10/10` code H@5), `23/23` (`100%`) exact prompt-only citations, `~36.25 s` CPU gen avg, `NO_EVIDENCE_SCENARIO` passed, `11/12` parity `diff=0` (`12/12` within `32`-tok buffer), fits 16 GB RAM |
| LangChain Core | `1.9.2` | Prompt/message & runnable primitives | Preserved unchanged alongside Phase 6 LangGraph |
| `langchain-ollama` | `1.2.0` | Ollama <-> LangChain bridge (`ChatOllama`) | Sync `ainvoke` + async token `astream` + optional Phase 6 `num_predict` cap |
| `ollama` (Python) | `0.6.5` | Underlying Ollama client | Managed cleanly via `langchain-ollama` |
| **LangGraph** | **`1.3.2`** *(Phase 6)* | Bounded specialist orchestration (`StateGraph`) | Drives router, read-only tool evidence gathering, 5 specialists & aggregator (`agent_max_steps=6`, `agent_max_tool_calls=4`, no Redis/Celery) |

### Model Selection — Phase 5 & Phase 6 Benchmark Evidence ([`PHASE5_BENCHMARK_REPORT.md`](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md), [`PHASE6_AGENT_REPORT.md`](docs/benchmarks/PHASE6_AGENT_REPORT.md))

> [!NOTE]
> Evaluated `qwen2.5:3b` and `BAAI/bge-small-en-v1.5` across **10 real FastAPI codebase questions** (`54` Python files, `1,202` AST `CodeUnit`s). Both retained with configurable `.env` fallbacks (`OLLAMA_MODEL`, `EMBEDDING_MODEL`). Cross-encoder reranking remains deferred (`Hit@1 = 1.00` achieved without reranker).

| Model | RAM Required | Status |
|-------|-------------|--------|
| **qwen2.5:3b** | ~3 GB | ✅ Initial candidate |
| qwen2.5:7b | ~7 GB | ⚠️ Evaluation option if RAM permits |
| gemma2:2b | ~2.5 GB | ✅ Quality fallback |
| Llama3.1:8b | ~8 GB | ⚠️ Performance risk on 16 GB total |
| Llama3.1:70b | ~40 GB | ❌ Too large |

All model names are stored in `.env`. Changing the model requires only updating `.env`.

---

## Embeddings & Vector Search (Phase 4 Implemented)

| Technology | Version | Purpose | Why Selected |
|-----------|---------|---------|-------------|
| torch (CPU wheel) | `2.10.0+cpu` | Local neural tensor runtime | CPU-only build (~114 MB vs ~2.5 GB CUDA); matches 16 GB RAM / Intel iGPU host |
| sentence-transformers | `6.3.0` | Generate code-unit embeddings | Local, free, compatible with transformers `5.x` and CPU inference |
| **BAAI/bge-small-en-v1.5** | Baseline | Code-unit embedding model (384-d) | Strong quality-to-size ratio (~120 MB), L2-normalized cosine vectors |
| ChromaDB | `1.5.9` | Persistent local vector database | Embedded Rust-backed `cp39-abi3` Windows/Linux wheel (no MSVC compile needed) |
| `langchain-chroma` | `1.2.0` | LangChain <-> ChromaDB bridge | Installed & integrated cleanly in Phase 5 |

> [!NOTE]
> **Phase 5.1 Measured Result:** `BAAI/bge-small-en-v1.5` achieved **`code_hit_at_1 = 0.60`**, **`code_hit_at_5 = 1.00`**, **`code_mrr_at_5 = 0.7700`**, **`file_hit_at_1 = 1.00`**, and **`44.9 ms`** average retrieval latency across all 10 FastAPI queries ([`docs/benchmarks/PHASE5_BENCHMARK_REPORT.md`](docs/benchmarks/PHASE5_BENCHMARK_REPORT.md)). Retained as active baseline model.

### Embedding Model Comparison

| Model | Size | Quality | RAM Usage | Status |
|-------|------|---------|-----------|--------|
| **bge-small-en-v1.5** | 120 MB | High | ~200 MB | ✅ Baseline |
| all-MiniLM-L6-v2 | 90 MB | Good | ~150 MB | ✅ Comparison candidate |
| bge-base-en-v1.5 | 400 MB | Higher | ~600 MB | ⚠️ If quality insufficient |

---

## Code Intelligence (Phase 3 Implemented)

| Technology | Version | Purpose |
|-----------|---------|---------|
| Deterministic extension map | stdlib (`os.path`) | Maps extensions for the 7 approved languages; skips unknown extensions safely |
| Centralized file filter | `file_filter.py` | Skips `.git`, `node_modules`, `venv`, `dist`, `build`, binary assets, and files >500 KB |
| `tree-sitter` | `0.25.2` | Core AST parsing engine (Windows prebuilt wheel, Python 3.11) |
| `tree-sitter-python` | `0.25.0` | Python grammar (functions, classes, methods, imports, docstrings) |
| `tree-sitter-javascript` | `0.25.0` | JavaScript grammar (functions, arrow fns, classes, methods, imports, JSDoc) |
| `tree-sitter-typescript` | `0.23.2` | TypeScript & TSX grammars |
| `tree-sitter-java` | `0.23.5` | Java grammar (classes, methods, constructors, imports, Javadoc) |
| `tree-sitter-go` | `0.25.0` | Go grammar (functions, receiver methods, structs/interfaces, imports, comments) |
| `tree-sitter-c` | `0.24.2` | C grammar (functions, structs, `#include`, doc comments) |
| `tree-sitter-cpp` | `0.23.4` | C++ grammar (classes/structs, inline & `Class::method` methods, functions, `#include`/`using`) |

Supported languages: **Python, JavaScript, TypeScript, Java, Go, C, C++**
Unsupported extensions & oversized/ignored files are safely skipped without crashing parsing.

---

## Frontend

| Technology | Version | Purpose |
|-----------|---------|---------|
| React | 18+ | UI framework |
| TypeScript | 5+ | Type safety |
| Vite | 5+ | Build tool |
| Tailwind CSS | 3+ | Utility-first styling |
| React Router v6 | `6.30.x` | Client-side routing and protected layouts |
| Axios | Latest | HTTP API client |
| TanStack Query | `5.x` | Session-scoped server state |
| Zustand | Latest | Client state management |
| React Flow (`@xyflow/react`) | `12.x` | Architecture and dependency graphs |
| Mermaid | `12.x` | Deferred diagram rendering with SVG sanitization |
| Prism.js | `1.30.x` | Code syntax highlighting |
| Lucide React | Latest | Icons |
| Motion (`motion/react`) | `15.x` | Workspace animation and reduced-motion support |

---

## Database

| Technology | Purpose | Notes |
|-----------|---------|-------|
| PostgreSQL **16** (Docker, pinned) | Application data | Pinned to `postgres:16-alpine` in docker-compose.yml |
| ChromaDB (embedded) | Vector embeddings | No separate server; runs in-process |

> [!IMPORTANT]
> PostgreSQL is pinned to version **16** (using the `postgres:16-alpine` Docker image tag).
> Never use `latest` for database images in any compose file — this prevents
> unexpected breaking upgrades across environments.
> Redis/Celery remain deferred per Phase 0 amendments (will be evaluated only if concurrent multi-worker queues become necessary in Phase 6+).

---

## Infrastructure & DevOps

| Technology | Purpose | Notes |
|-----------|---------|-------|
| Docker | Container runtime | Must be running before any service starts |
| Docker Compose | Multi-service orchestration | All images use pinned version tags |
| Nginx | Reverse proxy & static file serving | Configured in Phase 13 |
| GitHub Actions | CI/CD pipelines | Configured in Phase 14 |
| pytest | Python testing | Unit + integration tests |
| Vitest | Frontend unit testing | Vite-native test runner |
| Playwright | End-to-end testing | Full workflow automation |
| FastAPI BackgroundTasks | Lightweight async jobs | Used in Phase 1–5 (before Celery/Redis) |

> [!NOTE]
> **Redis and Celery are not in scope for Phases 1–5.**
> FastAPI's built-in `BackgroundTasks` handles async work during core development.
> Redis and Celery will be introduced only when concurrent indexing jobs demonstrably
> require a proper queue. That decision will be documented with evidence.

---

## Security Controls (GitHub Integration)

GitHub URL validation goes beyond simple string matching. The following checks are applied in order:

| Check | Method | What It Prevents |
|-------|--------|-----------------|
| Scheme whitelist | Reject anything not `https://` | `file://`, `ftp://`, JavaScript injection |
| Host whitelist | Accept `github.com` only | SSRF to arbitrary hosts |
| DNS resolution | Resolve the hostname, check the IP | DNS rebinding attacks |
| Private IP block | Reject RFC1918 / loopback / link-local ranges | Access to `localhost`, `10.x`, `172.16.x`, `192.168.x` |
| Redirect following | Follow redirects only to `github.com` | Open redirects to internal services |
| URL structure | Must match `/owner/repo` pattern | Malformed or traversal paths |
| Execution block | Repository code is **never executed** | Arbitrary code execution |

These checks are implemented in `backend/app/security/url_validator.py` using Python's `socket`, `ipaddress`, and `urllib.parse` standard library modules — no external dependencies.

---

## Performance & Memory Management (CPU-Only)

Since inference runs entirely on CPU, the following strategies are applied throughout:

| Strategy | Where Applied | Purpose |
|---------|--------------|---------|
| Sequential file processing | Code Intelligence (Phase 3) | Avoid loading entire repo into RAM |
| Embedding batch size = 32 | Embedding pipeline (Phase 4) | Balance throughput vs. memory |
| File size limit: 500 KB | File filtering | Skip large generated/binary files |
| File count limit: 5 000 | Repo ingestion | Prevent OOM on massive monorepos |
| Chunk size: 512 tokens max | Code chunking | Stay within embedding model limits |
| Chunk overlap: 50 tokens | Code chunking | Maintain context across boundaries |
| Top-K retrieval: 5 chunks | RAG context window | Fit within LLM context limit |
| Streaming LLM response | RAG output | Show progress instead of blank wait |
| All limits in `.env` | Configuration | No hard-coded values in code |

---

## Configuration Management

All sensitive and tunable settings use environment variables.

```env
# LLM
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5:3b
OLLAMA_TIMEOUT=120

# Embeddings
EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
EMBEDDING_BATCH_SIZE=32

# Retrieval
RAG_TOP_K=5
CHUNK_SIZE=512
CHUNK_OVERLAP=50

# Repository limits
MAX_FILE_SIZE_KB=500
MAX_REPO_FILES=5000

# Database
DATABASE_URL=postgresql+asyncpg://repomind:${POSTGRES_PASSWORD}@localhost:5432/repomind

# Security
SECRET_KEY=<generated-at-runtime>
GITHUB_TOKEN_ENCRYPTION_KEY=<generated-at-runtime>
```

No secrets in source code. `.gitignore` enforces this. `.env.example` documents every variable without values.
