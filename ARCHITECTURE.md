# RepoMind – System Architecture

> Architecture reconciled through Phase 14 implementation · 19 December 2026. See [project status](PROJECT_STATUS.md) for verification and approval history.

---

> [!NOTE]
> **Implementation scope (Phases 0–14).** Repository ingestion, Tree-sitter analysis, PostgreSQL and ChromaDB storage, Ollama RAG, LangGraph agents, multi-repository comparison, dependency graphs, JWT ownership isolation, the routed React workspace, Phase 11 API rate limiting/hardening, Phase 12 QA/SSRF/E2E hardening, Phase 13 Docker Compose deployment, and Phase 14 CI workflows are implemented. Phase 6's final AST correction is documented in the [agent handoff](PHASE6_HANDOFF.md). Redis/Celery remain deferred. [API reference](docs/api/API_REFERENCE_AND_SECURITY.md) · [Frontend implementation](docs/PHASE10_IMPLEMENTATION_PLAN.md) · [Deployment readiness](docs/verification/FINAL_PRODUCTION_READINESS_REPORT.md)

---

## High-Level Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                        USER BROWSER                             │
│                   React + TypeScript + Vite                     │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTPS / REST API
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                      NGINX REVERSE PROXY                        │
│          Routes /api/* → Backend  |  /* → Frontend              │
└───────────┬────────────────────────────────────────────────────-┘
            │
            ▼
┌─────────────────────────────────────────────────────────────────┐
│               FASTAPI BACKEND  (Python 3.11)                    │
│                                                                 │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────────────┐ │
│  │  Auth & Lim. │  │  API Routes  │  │  Async Tasks & Locks  │ │
│  │  JWT/slowapi │  │  REST / SSE  │  │  BackgroundTasks (1w) │ │
│  └──────────────┘  └──────────────┘  └───────────────────────┘ │
│                                                                 │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │                    Service Layer                         │  │
│  │                                                          │  │
│  │  GitHub    │ Code        │ Embedding  │ RAG     │ Agent  │  │
│  │  Service   │ Intelligence│ Service    │ Engine  │ Orches │  │
│  │            │ Engine      │            │         │ trator │  │
│  └────────────┴─────────────┴────────────┴─────────┴────────┘  │
└─────────────────────────────────────────────────────────────────┘
            │                    │                    │
            ▼                    ▼                    ▼
┌───────────────┐   ┌────────────────────┐   ┌──────────────────┐
│  PostgreSQL   │   │     ChromaDB       │   │  Ollama Server   │
│  (Docker)     │   │  (Vector Store)    │   │  (Local LLM)     │
│               │   │                   │   │                  │
│ • Users       │   │ • Code Embeddings  │   │ • qwen2.5:3b     │
│ • Repos       │   │ • Semantic Search  │   │ • Inference      │
│ • Convos      │   │ • Per-repo filter  │   │ • No GPU needed  │
│ • Jobs        │   │                   │   │                  │
│ • Analysis    │   │                   │   │                  │
└───────────────┘   └────────────────────┘   └──────────────────┘
```

---

## Repository Ingestion Pipeline

```
GitHub URL Input
      │
      ▼
URL Validation & SSRF Prevention
      │
      ▼
GitHub API: Fetch Metadata (owner, name, description, branches)
      │
      ▼
File Tree Traversal (via GitHub API or git clone)
      │
      ▼
File Filtering
  ├── Skip: .git, node_modules, __pycache__, venv, dist, build
  ├── Skip: Binaries, images, videos, large files (>500 KB)
  ├── Skip: .env, secrets, credential files
  └── Keep: Source files by extension
      │
      ▼
Language Detection (by extension + content)
      │
      ▼
Code Parsing (per language)
  ├── Python  → python ast + tree-sitter
  ├── JS/TS   → tree-sitter-javascript/typescript
  ├── Java    → tree-sitter-java
  ├── Go      → tree-sitter-go
  ├── C/C++   → tree-sitter-c/cpp
  └── Others  → skipped safely without crashing parsing
      │
      ▼
Chunk Generation (functions, classes, file-level)
      │
      ▼
Embedding Generation (bge-small-en-v1.5)
      │
      ▼
ChromaDB Storage (with repo_id metadata)
      │
      ▼
Indexing Job Status → PostgreSQL
```

---

## RAG Pipeline

```
User Question
      │
      ▼
Query Preprocessing (clean, normalize)
      │
      ▼
Query Embedding (bge-small-en-v1.5)
      │
      ▼
ChromaDB Similarity Search
  └── Filter by: repo_id (user's selected repository)
  └── Top-K: 5–10 most relevant chunks
      │
      ▼
Context Construction (`ModelTokenCounter` token budget)
  ├── Code chunks with file paths + line numbers
  ├── Conversation history (last N turns)
  └── System prompt with instructions
      │
      ▼
Ollama LLM (qwen2.5:3b)
  └── Streamed response
      │
      ▼
Response Post-processing
  ├── Extract source citations
  ├── Format code blocks
  └── Add metadata
      │
      ▼
Frontend (streamed, with citations)
```

---

## AI Agent System (LangGraph — Phase 6)

Implemented in `backend/app/agents/` ([`docs/15_AI_AGENT_SYSTEM.md`](docs/15_AI_AGENT_SYSTEM.md)):

```
User Request
      │
      ▼
Agent Router (`router.py`: explicit / deterministic score / bounded LLM fallback)
  ├── "general question"       → Phase 5 `RagService` (`rag_bypass`, zero agent overhead)
  └── "repo_analysis" | "architecture" | "documentation" | "bug_analysis" | "security"
      │
      ▼
`gather_evidence` (`AgentToolkit`, strictly read-only PG + ChromaDB scoped to immutable `repo_id`)
  ├── `get_code_structure`, `list_files`, `search_code`, `get_file_content` (`<= max_tool_calls`)
      │
      ▼
`specialist` (sequential `<= 2` specialists, `ModelTokenCounter` budget + `num_predict`, `<= 1` `NEED_FILE:` cycle)
      │
      ▼
`aggregator` (`validate_citations()` over `prompt_visible_chunks` only -> `AgentRun` / `AgentStepLog` / `AgentSourceReference`)
```

---

## Database Entity Relationships

```
User
 ├── has many → Repository
 ├── has many → Conversation
 └── has many → Comparison

Repository
 ├── belongs to → User
 ├── has one   → IndexingJob
 ├── has many  → AnalysisResult
 └── has many  → Message (via Conversation)

Conversation
 ├── belongs to → User
 ├── belongs to → Repository (optional)
 └── has many  → Message

Message
 ├── belongs to → Conversation
 └── has many  → SourceReference

Comparison
 ├── belongs to → User
 ├── has many  → Repository (2+)
 └── has one   → ComparisonResult

IndexingJob
 └── belongs to → Repository

AnalysisResult
 └── belongs to → Repository
```

---

## Security Architecture (Strengthened)

| Layer | Control | Implementation |
|-------|---------|---------------|
| Authentication | JWT (access 30 min + refresh 7 days, `iss="repomind"`, `token_type` enforcement) *(Phase 9)* | `python-jose` + `get_current_user` (`HTTPBearer`) |
| Passwords | Direct salted `bcrypt` (`work_factor=12`, `8–72` UTF-8 byte bound, constant-time dummy compare, never stored plain) *(Phase 9)* | `bcrypt==5.0.0` (`app/security/auth.py`) |
| GitHub Tokens | Fernet symmetric encryption at rest | `cryptography` library |
| API Authorization | JWT Bearer verification + PostgreSQL `user_id` ownership check (`404` before `409` anti-enumeration) across all `/repositories`, `/chat`, `/agents`, `/comparisons`, `/dependency-graph`, and `/auth/me` endpoints; `(user_id, full_name)` scoped repo uniqueness *(Phase 9)* | `app/api/deps.py` + domain services (`docs/18_USER_MANAGEMENT_AND_AUTH.md`) |
| **SSRF Prevention** | Centralized 5-layer URL & 3xx redirect pipeline | Python stdlib (`socket`, `ipaddress`, `urllib.parse`) |
| **Checkout Traversal** | Symlink/junction rejection + `realpath` root containment | `os.lstat`, `st_reparse_tag`, `core.symlinks=false`, `O_NOFOLLOW` |
| **Repo Concurrency** | Atomic process-local per-repo `asyncio.Lock` acquisition (`acquire_repository_lock`) + DB status guard | Single-worker coordination (`workers=1`); HTTP 409 on conflict across ingestion, `/analyze`, `/embeddings`, and `DELETE` |
| **Code Intelligence (Phase 3)** | AST parsing (`function`, `class`, `method`, `import`, `docstring`) + SHA-256 `file_hash` | `tree-sitter==0.25.2`, `CodeUnit` PostgreSQL table |
| **Embeddings & Vector Store (Phase 4)** | Lazy CPU `SentenceTransformer` (`BAAI/bge-small-en-v1.5`, 384-d) + persistent per-repo ChromaDB collections + incremental `embedded_hash` reconciliation & durable two-phase deletion (`deleting` / `delete_failed`) | `sentence-transformers==6.3.0`, `chromadb==1.5.9`, migrations `0003_phase4_embeddings` + `0004_phase4_deletion_recovery` |
| **Vector Store Safety** | UUID-derived collection naming + sanitized scalar metadata (no secrets/tokens) | `build_collection_name`, `CHROMA_COLLECTION_PREFIX` regex guard |
| **RAG Grounding & Prompt Isolation (Phase 5 / 5.1)** | Strips bidi/zero-width Unicode, iteratively redacts `<developer>`/`<system>`/nested tags & ChatML control tokens inside bodies + sanitizes/encodes source headers (`sanitize_untrusted_metadata`, `sanitize_fence_language`) inside 4-backtick `<code_context>` fences + sandwich reminder, persists prompt-visible-only citations across REST & SSE (`0006_phase5_1_provenance`), abstains deterministically on empty evidence, and enforces conservative `ModelTokenCounter` (`qwen2_aligned_estimate` / `conservative_fallback_estimate` with safety buffers inside `OLLAMA_NUM_CTX`) | `langchain-core==1.9.2`, `langchain-ollama==1.2.0`, `Qwen2Tokenizer` (estimate), migrations `0005` + `0006` |
| **Agent Orchestration & Read-Only Tools (Phase 6)** | Bounded `langgraph==1.3.2` `StateGraph` (`max_steps=6`, `1` node invocation = `1` logical step, `max_tool_calls=4`, `num_predict=768`, complete-run `agent_timeout_seconds=240`, `agent_max_concurrent_runs=8`), shared app-wide `OLLAMA_MAX_CONCURRENT_INFERENCES=1` semaphore across Agents & RAG, immutable server `repo_id` PostgreSQL/ChromaDB toolkit (`0` host OS/shell access + `_ensure_repo_active`), per-repo read leases + `FOR UPDATE` repo deletion conflict guard (`HTTP 409`), per-specialist citation provenance (`agent_name`), PostgreSQL `ck_agent_runs_grounding_invariant` + `normalize_agent_grounding(...)`, claim-to-evidence A4 defect downgrading, SSE cancel drain + `FOR UPDATE` single-winner terminal locks, `HTTP 409` active-run delete guard, public error redaction (`sanitize_public_error`), `U+061C` + bidi/delimiter sanitization (`app/agents/sanitizer.py`), safe `NEED_FILE:` path validation rejecting `..`/drive letters, deterministic zero-evidence abstention (`0` LLM calls), and startup crash recovery | `langgraph==1.3.2`, migrations `0007_phase6_agent_execution` + `0008_phase6_audit_remediation` + `0009_phase6_final_remediation` (`agent_runs`, `agent_step_logs`, `agent_source_references`) |
| **Multi-Repository Comparison (Phase 7)** | Distinct-repo check, `acquire_dual_repository_read_leases`, `HTTP 409` repository deletion guard for active `running` comparisons, `ON DELETE SET NULL` repository FK snapshot retention (`repository_a_full_name`, `repository_b_full_name`, `comparison_source_references`), shared `agent_max_concurrent_runs=8` admission cap and `OLLAMA_MAX_CONCURRENT_INFERENCES=1` semaphore, 50/50 balanced token budgeting (`ModelTokenCounter`), `_escape_comparison_delimiters` (incl. `U+061C` & comparison tags) + 4-backtick fences, side-namespaced `[A:path:start-end]` / `[B:path:start-end]` citations, two-sided `grounded` requirement enforced with `ck_comparisons_grounding_invariant`, startup recovery + bounded shutdown drain | Migration `0010_phase7_comparison` (`comparisons`, `comparison_source_references`), `app/comparison/`, `ComparisonService`, `ComparisonPanel.tsx` |
| **Architecture & Dependency Graph (Phase 8)** | Zero code execution/importing; PostgreSQL `RepositoryFile` + Phase 3 `CodeUnit` (`import`) queries scoped to single `repo_id` under `acquire_repository_read` lease (`409` while busy/deleting); strict repo-root containment rejecting traversal (`..`), drive letters, leading `/`, null/control bytes; iterative Tarjan cycle detection; bounded node/edge/character limits; separate Mermaid generator (`N0`/`N1` opaque IDs + sanitized labels) + strict Mermaid client config (`securityLevel: 'strict'`, `htmlLabels: false`, XML SVG sanitizer stripping `<script>`/`<foreignObject>`/`on*`/`javascript:`) | `app/architecture/`, `DependencyGraphService`, `architecture.py` (`/repositories/{id}/dependency-graph`), `DependencyGraphPanel.tsx`, `MermaidDiagramView.tsx`, `mermaidSanitizer.ts` |
| Input Validation | Pydantic v2 models on all inputs | FastAPI native |
| Repository Code | **Never executed** — treated as plain text | Architecture enforcement |
| Rate Limiting & Proxy Trust *(Phase 11)* | `slowapi==0.1.9` + `limits==5.8.0` moving-window limiter serialized via `asyncio.Lock` across auth (`register`, IP+SHA256-email `login`, `refresh`), public health, and user-scoped read/write quotas (`429` + `Retry-After` + `X-RateLimit-*` via `RateLimitHeaderMiddleware` including SSE streams); `X-Forwarded-For` ignored unless direct peer is in `RATE_LIMIT_TRUSTED_PROXIES` and `RATE_LIMIT_TRUST_PROXY_HEADERS=true` | `app/security/rate_limit.py`, `app/main.py` (`--workers 1`) |
| Error & Operational Exposure *(Phase 11)* | Uniform `ErrorResponse` (`detail` + `error_code`), `422` validation `input` scrubbing (no credential echo), sanitized `500` JSON, public `/health` detail/config redaction + authenticated `/health/details`, and production OpenAPI/Swagger/ReDoc gating (`EXPOSE_API_DOCS`) | `app/schemas/error.py`, `app/api/v1/endpoints/health.py`, `app/main.py` |
| CORS | Browser Same-Origin Policy header control ONLY *(NOT auth or access control)* | FastAPI `CORSMiddleware` |
| Secrets | Environment variables only | `.gitignore` enforced |

### SSRF Prevention Pipeline (5+ Layers, Centralized)

```python
# Implemented in app/security/url_validator.py and enforced on URLs & HTTP 3xx redirects

1. SCHEME CHECK      → reject anything not https:// (both initial URL & redirects)
2. HOST WHITELIST    → github.com / www.github.com for repo URLs; approved GitHub CDN/API hosts for redirects
3. URL STRUCTURE     → regex /owner/repo check; rejects embedded credentials, custom ports, traversal, backslashes
4. DNS RESOLUTION    → resolve hostname to IP(s)
5. PRIVATE IP BLOCK  → reject if any IP (IPv4, IPv6, or ::ffff: mapped IPv6) is:
                         - 127.x.x.x  (loopback)
                         - 10.x.x.x / 172.16-31.x.x / 192.168.x.x (RFC1918)
                         - 169.254.x.x (cloud metadata / link-local)
                         - ::1 / fe80::/10 / fc00::/7 / zone-IDs
```

Redirect handling: HTTP 3xx redirects are intercepted by `GitHubClient._validate_redirect` using `validate_redirect_url()`. Non-HTTPS, disallowed hosts, embedded credentials, custom ports, and private IPs are blocked immediately. Git clone fallback uses `-c http.followRedirects=false` and passes auth via ephemeral `GIT_CONFIG_GLOBAL`.

---

## Deployment Architecture

```
Production (Private Single-Host / VM + TLS Reverse Proxy):
┌──────────────────────────────────────────────────────┐
│  Host / VM (Single Backend Worker: --workers 1)      │
│                                                      │
│  ┌────────┐  ┌─────────┐  ┌────────┐  ┌──────────┐  │
│  │ Nginx  │  │ FastAPI │  │Postgres│  │  Ollama  │  │
│  │ :80    │  │ :8000   │  │ :5432  │  │ (private │  │
│  │ :443   │  │ (127.1) │  │ (data) │  │  network)│  │
│  └────────┘  └─────────┘  └────────┘  └──────────┘  │
│                   │                                  │
│              ┌─────────────────────────┐             │
│              │ ChromaDB + HF Cache     │             │
│              │ (named persistent vols) │             │
│              └─────────────────────────┘             │
└──────────────────────────────────────────────────────┘
```

> ⚠️ **Important**: Ollama requires CPU inference on this machine (no NVIDIA GPU).
> Expect ~10–30 second LLM response times with qwen2.5:3b.
> This is acceptable for a development/demo environment.
