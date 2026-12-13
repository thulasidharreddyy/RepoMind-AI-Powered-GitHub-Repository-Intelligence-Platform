"""
RepoMind Phase 5.1 – Real FastAPI Benchmark Runner & Code-Level Evaluator
========================================================================
Evaluates:
  1. Code-level retrieval relevance (`code_hit_at_1`, `code_hit_at_5`, `code_mrr_at_5`,
     `code_precision_at_5`) using symbol, line-span, and implementation-token ground truth
     explicitly separated from file-level-only metrics (`file_hit_at_1`, `file_hit_at_5`,
     `file_mrr_at_5`) so irrelevant chunks from matching files do not inflate scores.
  2. Live local LLM (`qwen2.5:3b` via Ollama) grounded answer quality, exact prompt-only
     citation validation accuracy, token counts, and CPU latency.
  3. Deterministic live no-evidence scenario (`NO_EVIDENCE_SCENARIO`) verifying 0 LLM calls,
     `grounded=False`, `abstained=True`, `message_id=None`, `sources=[]`, and 0 DB writes.

Isolation Guarantee:
  - Uses `repomind_test` PostgreSQL (`TEST_DATABASE_URL`) and temporary ChromaDB storage only;
    cleans up all benchmark DB rows, temp clones, and vector stores on exit.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import require_test_database_url, settings
from app.embeddings.embedding_service import EmbeddingService
from app.models.conversation import Conversation, Message
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.rag_service import RagService
from app.vector_store.chroma_store import ChromaVectorStore


@dataclass(frozen=True)
class BenchmarkQuestion:
    id: int
    question: str
    expected_path_prefixes: Tuple[str, ...]
    expected_symbols: Tuple[str, ...]
    expected_line_ranges: Tuple[Tuple[str, int, int], ...]
    expected_code_tokens: Tuple[str, ...]
    expected_keywords: Tuple[str, ...]
    expected_evidence_explanation: str
    allow_import_units: bool = False
    is_gate: bool = False


# Canonical single source of truth shared between script, JSON telemetry, and benchmark report
NO_EVIDENCE_SCENARIO: Dict[str, Any] = {
    "query": "Explain how Rust borrow checker lifetimes are configured here.",
    "filters": {"language": "rust", "unit_type": None, "min_similarity": None},
    "expected_behavior": (
        "Target FastAPI snapshot indexes Python source files only (0 Rust CodeUnits). "
        "Retrieval returns 0 chunks, triggering deterministic abstention without invoking Ollama "
        "(llm_call_count=0), returning grounded=false, abstained=true, message_id=null, "
        "model_name=null, sources=[], and persisting 0 rows to PostgreSQL."
    ),
}


FASTAPI_QUESTIONS: List[BenchmarkQuestion] = [
    BenchmarkQuestion(
        id=1,
        question="How does FastAPI handle dependency injection?",
        expected_path_prefixes=(
            "fastapi/param_functions.py",
            "fastapi/dependencies/utils.py",
            "fastapi/dependencies/models.py",
            "fastapi/routing.py",
        ),
        expected_symbols=(
            "Depends",
            "Security",
            "solve_dependencies",
            "_solve_generator",
            "Dependant",
            "get_dependant",
            "_FrontendRouteGroup._solve_dependencies",
        ),
        expected_line_ranges=(
            ("fastapi/param_functions.py", 2380, 2620),
            ("fastapi/dependencies/utils.py", 620, 840),
            ("fastapi/dependencies/models.py", 1, 150),
            ("fastapi/routing.py", 2360, 2430),
        ),
        expected_code_tokens=(
            "solve_dependencies",
            "Dependant",
            "Depends",
            "AsyncExitStack",
            "dependency",
        ),
        expected_keywords=("solve_dependencies", "Depends", "Dependant"),
        expected_evidence_explanation=(
            "Dependency injection is declared via Depends/Security factories returning params.Depends, "
            "represented by Dependant graphs, and executed per request inside solve_dependencies / _solve_generator."
        ),
        is_gate=True,
    ),
    BenchmarkQuestion(
        id=2,
        question="How does Depends cache dependency results within a request?",
        expected_path_prefixes=(
            "fastapi/params.py",
            "fastapi/param_functions.py",
            "fastapi/dependencies/models.py",
            "fastapi/dependencies/utils.py",
        ),
        expected_symbols=(
            "Depends",
            "Dependant",
            "_get_cache_key",
            "solve_dependencies",
            "SolvedDependency",
        ),
        expected_line_ranges=(
            ("fastapi/params.py", 785, 830),
            ("fastapi/param_functions.py", 2380, 2525),
            ("fastapi/dependencies/models.py", 75, 103),
            ("fastapi/dependencies/utils.py", 660, 840),
        ),
        expected_code_tokens=("use_cache", "dependency_cache", "cache_key", "_get_cache_key"),
        expected_keywords=("use_cache", "dependency_cache", "cache_key"),
        expected_evidence_explanation=(
            "Depends sets use_cache=True by default, Dependant._get_cache_key/cache_key keys callables + security "
            "scopes, and solve_dependencies reads/writes per-request dependency_cache. Unrelated scope checks "
            "such as _uses_scopes do not satisfy dependency result caching."
        ),
    ),
    BenchmarkQuestion(
        id=3,
        question="How does APIRoute handle and wrap endpoint route handlers?",
        expected_path_prefixes=("fastapi/routing.py",),
        expected_symbols=(
            "APIRoute",
            "APIRoute.get_route_handler",
            "APIRoute.handle",
            "get_request_handler",
        ),
        expected_line_ranges=(("fastapi/routing.py", 350, 1420),),
        expected_code_tokens=("get_request_handler", "get_route_handler", "dependant", "effective_route"),
        expected_keywords=("APIRoute", "get_route_handler", "get_request_handler"),
        expected_evidence_explanation=(
            "APIRoute.get_route_handler constructs the ASGI app via get_request_handler wrapping validation and "
            "dependencies, while APIRoute.handle dispatches requests to the active route handler."
        ),
    ),
    BenchmarkQuestion(
        id=4,
        question="How does FastAPI define HTTPException and request validation errors?",
        expected_path_prefixes=("fastapi/exceptions.py", "fastapi/exception_handlers.py"),
        expected_symbols=(
            "HTTPException",
            "RequestValidationError",
            "http_exception_handler",
            "request_validation_exception_handler",
            "ValidationException",
        ),
        expected_line_ranges=(
            ("fastapi/exceptions.py", 15, 240),
            ("fastapi/exception_handlers.py", 1, 45),
        ),
        expected_code_tokens=(
            "StarletteHTTPException",
            "HTTPException",
            "RequestValidationError",
            "ValidationException",
        ),
        expected_keywords=("HTTPException", "RequestValidationError"),
        expected_evidence_explanation=(
            "HTTPException subclasses StarletteHTTPException and RequestValidationError subclasses ValidationException "
            "in fastapi/exceptions.py, paired with JSON handlers in fastapi/exception_handlers.py."
        ),
    ),
    BenchmarkQuestion(
        id=5,
        question="How does OAuth2PasswordBearer extract bearer tokens from incoming requests?",
        expected_path_prefixes=("fastapi/security/oauth2.py",),
        expected_symbols=(
            "OAuth2PasswordBearer",
            "OAuth2PasswordBearer.__call__",
            "OAuth2PasswordBearer.__init__",
        ),
        expected_line_ranges=(("fastapi/security/oauth2.py", 430, 546),),
        expected_code_tokens=(
            "OAuth2PasswordBearer",
            "Authorization",
            "get_authorization_scheme_param",
            "bearer",
        ),
        expected_keywords=("OAuth2PasswordBearer", "Authorization", "bearer"),
        expected_evidence_explanation=(
            "OAuth2PasswordBearer.__call__ inspects the request Authorization header via "
            "get_authorization_scheme_param, enforces bearer scheme, and returns the raw token string."
        ),
    ),
    BenchmarkQuestion(
        id=6,
        question="How does BackgroundTasks schedule background work after returning a response?",
        expected_path_prefixes=("fastapi/background.py",),
        expected_symbols=("BackgroundTasks", "BackgroundTasks.add_task", "BackgroundTasks.__call__"),
        expected_line_ranges=(("fastapi/background.py", 10, 75),),
        expected_code_tokens=("StarletteBackgroundTasks", "add_task", "self.tasks", "BackgroundTasks"),
        expected_keywords=("BackgroundTasks", "add_task"),
        expected_evidence_explanation=(
            "BackgroundTasks subclasses StarletteBackgroundTasks in fastapi/background.py and enqueues functions "
            "via add_task executed in __call__ after response completion."
        ),
    ),
    BenchmarkQuestion(
        id=7,
        question="How is CORSMiddleware exposed and structured in FastAPI?",
        expected_path_prefixes=("fastapi/middleware/cors.py",),
        expected_symbols=("starlette.middleware.cors", "CORSMiddleware"),
        expected_line_ranges=(("fastapi/middleware/cors.py", 1, 5),),
        expected_code_tokens=("CORSMiddleware", "starlette.middleware.cors"),
        expected_keywords=("CORSMiddleware",),
        expected_evidence_explanation=(
            "fastapi/middleware/cors.py re-exports Starlette's CORSMiddleware (`from starlette.middleware.cors "
            "import CORSMiddleware as CORSMiddleware`) for clean FastAPI namespace imports."
        ),
        allow_import_units=True,
    ),
    BenchmarkQuestion(
        id=8,
        question="How does jsonable_encoder convert Python objects into JSON-compatible types?",
        expected_path_prefixes=("fastapi/encoders.py",),
        expected_symbols=("jsonable_encoder",),
        expected_line_ranges=(("fastapi/encoders.py", 120, 380),),
        expected_code_tokens=("jsonable_encoder", "custom_encoder", "BaseModel", "by_alias"),
        expected_keywords=("jsonable_encoder",),
        expected_evidence_explanation=(
            "jsonable_encoder in fastapi/encoders.py recursively converts Pydantic models, dataclasses, Enums, "
            "dicts, and sequences using custom_encoder rules and JSON encoders."
        ),
    ),
    BenchmarkQuestion(
        id=9,
        question="How are Query, Path, and Body parameter markers implemented?",
        expected_path_prefixes=("fastapi/param_functions.py", "fastapi/params.py"),
        expected_symbols=("Query", "Path", "Body", "Param"),
        expected_line_ranges=(
            ("fastapi/param_functions.py", 10, 1750),
            ("fastapi/params.py", 240, 900),
        ),
        expected_code_tokens=("params.Query", "params.Path", "params.Body", "Param(", "embed"),
        expected_keywords=("Query", "Path", "Body"),
        expected_evidence_explanation=(
            "fastapi/param_functions.py provides Query, Path, and Body helper factories delegating to "
            "fastapi/params.py Param/Body classes. A tiny Enum such as ParamTypes alone is insufficient."
        ),
    ),
    BenchmarkQuestion(
        id=10,
        question="How does the FastAPI application class initialize middleware, routers, and exception handlers?",
        expected_path_prefixes=("fastapi/applications.py",),
        expected_symbols=(
            "FastAPI",
            "FastAPI.__init__",
            "FastAPI.build_middleware_stack",
            "FastAPI.include_router",
            "FastAPI.add_middleware",
            "FastAPI.add_exception_handler",
        ),
        expected_line_ranges=(("fastapi/applications.py", 65, 1300),),
        expected_code_tokens=(
            "user_middleware",
            "exception_handlers",
            "middleware_stack",
            "include_router",
            "add_middleware",
        ),
        expected_keywords=("FastAPI", "include_router", "add_middleware"),
        expected_evidence_explanation=(
            "FastAPI.__init__ sets up user_middleware, exception_handlers, and router state, while "
            "build_middleware_stack / include_router / add_middleware compose runtime ASGI handlers."
        ),
    ),
]


def _normalize_path(file_path: str) -> str:
    return (file_path or "").strip().replace("\\", "/")


def _matches_expected_file(file_path: str, expected_prefixes: Sequence[str]) -> bool:
    norm = _normalize_path(file_path)
    return any(norm == p or norm.startswith(p) for p in expected_prefixes)


def _symbol_matches(actual_symbol: Optional[str], expected_symbols: Sequence[str]) -> bool:
    sym = (actual_symbol or "").strip()
    if not sym:
        return False
    for exp in expected_symbols:
        if sym == exp or sym.endswith(f".{exp}") or (exp.endswith(f".{sym}") and "." not in sym):
            return True
    return False


def _line_range_overlaps(
    file_path: str,
    start_line: int,
    end_line: int,
    expected_ranges: Sequence[Tuple[str, int, int]],
) -> bool:
    norm = _normalize_path(file_path)
    for exp_path, exp_start, exp_end in expected_ranges:
        if norm == exp_path and start_line <= exp_end and end_line >= exp_start:
            return True
    return False


def evaluate_retrieved_source(source: Dict[str, Any], bq: BenchmarkQuestion) -> Dict[str, Any]:
    """
    Evaluate a single retrieved source chunk clearly distinguishing:
      - `file_level_match`: chunk originates from an expected file path only
      - `code_level_match`: chunk actually contains expected symbol/line implementation and tokens
    Never rewards unrelated imports or irrelevant symbols inside matching files.
    """
    file_path = _normalize_path(str(source.get("file_path") or ""))
    symbol_name = str(source.get("symbol_name") or "")
    unit_type = str(source.get("unit_type") or "").lower()
    start_line = int(source.get("start_line") or 0)
    end_line = int(source.get("end_line") or 0)
    snippet = str(source.get("snippet") or "")

    file_match = _matches_expected_file(file_path, bq.expected_path_prefixes)
    if not file_match:
        return {
            "file_level_match": False,
            "code_level_match": False,
            "relevance_reason": "unexpected_file_path",
        }

    if unit_type == "import" and not bq.allow_import_units:
        return {
            "file_level_match": True,
            "code_level_match": False,
            "relevance_reason": "excluded_import_unit",
        }

    sym_ok = _symbol_matches(symbol_name, bq.expected_symbols)
    span_ok = _line_range_overlaps(file_path, start_line, end_line, bq.expected_line_ranges)
    snippet_lower = snippet.lower()
    token_hits = [tok for tok in bq.expected_code_tokens if tok.lower() in snippet_lower] if snippet else []

    if snippet:
        tokens_ok = len(token_hits) > 0
        code_ok = bool((sym_ok or span_ok) and tokens_ok)
    else:
        code_ok = bool(sym_ok or span_ok)

    if code_ok:
        reason = "symbol_and_token_match" if sym_ok else "line_span_and_token_match"
    elif sym_ok or span_ok:
        reason = "missing_expected_implementation_tokens"
    else:
        reason = "irrelevant_symbol_in_expected_file"

    return {
        "file_level_match": True,
        "code_level_match": code_ok,
        "relevance_reason": reason,
    }


def score_benchmark_question(
    bq: BenchmarkQuestion,
    ask_res: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute transparent file-level vs code-level retrieval & grounded citation telemetry for one question."""
    sources = ask_res.get("sources") or []
    evaluated_sources: List[Dict[str, Any]] = []
    file_hit_ranks: List[int] = []
    code_hit_ranks: List[int] = []

    for s in sources:
        ev = evaluate_retrieved_source(s, bq)
        rank = int(s["rank"])
        if ev["file_level_match"]:
            file_hit_ranks.append(rank)
        if ev["code_level_match"]:
            code_hit_ranks.append(rank)
        evaluated_sources.append(
            {
                "rank": rank,
                "file_path": s["file_path"],
                "unit_type": s.get("unit_type"),
                "start_line": s["start_line"],
                "end_line": s["end_line"],
                "symbol_name": s.get("symbol_name"),
                "similarity_score": s["similarity_score"],
                "included_in_prompt": s.get("included_in_prompt"),
                "cited_in_answer": s["cited_in_answer"],
                "file_level_match": ev["file_level_match"],
                "code_level_match": ev["code_level_match"],
                "relevance_reason": ev["relevance_reason"],
            }
        )

    file_hit_1 = 1 in file_hit_ranks
    file_hit_5 = len(file_hit_ranks) > 0
    file_rr = (1.0 / file_hit_ranks[0]) if file_hit_ranks else 0.0

    code_hit_1 = 1 in code_hit_ranks
    code_hit_5 = len(code_hit_ranks) > 0
    code_rr = (1.0 / code_hit_ranks[0]) if code_hit_ranks else 0.0

    relevant_count = len(code_hit_ranks)
    top5_precision = round(relevant_count / len(evaluated_sources), 4) if evaluated_sources else 0.0

    answer_text = str(ask_res.get("answer") or "")
    cited_expected_file = any(es["cited_in_answer"] and es["file_level_match"] for es in evaluated_sources)
    cited_relevant_code = any(es["cited_in_answer"] and es["code_level_match"] for es in evaluated_sources)
    keyword_hits = [kw for kw in bq.expected_keywords if kw.lower() in answer_text.lower()]

    val_cnt = int(ask_res.get("validated_citations_count", 0))
    rej_list = list(ask_res.get("rejected_citations") or [])

    return {
        "id": bq.id,
        "is_gate": bq.is_gate,
        "question": bq.question,
        "expected_paths": list(bq.expected_path_prefixes),
        "expected_symbols": list(bq.expected_symbols),
        "expected_line_ranges": [
            {"file_path": fp, "start_line": sl, "end_line": el} for fp, sl, el in bq.expected_line_ranges
        ],
        "expected_code_tokens": list(bq.expected_code_tokens),
        "expected_keywords": list(bq.expected_keywords),
        "expected_evidence_explanation": bq.expected_evidence_explanation,
        "file_hit_at_1": file_hit_1,
        "file_hit_at_5": file_hit_5,
        "file_reciprocal_rank": round(file_rr, 4),
        "code_hit_at_1": code_hit_1,
        "code_hit_at_5": code_hit_5,
        "code_reciprocal_rank": round(code_rr, 4),
        "code_precision_at_5": top5_precision,
        "relevant_code_units_in_top5": relevant_count,
        "grounded": ask_res["grounded"],
        "abstained": ask_res["abstained"],
        "retrieval_latency_ms": ask_res["retrieval_latency_ms"],
        "generation_latency_ms": ask_res["generation_latency_ms"],
        "total_latency_ms": ask_res["latency_ms"],
        "prompt_tokens": ask_res["prompt_tokens"],
        "completion_tokens": ask_res["completion_tokens"],
        "validated_citations_count": val_cnt,
        "rejected_citations": rej_list,
        "retrieved_sources": evaluated_sources,
        "keyword_hits": keyword_hits,
        "answer_cites_expected_file": cited_expected_file,
        "answer_cites_relevant_code": cited_relevant_code,
        "answer": answer_text,
    }


def compute_benchmark_summary(
    question_runs: Sequence[Dict[str, Any]],
    no_evidence_check: Dict[str, Any],
    *,
    timeouts_count: int = 0,
) -> Dict[str, Any]:
    """Compute aggregate code-level + file-level benchmark metrics cleanly."""
    total = len(question_runs) or 1
    val_total = sum(int(q["validated_citations_count"]) for q in question_runs)
    rej_total = sum(len(q.get("rejected_citations") or []) for q in question_runs)
    emitted_total = val_total + rej_total
    ret_lats = [int(q["retrieval_latency_ms"]) for q in question_runs]
    gen_lats = [int(q["generation_latency_ms"]) for q in question_runs]
    tot_lats = [int(q["total_latency_ms"]) for q in question_runs]

    total_retrieved_slots = sum(len(q.get("retrieved_sources") or []) for q in question_runs)
    total_relevant_slots = sum(int(q.get("relevant_code_units_in_top5") or 0) for q in question_runs)

    return {
        "total_questions": len(question_runs),
        # Code-level retrieval quality (primary honest metric)
        "code_hit_at_1": round(sum(1 for q in question_runs if q["code_hit_at_1"]) / total, 4),
        "code_hit_at_5": round(sum(1 for q in question_runs if q["code_hit_at_5"]) / total, 4),
        "code_mrr_at_5": round(sum(float(q["code_reciprocal_rank"]) for q in question_runs) / total, 4),
        "code_precision_at_5": round(
            total_relevant_slots / total_retrieved_slots, 4
        )
        if total_retrieved_slots > 0
        else 0.0,
        # File-level comparison baseline
        "file_hit_at_1": round(sum(1 for q in question_runs if q["file_hit_at_1"]) / total, 4),
        "file_hit_at_5": round(sum(1 for q in question_runs if q["file_hit_at_5"]) / total, 4),
        "file_mrr_at_5": round(sum(float(q["file_reciprocal_rank"]) for q in question_runs) / total, 4),
        # Grounding & citations
        "answer_cites_relevant_code_rate": round(
            sum(1 for q in question_runs if q["answer_cites_relevant_code"]) / total, 4
        ),
        "grounded_expected_file_citation_rate": round(
            sum(1 for q in question_runs if q["answer_cites_expected_file"]) / total, 4
        ),
        "exact_validated_citations_total": val_total,
        "rejected_citations_total": rej_total,
        "citation_validation_accuracy": round(val_total / emitted_total, 4) if emitted_total > 0 else 0.0,
        "timeouts": timeouts_count,
        "avg_retrieval_latency_ms": round(sum(ret_lats) / len(ret_lats), 1) if ret_lats else 0.0,
        "avg_generation_latency_ms": round(sum(gen_lats) / len(gen_lats), 1) if gen_lats else 0.0,
        "avg_total_latency_ms": round(sum(tot_lats) / len(tot_lats), 1) if tot_lats else 0.0,
        "max_total_latency_ms": max(tot_lats) if tot_lats else 0,
        "min_total_latency_ms": min(tot_lats) if tot_lats else 0,
        "gate_question_passed": bool(
            question_runs
            and question_runs[0]["code_hit_at_5"]
            and question_runs[0]["answer_cites_relevant_code"]
        ),
        "no_evidence_abstention_passed": bool(
            no_evidence_check.get("abstained")
            and not no_evidence_check.get("grounded")
            and not no_evidence_check.get("llm_called")
            and no_evidence_check.get("llm_call_count") == 0
            and no_evidence_check.get("message_id") is None
            and no_evidence_check.get("sources_count") == 0
            and no_evidence_check.get("persisted_messages_delta") == 0
        ),
    }


def _resolve_test_async_url() -> str:
    return require_test_database_url(
        settings.test_database_url, settings.database_url, settings.database_url_sync
    )


def _clone_fastapi_core(dest_dir: Path) -> Tuple[str, str]:
    """Shallow-clone fastapi/fastapi checking out only the core `fastapi/` package."""
    subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--sparse",
            "https://github.com/fastapi/fastapi.git",
            str(dest_dir),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "sparse-checkout", "set", "fastapi"],
        cwd=str(dest_dir),
        check=True,
        capture_output=True,
        text=True,
    )
    full_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=str(dest_dir),
        text=True,
    ).strip()
    return full_sha[:7], full_sha


async def run_benchmark() -> Dict[str, Any]:
    test_db_url = _resolve_test_async_url()
    engine = create_async_engine(test_db_url, pool_pre_ping=True, echo=False)
    SessionLocal = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="repomind_p51_bench_"))
    clone_dir = tmp_root / "fastapi"
    chroma_dir = tmp_root / "chroma_bench"

    emb_svc = EmbeddingService(
        model_name=settings.embedding_model,
        cache_dir=str(BACKEND_DIR / "models_cache"),
        device=settings.embedding_device,
        batch_size=settings.embedding_batch_size,
        normalize=settings.embedding_normalize,
    )
    v_store = ChromaVectorStore(persist_dir=str(chroma_dir), anonymized_telemetry=False)
    llm_client = OllamaLlmClient(
        model=settings.ollama_model,
        base_url=settings.ollama_base_url,
        timeout=settings.ollama_timeout,
        num_ctx=settings.ollama_num_ctx,
        temperature=settings.rag_temperature,
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_service = RagService(
        retriever=retriever,
        llm_client=llm_client,
        session_factory=SessionLocal,
    )

    repo_id = uuid.uuid4()
    results: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "embedding_model": settings.embedding_model,
        "llm_model": settings.ollama_model,
        "ollama_num_ctx": settings.ollama_num_ctx,
        "rag_top_k": settings.rag_top_k,
        "rag_temperature": settings.rag_temperature,
        "rag_max_context_chars": settings.rag_max_context_chars,
        "rag_max_history_messages": settings.rag_max_history_messages,
    }

    try:
        t_clone = time.perf_counter()
        short_sha, full_sha = _clone_fastapi_core(clone_dir)
        results["fastapi_commit"] = short_sha
        results["fastapi_commit_full"] = full_sha
        results["clone_seconds"] = round(time.perf_counter() - t_clone, 2)

        py_files = sorted((clone_dir / "fastapi").rglob("*.py"))
        results["indexed_python_files"] = len(py_files)

        async with SessionLocal() as db:
            repo = Repository(
                id=repo_id,
                owner="fastapi",
                name="fastapi",
                full_name=f"fastapi/fastapi-bench-{repo_id.hex[:8]}",
                url="https://github.com/fastapi/fastapi",
                description="FastAPI benchmark snapshot (core fastapi package)",
                default_branch="master",
                last_commit_sha=full_sha,
                status="ready",
                total_files=len(py_files),
                processed_files=len(py_files),
            )
            db.add(repo)
            await db.flush()

            for path_obj in py_files:
                rel_path = path_obj.relative_to(clone_dir).as_posix()
                raw_text = path_obj.read_text(encoding="utf-8", errors="replace")
                db.add(
                    RepositoryFile(
                        repository_id=repo.id,
                        path=rel_path,
                        size_bytes=len(raw_text.encode("utf-8")),
                        extension=".py",
                        is_binary=False,
                        is_ignored=False,
                        content=raw_text,
                    )
                )
            await db.commit()

            t_parse = time.perf_counter()
            analysis_stats = await CodeIntelligenceService.analyze_repository_locked(
                repo=repo,
                db=db,
                force=True,
            )
            results["parse_seconds"] = round(time.perf_counter() - t_parse, 2)
            results["extracted_code_units"] = analysis_stats["total_code_units"]

            t_embed = time.perf_counter()
            embed_stats = await VectorIndexingService.sync_repository_embeddings(
                repo=repo,
                db=db,
                embedding_service=emb_svc,
                vector_store=v_store,
            )
            results["embed_seconds"] = round(time.perf_counter() - t_embed, 2)
            results["embedded_vectors"] = embed_stats["vector_count"]

            question_runs: List[Dict[str, Any]] = []
            for bq in FASTAPI_QUESTIONS:
                print(f"[{bq.id}/10] Running: {bq.question}", flush=True)
                ask_res = await rag_service.ask_question(
                    repo_id=repo.id,
                    query=bq.question,
                    db=db,
                    top_k=settings.rag_top_k,
                )
                scored = score_benchmark_question(bq, ask_res)
                question_runs.append(scored)
                print(
                    f"   code_hit@1={scored['code_hit_at_1']} code_hit@5={scored['code_hit_at_5']} "
                    f"(file_hit@1={scored['file_hit_at_1']}) cited_rel={scored['answer_cites_relevant_code']} "
                    f"val={scored['validated_citations_count']} rej={len(scored['rejected_citations'])} "
                    f"ret={scored['retrieval_latency_ms']}ms gen={scored['generation_latency_ms']}ms",
                    flush=True,
                )

            # Verify deterministic NO_EVIDENCE_SCENARIO against the live indexed FastAPI repo & PostgreSQL
            llm_calls_on_abstention = 0

            class _SpyLlmClient(OllamaLlmClient):
                async def acomplete(self, messages):  # type: ignore[override]
                    nonlocal llm_calls_on_abstention
                    llm_calls_on_abstention += 1
                    return await super().acomplete(messages)

            spy_rag = RagService(
                retriever=retriever,
                llm_client=_SpyLlmClient(
                    model=settings.ollama_model,
                    base_url=settings.ollama_base_url,
                    timeout=settings.ollama_timeout,
                    num_ctx=settings.ollama_num_ctx,
                    temperature=settings.rag_temperature,
                ),
                session_factory=SessionLocal,
            )

            msg_before = int(
                (
                    await db.execute(
                        select(func.count(Message.id))
                        .join(Conversation, Message.conversation_id == Conversation.id)
                        .where(Conversation.repository_id == repo.id)
                    )
                ).scalar()
                or 0
            )
            no_ev_res = await spy_rag.ask_question(
                repo_id=repo.id,
                query=NO_EVIDENCE_SCENARIO["query"],
                db=db,
                language=NO_EVIDENCE_SCENARIO["filters"]["language"],
                unit_type=NO_EVIDENCE_SCENARIO["filters"]["unit_type"],
                min_similarity=NO_EVIDENCE_SCENARIO["filters"]["min_similarity"],
                top_k=settings.rag_top_k,
            )
            msg_after = int(
                (
                    await db.execute(
                        select(func.count(Message.id))
                        .join(Conversation, Message.conversation_id == Conversation.id)
                        .where(Conversation.repository_id == repo.id)
                    )
                ).scalar()
                or 0
            )

            no_ev_check = {
                "query": NO_EVIDENCE_SCENARIO["query"],
                "filters": NO_EVIDENCE_SCENARIO["filters"],
                "expected_behavior": NO_EVIDENCE_SCENARIO["expected_behavior"],
                "grounded": no_ev_res["grounded"],
                "abstained": no_ev_res["abstained"],
                "llm_called": llm_calls_on_abstention > 0,
                "llm_call_count": llm_calls_on_abstention,
                "message_id": str(no_ev_res["message_id"]) if no_ev_res["message_id"] else None,
                "model_name": no_ev_res["model_name"],
                "sources_count": len(no_ev_res["sources"]),
                "persisted_messages_before": msg_before,
                "persisted_messages_after": msg_after,
                "persisted_messages_delta": msg_after - msg_before,
                "answer": no_ev_res["answer"],
            }
            results["no_evidence_check"] = no_ev_check
            results["summary"] = compute_benchmark_summary(question_runs, no_ev_check, timeouts_count=0)
            results["questions"] = question_runs

        return results
    finally:
        async with SessionLocal() as cleanup_db:
            existing = await cleanup_db.get(Repository, repo_id)
            if existing is not None:
                await cleanup_db.delete(existing)
                await cleanup_db.commit()
            remaining = (
                await cleanup_db.execute(text("SELECT COUNT(*) FROM repositories"))
            ).scalar()
            print(f"Cleanup complete. Remaining repositories in repomind_test: {remaining}", flush=True)
        await engine.dispose()
        emb_svc.unload()
        v_store.close()
        shutil.rmtree(tmp_root, ignore_errors=True)


def main() -> int:
    out_dir = REPO_ROOT / "docs" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "phase5_fastapi_benchmark_results.json"
    results = asyncio.run(run_benchmark())
    out_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Wrote benchmark results to {out_file}")
    print(json.dumps(results["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
