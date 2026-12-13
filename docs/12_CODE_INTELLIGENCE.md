# RepoMind Technical Documentation – Module 12: Code Intelligence Engine (Phase 3)

> Document: `docs/12_CODE_INTELLIGENCE.md`  
> Phase: 3 – Code Intelligence Engine  
> Date: 2026-11-26  
> Scope Note: Phase 3 extracts AST code units and tracks deterministic SHA-256 hashes in PostgreSQL. Embeddings and ChromaDB indexing belong to Phase 4.

---

## 1. Architecture & Data Flow

```
Ingested Repository Files (REST blobs or Git fallback)
  │
  ▼
Centralized File Filter (`app/code_analysis/file_filter.py`)
  ├─ Skip ignored directories (.git, node_modules, venv, dist, build, __pycache__, etc.)
  ├─ Skip binary extensions & null-byte files
  ├─ Skip oversized files (> MAX_FILE_SIZE_KB * 1024 = 512,000 bytes / 500 KB)
  └─ Require non-None source content
  │
  ▼
Language Detection (`app/code_analysis/language_detector.py`)
  └─ Maps exact extensions to: python | javascript | typescript | java | go | c | cpp
  └─ Unsupported extensions (.md, .json, .txt, etc.) marked 'skipped' safely
  │
  ▼
Deterministic File Hash Tracking (`app/code_analysis/hasher.py`)
  └─ SHA-256 hex digest of UTF-8 file content (`content_hash`)
  └─ Unchanged hash + previously parsed -> REUSE existing `code_units` (skip re-parse)
  │
  ▼
Tree-sitter AST Parser (`app/code_analysis/parser.py`)
  └─ `tree-sitter==0.25.2` + compiled language grammars
  └─ Extracts functions, classes, methods, imports, docstrings
  └─ Exact UTF-8 byte-offset slicing & 1-based line numbers
  └─ Error-tolerant AST handling: malformed syntax does not crash repository ingestion
  │
  ▼
PostgreSQL Persistence (`code_units` & `repository_files`)
```

---

## 2. Supported Languages & Grammar Behavior

Installed and verified packages (`backend/requirements.txt`):
- `tree-sitter==0.25.2`
- `tree-sitter-python==0.25.0` (`.py`, `.pyw`)
- `tree-sitter-javascript==0.25.0` (`.js`, `.jsx`, `.mjs`, `.cjs`)
- `tree-sitter-typescript==0.23.2` (`.ts`, `.tsx` via separate TSX grammar, `.mts`, `.cts`)
- `tree-sitter-java==0.23.5` (`.java`)
- `tree-sitter-go==0.25.0` (`.go`)
- `tree-sitter-c==0.24.2` (`.c`, `.h`)
- `tree-sitter-cpp==0.23.4` (`.cpp`, `.cc`, `.cxx`, `.hpp`, `.hh`, `.hxx`)

### Extracted Code Units & Language-Specific Notes

| Language | `function` | `class` | `method` | `import` | `docstring` | Language Limitations |
|---|---|---|---|---|---|---|
| **Python** | Top-level / decorated `def` & `async def` | `class` (incl. decorated) | `def` / `async def` inside class body | `import ...`, `from ... import ...` | Module, class & function docstrings | Dynamically generated functions (`exec`, lambdas) are not extracted as named functions. |
| **JavaScript** | Named `function`, generators, variable-assigned arrow/fn expressions | `class` declaration (incl. `export`) | Class methods (`method_definition`) | ES `import ...` | Preceding `/** ... */` JSDoc comments | CommonJS `require()` expressions are statements rather than ES import nodes; anonymous inline callbacks are omitted. |
| **TypeScript / TSX** | Typed / exported functions & arrow functions | `class` / `abstract class` | Class methods | ES `import ...` | Preceding `/** ... */` JSDoc comments | Type aliases and interfaces without runtime bodies are not emitted as `class` units. |
| **Java** | Static methods inside classes (classified as `method`) | `class`, `interface`, `enum`, `record` | Methods & constructors | `import ...` | Preceding `/** ... */` Javadoc comments | Java has no top-level standalone functions; all methods carry `unit_type="method"` with `qualified_name`. |
| **Go** | Top-level `func Name(...)` | `type Name struct/interface` (in `metadata_json`) | Receiver methods `func (r *T) Name(...)` | Single & grouped `import` specs | Preceding contiguous comments | Go structs and interfaces map to `unit_type="class"` with `go_kind` metadata for uniform querying. |
| **C** | `function_definition` (incl. pointer return declarators) | Named `struct` definitions with body | — | `#include ...` | Preceding `/** ... */` or `///` comments | Header prototypes without function bodies are declarations rather than definitions; `#define` macros are omitted. |
| **C++** | Top-level `function_definition` | `class` and `struct` definitions | Inline class methods & out-of-class `Class::Method` | `#include ...`, `using ...` | Preceding `/** ... */` or `///` comments | Complex template specializations where C++ declarators are malformed follow Tree-sitter partial recovery. |

---

## 3. Centralized File Filtering (`app/code_analysis/file_filter.py`)

Rules are defined once and shared across REST ingestion, Git clone fallback, and Code Intelligence:
- **Ignored directory segments** (inspected on directory segments only — `parts[:-1]` for regular files, `parts` when `is_dir=True` or trailing `/`): `.git`, `.github`, `node_modules`, `venv`, `.venv`, `env`, `__pycache__`, `dist`, `build`, `.next`, `.nuxt`, `target`, `.idea`, `.vscode`, `.pytest_cache`, `.mypy_cache`. Regular files named `build`, `dist`, or `.git` located outside ignored directories are **not** falsely skipped.
- **Binary extensions**: Images (`.png`, `.jpg`, `.svg`, etc.), archives (`.zip`, `.tar`, `.gz`), binaries (`.exe`, `.dll`, `.so`, `.pyc`, `.class`, `.jar`), fonts, media, SQLite databases, and files containing `\x00` null bytes.
- **Size limit**: Configurable via `MAX_FILE_SIZE_KB` (default `500`, i.e., exact limit `512,000` bytes). Files strictly `<= 512,000` bytes are allowed; files `>= 512,001` bytes are skipped prior to AST memory allocation.

### Concurrency Coordination (`app/services/concurrency.py`)
- Both background ingestion (`ingest_repository_task`) and `POST /api/v1/repositories/{repo_id}/analyze` coordinate on a process-local per-repository `asyncio.Lock` plus DB status checks (`connected`, `fetching_tree`, `fetching_files`, `parsing`), returning **HTTP 409 Conflict** if an overlapping ingestion or analysis is active.
- **Limitation**: Coordination is process-local (`uvicorn --workers 1`); multi-worker scaling will require PostgreSQL advisory locks or Redis-backed coordination in later phases.

---

## 4. Database Schema & Migrations

Applied via Alembic migration [`0002_phase3_code_intel`](../backend/alembic/versions/0002_phase3_code_intelligence.py):

### `repository_files` Extensions
- `content_hash` (`VARCHAR(64)`, indexed)
- `language` (`VARCHAR(50)`, indexed)
- `parse_status` (`VARCHAR(50)`, default `'pending'`)
- `parse_error` (`TEXT`, nullable)
- `parsed_at` (`TIMESTAMPTZ`, nullable)
- `uq_repository_files_repo_path`: unique constraint on `(repository_id, path)`

### New Table: `code_units`
- Columns: `id` (`UUID` PK), `repository_id` (FK -> `repositories.id` CASCADE), `file_id` (FK -> `repository_files.id` CASCADE), `file_path`, `language`, `unit_type`, `name`, `qualified_name`, `start_line`, `end_line`, `source_text`, `docstring`, `file_hash`, `metadata_json`, `created_at`, `updated_at`.
- Composite indexes: `(repository_id, file_path)`, `(file_id, unit_type)`.

---

## 5. API Endpoints (Phase 3 Additions)

- `GET /api/v1/repositories/{repo_id}/analysis` — Returns parsed/skipped/error counts, language distribution, and code unit counts.
- `GET /api/v1/repositories/{repo_id}/code-units` — Query extracted code units with optional filters `language`, `unit_type`, `file_path`, `limit`, `offset`.
- `POST /api/v1/repositories/{repo_id}/analyze` — Re-run incremental Tree-sitter analysis (honors SHA-256 hash tracking unless `?force=true`).
