# Phase 5 / 5.1 Benchmark Report – Code-Level Retrieval Quality & Local LLM Evaluation

> **Report Date:** `2026-12-07` (`2026-12-07T15:40:06.481036+00:00` / `21:18:16+05:30` Post-Remediation Live Run)  
> **Target Repository:** `fastapi/fastapi` (commit `0124309` / `0124309edd2a59c8413716739e267c4f4e6e2d14`, core `fastapi/` package: `54` Python files, `1,202` Tree-sitter AST `CodeUnit`s)  
> **Hardware / Runtime:** Windows 11 (`win32`), Python `3.11.0`, `16 GB` RAM, CPU-only PyTorch (`2.10.0+cpu`), Ollama `0.40.21`  
> **Raw Telemetry JSON:** [`phase5_fastapi_benchmark_results.json`](phase5_fastapi_benchmark_results.json)  
> **Reproducible Script:** [`backend/scripts/benchmark_phase5.py`](../../backend/scripts/benchmark_phase5.py)

---

## 1. Executive Summary & Model Decisions

| Component | Model Evaluated | Code-Level Metric | File-Level Baseline | Decision |
|---|---|---|---|---|
| **Embedding Model** | `BAAI/bge-small-en-v1.5` (`384-d`, CPU) | **`code_hit_at_1 = 0.60`** (`6/10`), **`code_hit_at_5 = 1.00`** (`10/10`), **`code_mrr_at_5 = 0.7700`**, **`code_precision_at_5 = 0.48`**, **Avg Retrieval = `44.9 ms`** | `file_hit_at_1 = 1.00`, `file_hit_at_5 = 1.00`, `file_mrr_at_5 = 1.000` | ✅ **KEEP Baseline** (transparently tracks docstring-vs-impl rank gap without inflating metrics) |
| **Local LLM** | `qwen2.5:3b` (`1.9 GB`, `num_ctx=4096`, `temperature=0.1`) | **`answer_cites_relevant_code_rate = 0.90`** (`9/10`), **`exact_citations = 23/23` (`100.0%`, `0` rejected)**, **`NO_EVIDENCE_SCENARIO` = PASSED (`llm_call_count=0`, `persisted_messages_delta=0`)**, **Avg Generation = `36.25 s`** (`13.43 s` – `62.88 s` total) | `grounded_expected_file_citation_rate = 1.00` (`10/10`) | ✅ **KEEP Primary Candidate** (fits 16 GB RAM CPU budget well inside `120 s` timeout) |

### Why Code-Level vs. File-Level Evaluation Matters (Phase 5.1)
Prior Phase 5 benchmarking rewarded any chunk sharing an expected file path. Phase 5.1 evaluates each retrieved `CodeUnit` using explicit `(expected_paths, expected_symbols, expected_line_ranges, expected_code_tokens)` criteria (`evaluate_retrieved_source()`), exposing four concrete retrieval/truncation realities that file-path scoring hid:
1. **Q2 (`Depends` caching)**: Rank #1 (`fastapi/dependencies/models.py:104-125`, `_uses_scopes`) belongs to the right file (`file_hit_at_1 = True`) but inspects OAuth2 scopes rather than request caching (`code_level_match = False`). Actual caching implementations (`Depends` `use_cache` at Rank #2 and `_get_cache_key` at Rank #3) recover `code_hit_at_5 = True` (`MRR = 0.50`).
2. **Q6 (`BackgroundTasks`) & Q8 (`jsonable_encoder`)**: Isolated AST `docstring` chunks ranked #1 above the underlying `class`/`function` bodies (Ranks #2–#3), yielding `code_hit_at_1 = False` while `code_hit_at_5 = True` (`MRR = 0.50`).
3. **Q9 (`Query`/`Path`/`Body`)**: Rank #1 was the 4-line `ParamTypes` enum (`irrelevant_symbol_in_expected_file`), Rank #3 `Path` lost its trailing `return params.Path(...)` body line under middle truncation, and Rank #5 `Body` satisfied full code-token verification (`code_hit_at_5 = True`, `MRR = 0.20`, `answer_cites_relevant_code = False`).

---

## 2. Phase 5 vs. Phase 5.1 Benchmark Comparison

| Metric | Phase 5 Benchmark (File-Path Basis Only) | Phase 5.1 Post-Remediation Live Benchmark (`2026-12-07T15:40:06Z`) |
|---|---|---|
| **File-Level Retrieval (`Hit@1 / Hit@5 / MRR@5`)** | `1.00` / `1.00` / `1.000` | **`1.00` / `1.00` / `1.000`** |
| **Code-Level Retrieval (`code_hit@1 / code_hit@5 / code_mrr`)** | Not measured (masked by file path) | **`0.60` / `1.00` / `0.7700`** |
| **Code Precision@5 (`relevant / total slots`)** | Not measured | **`0.48` (`24 / 50`)** |
| **Answer Cites Relevant Code Rate** | Not measured | **`0.90` (`9 / 10`)** |
| **Exact Citation Validation Accuracy** | `96.43%` (`27 / 28`, all retrieved chunks allowed) | **`100.0%` (`23 / 23`, prompt-visible chunks only, `0` rejected)** |
| **Avg Retrieval Latency / Avg Generation Latency** | `42.6 ms` / `23,258.6 ms` | **`44.9 ms` / `36,245.1 ms`** (`0` timeouts) |
| **Deterministic No-Evidence Check** | Ad-hoc doc/script mismatch | **Aligned & Verified** (`language="rust"`, `llm_call_count=0`, `persisted_messages_delta=0`) |

---

## 3. Live 10-Question FastAPI Code-Level Results

- **Indexing & Storage Overhead (`fastapi/fastapi` @ `0124309`)**:
  - Sparse git clone (`fastapi/` only): `4.16 s`
  - Phase 3 Tree-sitter AST parse (`54` `.py` files -> `1,202` `CodeUnit`s): `0.51 s` (`0` errors)
  - Phase 4 CPU embedding sync (`1,202` units via `BAAI/bge-small-en-v1.5`, batch `32`): `116.15 s` (`1,202` vectors)

| # | Question | File H@1 | Code H@1 | Code H@5 | Code RR | Rel@5 | Cited Rel? | Val / Rej Cites | Ret (ms) | Gen (ms) | Prompt / Out Tok | Top Retrieved Source |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **1 (Gate)** | *How does FastAPI handle dependency injection?* | ✅ | ✅ | ✅ | `1.00` | `5/5` | ✅ | `5` / `0` | `48` | `50,380` | `2,205` / `589` | `fastapi/param_functions.py:2391-2514` (`Depends`) |
| **2** | *How does Depends cache dependency results within a request?* | ✅ | ❌ | ✅ | `0.50` | `2/5` | ✅ | `5` / `0` | `31` | `43,463` | `1,734` / `523` | `fastapi/dependencies/models.py:104-125` (`_uses_scopes` — irrelevant Rank 1) |
| **3** | *How does APIRoute handle and wrap endpoint route handlers?* | ✅ | ✅ | ✅ | `1.00` | `2/5` | ✅ | `2` / `0` | `54` | `25,582` | `1,407` / `274` | `fastapi/routing.py:1323-1348` (`APIRoute.get_route_handler`) |
| **4** | *How does FastAPI define HTTPException and request validation errors?* | ✅ | ✅ | ✅ | `1.00` | `5/5` | ✅ | `3` / `0` | `54` | `17,950` | `1,299` / `160` | `fastapi/exceptions.py:18-43` (`HTTPException`) |
| **5** | *How does OAuth2PasswordBearer extract bearer tokens from incoming requests?* | ✅ | ✅ | ✅ | `1.00` | `3/5` | ✅ | `1` / `0` | `40` | `30,856` | `1,918` / `248` | `fastapi/security/oauth2.py:442-534` (`OAuth2PasswordBearer.__init__`) |
| **6** | *How does BackgroundTasks schedule background work after returning a response?* | ✅ | ❌ | ✅ | `0.50` | `2/5` | ✅ | `1` / `0` | `45` | `36,164` | `1,452` / `453` | `fastapi/background.py:56-61` (`BackgroundTasks.add_task` docstring at Rank 1) |
| **7** | *How is CORSMiddleware exposed and structured in FastAPI?* | ✅ | ✅ | ✅ | `1.00` | `1/5` | ✅ | `1` / `0` | `53` | `13,359` | `1,089` / `114` | `fastapi/middleware/cors.py:1-1` (`starlette.middleware.cors`) |
| **8** | *How does jsonable_encoder convert Python objects into JSON-compatible types?* | ✅ | ❌ | ✅ | `0.50` | `1/5` | ✅ | `1` / `0` | `39` | `27,750` | `1,411` / `309` | `fastapi/encoders.py:219-230` (`jsonable_encoder` docstring at Rank 1) |
| **9** | *How are Query, Path, and Body parameter markers implemented?* | ✅ | ❌ | ✅ | `0.20` | `1/5` | ❌ | `3` / `0` | `41` | `54,144` | `1,934` / `639` | `fastapi/params.py:21-25` (`ParamTypes` enum at Rank 1) |
| **10** | *How does the FastAPI application class initialize middleware, routers, and exception handlers?* | ✅ | ✅ | ✅ | `1.00` | `2/5` | ✅ | `1` / `0` | `44` | `62,803` | `1,894` / `783` | `fastapi/applications.py:1061-1113` (`FastAPI.build_middleware_stack`) |
| **Aggregate** | **10 / 10 Questions** | **`1.00`** | **`0.60`** | **`1.00`** | **`0.7700`** | **`48%`** | **`0.90`** | **`23` / `0` (`100%`)** | **`44.9 ms`** | **`36,245.1 ms`** | — | — |

---

## 4. Aligned Deterministic No-Evidence Scenario (`NO_EVIDENCE_SCENARIO`)

Script ([`benchmark_phase5.py`](../../backend/scripts/benchmark_phase5.py)), JSON ([`phase5_fastapi_benchmark_results.json`](phase5_fastapi_benchmark_results.json)), and this report share the exact same live scenario:

- **Query:** `"Explain how Rust borrow checker lifetimes are configured here."`
- **Filters:** `{"language": "rust", "unit_type": null, "min_similarity": null}`
- **Expected Behavior:** The indexed `fastapi/fastapi` repository contains Python source files only (`0` Rust `CodeUnit`s). Retrieval returns `0` chunks, forcing deterministic abstention without invoking Ollama or persisting any messages to PostgreSQL.
- **Measured Live Output (`no_evidence_check`):**
  - `grounded`: **`false`**
  - `abstained`: **`true`**
  - `llm_called`: **`false`** (`llm_call_count = 0`)
  - `message_id`: **`null`**
  - `model_name`: **`null`**
  - `sources_count`: **`0`**
  - `persisted_messages_before` / `persisted_messages_after` / `persisted_messages_delta`: **`20` / `20` / `0`**
  - `answer`: `"No relevant code evidence was found in the indexed repository snippets matching your query and filters. No answer was generated."`

---

## 5. Documented Limitations & Operational Notes

1. **Docstring vs. Implementation Ranking**: Because standalone docstrings sometimes score slightly higher cosine similarity than parent functions (`Q6`, `Q8`), `code_hit_at_1` (`0.60`) reveals real ranking headwinds compared to `file_hit_at_1` (`1.00`), though `code_hit_at_5` reaches `1.00`.
2. **CPU Inference Latency**: On 16 GB RAM CPU-only execution, `qwen2.5:3b` (`num_ctx=4096`) averaged **`36.25 s`** generation (`13.43 s`–`62.88 s` total latency, `0` timeouts).
3. **Model Fallback Path**: `OLLAMA_MODEL` and `EMBEDDING_MODEL` remain configurable in `.env` without code edits.
