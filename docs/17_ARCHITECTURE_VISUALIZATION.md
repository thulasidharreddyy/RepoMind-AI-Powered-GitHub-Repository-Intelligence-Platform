# RepoMind Technical Documentation – Module 17: Architecture & Dependency Visualization (Phase 8)

> Document: `docs/17_ARCHITECTURE_VISUALIZATION.md`  
> Phase 8 — Architecture & Dependency Visualization. **Completed with documented non-blocking limitations.** [Current status](../PROJECT_STATUS.md)
> Database Migrations: **None required** *(reuses Phase 1–3 `repositories`, `repository_files`, and `code_units` tables)*  
> Frontend Libraries: `@xyflow/react==12.12.1` (existing), `mermaid@^12.4.1` (added)

---

## 1. Architecture Overview

Phase 8 builds repository-scoped directed import/dependency graphs and sanitized Mermaid architecture flowcharts without executing repository code or adding redundant database tables:

1. **Read-Only Extraction (`backend/app/architecture/import_extractor.py`)**
   - Queries stored Phase 3 `CodeUnit` rows (`unit_type == "import"`) and `RepositoryFile` metadata (`path`, `language`, `parse_status`, optional `go.mod` manifest content) scoped strictly to `repo_id`.
   - Parses Python import statements safely using the existing Tree-sitter Python grammar (`app.code_analysis.parser._get_parser("python")`) to support multi-target imports (`import os, sys`) and relative submodule imports (`from . import a, b`).
   - Resolves internal relative/absolute imports strictly within the indexed file set of the same repository. Relative `..` traversals or unsafe paths (`../` escaping repo root, leading `/`, Windows drive prefixes, null/control bytes) never leave the repository and are represented safely as `unresolved_import` / `unresolved_module`.
   - Zero analyzed code is executed or imported.

2. **Directed Graph Construction (`backend/app/architecture/graph_builder.py`)**
   - Produces stable node IDs (`file:<repo_relative_path>`, `external_module` as `module:<lang>:<name>`, `unresolved_module` as `unresolved:<lang>:<name>`) and deduplicated edge IDs (`edge:<source>-><target>:<relationship_type>`).
   - Repeated imports between the same source and target coalesce into one edge with aggregated `import_count`, `line_numbers`, `specifiers`, and `symbols`.
   - Detects circular dependencies via **iterative Tarjan strongly connected components** (`_iterative_tarjan_cycles`), handling arbitrary cycles without recursion limits and tagging `in_cycle` / `is_cyclic` metadata.
   - Supports bounded display (`max_nodes`, `max_edges`) and filtering (`include_external`, `language`, `path_prefix`).

3. **Separate Mermaid Generator (`backend/app/architecture/mermaid_generator.py`)**
   - Consumes constructed `DependencyGraphData` cleanly separated from DB extraction.
   - Emits `flowchart LR` using opaque sequential identifiers (`N0`, `N1`, ...) and stripped/sanitized node labels (`sanitize_mermaid_label`) free of HTML/XSS/directive breakouts and Unicode bidi/control characters.
   - Caps node count (`50`), edge count (`100`), and characters (`12,000`) by default with explicit `mermaid_truncated` / `mermaid_warning` indicators.

4. **Frontend UI (`frontend/src/components/DependencyGraphPanel.tsx` & `MermaidDiagramView.tsx`)**
   - Interactive React Flow (`@xyflow/react`) canvas with pan, zoom, controls, minimap, deterministic cycle-safe BFS/grid layout, and split/graph/mermaid view switcher.
   - Selecting any node opens its details, cycle badge, incoming dependents, and outgoing dependencies with clickable navigation and **"Back to Repository"** linkage to `RepositoryManager`.
   - `MermaidDiagramView` configures Mermaid with `securityLevel: 'strict'` and `htmlLabels: false`, runs an XML DOM SVG sanitizer (`frontend/src/utils/mermaidSanitizer.ts`) stripping `<script>`, `<foreignObject>`, `<iframe>`, `on*` handlers, and `javascript:`/`data:text/html` URIs, and falls back gracefully to plain-text source preview on invalid/oversized diagrams.

---

## 2. API Endpoint Reference

### `GET /api/v1/repositories/{repo_id}/dependency-graph`

Mounted in [`backend/app/api/v1/router.py`](../backend/app/api/v1/router.py) via [`backend/app/api/v1/endpoints/architecture.py`](../backend/app/api/v1/endpoints/architecture.py) and [`backend/app/services/dependency_graph_service.py`](../backend/app/services/dependency_graph_service.py).

- **Concurrency & Access Protection:** Acquires a repository read lease (`acquire_repository_read(repo_id)`) so graph generation coordinates with ingestion, `/analyze`, embedding sync, and deletion (`HTTP 409` while busy/deleting).
- **Path & Parameter Query Arguments:**
  - `include_external` (`bool`, default `true`): include `external_module` nodes/edges.
  - `language` (`str | null`, optional): filter by one of `c`, `cpp`, `go`, `java`, `javascript`, `python`, `typescript`.
  - `path_prefix` (`str | null`, optional): repository-relative folder/file prefix filter (escapes/`..`/drive letters return `HTTP 400`).
  - `max_nodes` (`int`, default `150`, bounds `10..500`).
  - `max_edges` (`int`, default `400`, bounds `10..2000`).
- **Response (`RepositoryDependencyGraphResponse`, [`backend/app/schemas/architecture.py`](../backend/app/schemas/architecture.py)):**
  - `200 OK`: `{ repository_id, full_name, status, default_branch, supported_languages, limitations, nodes, edges, stats, mermaid_diagram, mermaid_truncated, mermaid_warning, empty_reason }`
  - `400 Bad Request`: invalid `path_prefix` traversal/prefix or unsupported `language` filter.
  - `404 Not Found`: repository UUID does not exist.
  - `409 Conflict`: repository is locked or currently ingesting/parsing/deleting (`deleting` / `delete_failed`).
  - `422 Unprocessable Entity`: malformed UUID or out-of-range query bounds.

---

## 3. Supported Languages & Known Extraction Scope

Import resolution uses stored Phase 3 Tree-sitter `import` units across the **7 approved languages** (`c`, `cpp`, `go`, `java`, `javascript`, `python`, `typescript`):

- **Python:** `import ...` and `from ... import ...`, including relative imports (`.`, `..`), multi-submodule imports (`from . import a, b`), and package root prefix resolution.
- **JavaScript / TypeScript / TSX:** Static ES `import` statements (`./`, `../`, `@/...`, ESM `.js` -> `.ts`/`.tsx` mapping, `/index.*` resolution, and external bare specifiers). CommonJS `require()`, dynamic `import()`, and bare re-exports without `import` declarations are not emitted as Phase 3 import `CodeUnit`s.
- **Go:** Single and grouped `import` specs matched against repository `go.mod` module prefix when available.
- **Java:** `import` / `import static` / package wildcard statements matched against indexed `.java` class suffixes.
- **C / C++:** Quoted local `#include "..."` headers resolved relative to source directory and common `include/` / `src/` paths, plus angled `#include <...>` external/system headers (`using` namespace declarations excluded).
