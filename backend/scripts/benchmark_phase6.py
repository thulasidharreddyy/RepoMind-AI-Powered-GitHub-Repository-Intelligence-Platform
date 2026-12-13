"""
RepoMind Phase 6 – Live LangGraph Agent System Benchmark & Evaluation Runner
==========================================================================
Evaluates the complete Phase 6 subsystem end-to-end against real PostgreSQL 16
(`repomind_test`), `BAAI/bge-small-en-v1.5` CPU embeddings, ChromaDB, and live
Ollama `qwen2.5:3b` on an isolated shallow snapshot of `fastapi/fastapi` (`fastapi/`):

  1. Hybrid Intent Routing accuracy across all 5 specialist modes + `general_rag` bypass
  2. Bounded multi-specialist execution (`enable_multi_agent=True`, max 2 specialists)
  3. Prompt-visible exact citation reconciliation (`citation_acceptance_rate`, distinguished explicitly from human-labeled ground truth)
  4. Logical graph steps (`steps_executed`) vs. tool execution events (`tool_calls_count`) vs. node trace events (`trace_events_count`)
  5. Explicit grounding taxonomy (`grounded`, `partially_grounded`, `evidence_only`, `ungrounded`, `abstained`)
  6. Deterministic no-evidence specialist abstention (`0` LLM invocations) & CPU semaphore concurrency control (`ollama_max_concurrent_inferences`)

Isolation Guarantee:
  - Operates strictly against `_test` PostgreSQL (`TEST_DATABASE_URL`) and temporary
    on-disk ChromaDB/clone directories; removes every DB row and temp directory on exit.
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
from typing import Any, Dict, List, Optional, Tuple
import uuid

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import require_test_database_url, settings
from app.embeddings.embedding_service import EmbeddingService
from app.models.repository import Repository, RepositoryFile
from app.rag.llm_client import OllamaLlmClient
from app.rag.retriever import CodeRetriever
from app.services.agent_service import AgentService
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.embedding_pipeline_service import VectorIndexingService
from app.services.rag_service import RagService
from app.vector_store.chroma_store import ChromaVectorStore


@dataclass(frozen=True)
class AgentBenchmarkCase:
    id: int
    name: str
    query: str
    expected_route: str
    expected_rag_bypass: bool
    enable_multi_agent: bool = False
    requested_agent: str = "auto"


AGENT_BENCHMARK_CASES: List[AgentBenchmarkCase] = [
    AgentBenchmarkCase(
        id=1,
        name="architecture_specialist",
        query="Explain how FastAPI architecture organizes routing, dependencies, and applications",
        expected_route="architecture",
        expected_rag_bypass=False,
    ),
    AgentBenchmarkCase(
        id=2,
        name="security_specialist",
        query="Find security issues in dependency or parameter validation handling",
        expected_route="security",
        expected_rag_bypass=False,
    ),
    AgentBenchmarkCase(
        id=3,
        name="documentation_specialist",
        query="Generate documentation overview for Depends and Security dependencies",
        expected_route="documentation",
        expected_rag_bypass=False,
    ),
    AgentBenchmarkCase(
        id=4,
        name="bug_analysis_specialist",
        query="Analyze bug or error handling edge cases in HTTPException and dependency injection",
        expected_route="bug_analysis",
        expected_rag_bypass=False,
    ),
    AgentBenchmarkCase(
        id=5,
        name="repo_analysis_specialist",
        query="Analyze this repository overview, languages, and core entrypoints",
        expected_route="repo_analysis",
        expected_rag_bypass=False,
    ),
    AgentBenchmarkCase(
        id=6,
        name="general_rag_bypass",
        query="How does Depends work?",
        expected_route="general_rag",
        expected_rag_bypass=True,
    ),
    AgentBenchmarkCase(
        id=7,
        name="bounded_composite_multi_specialist",
        query="Explain FastAPI routing architecture and security validation boundaries",
        expected_route="architecture",
        expected_rag_bypass=False,
        enable_multi_agent=True,
    ),
]


NO_EVIDENCE_AGENT_SCENARIO: Dict[str, Any] = {
    "query": "Find security issues in authentication tokens",
    "requested_agent": "security",
    "expected_behavior": (
        "Target repository is marked ready/ready but contains 0 RepositoryFiles and 0 CodeUnits. "
        "LangGraph gather_evidence returns 0 evidence chunks; pipeline triggers deterministic "
        "specialist abstention with 0 Ollama LLM invocations (llm_call_count=0), "
        "grounded=false, abstained=true, status='abstained', sources=[]."
    ),
}


def _resolve_test_async_url() -> str:
    return require_test_database_url(
        settings.test_database_url, settings.database_url, settings.database_url_sync
    )


def _clone_fastapi_core(dest_dir: Path) -> Tuple[str, str]:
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

    tmp_root = Path(tempfile.mkdtemp(prefix="repomind_p6_bench_"))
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
        num_predict=settings.agent_num_predict,
        temperature=settings.agent_temperature,
    )
    retriever = CodeRetriever(embedding_service=emb_svc, vector_store=v_store)
    rag_service = RagService(
        retriever=retriever,
        llm_client=llm_client,
        session_factory=SessionLocal,
    )
    agent_service = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        rag_service=rag_service,
        session_factory=SessionLocal,
    )

    repo_id = uuid.uuid4()
    empty_repo_id = uuid.uuid4()
    results: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "embedding_model": settings.embedding_model,
        "llm_model": settings.ollama_model,
        "ollama_num_ctx": settings.ollama_num_ctx,
        "ollama_max_concurrent_inferences": settings.ollama_max_concurrent_inferences,
        "agent_max_steps": settings.agent_max_steps,
        "agent_max_tool_calls": settings.agent_max_tool_calls,
        "agent_num_predict": settings.agent_num_predict,
        "agent_max_specialists_per_run": settings.agent_max_specialists_per_run,
        "agent_temperature": settings.agent_temperature,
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
                full_name=f"fastapi/fastapi-p6bench-{repo_id.hex[:8]}",
                url="https://github.com/fastapi/fastapi",
                description="FastAPI Phase 6 benchmark snapshot (core fastapi package)",
                default_branch="master",
                last_commit_sha=full_sha,
                status="ready",
                total_files=len(py_files),
                processed_files=len(py_files),
            )
            empty_repo = Repository(
                id=empty_repo_id,
                owner="org",
                name="empty-bench",
                full_name=f"org/empty-p6bench-{empty_repo_id.hex[:8]}",
                url="https://github.com/org/empty-bench",
                default_branch="main",
                status="ready",
                embedding_status="ready",
                total_files=0,
                processed_files=0,
                embedded_units_count=0,
            )
            db.add(repo)
            db.add(empty_repo)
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

            case_runs: List[Dict[str, Any]] = []
            for case in AGENT_BENCHMARK_CASES:
                print(f"[{case.id}/{len(AGENT_BENCHMARK_CASES)}] {case.name}: {case.query}", flush=True)
                run_res = await agent_service.run_agent(
                    repo_id=repo_id,
                    query=case.query,
                    db=db,
                    requested_agent=case.requested_agent,
                    enable_multi_agent=case.enable_multi_agent,
                )
                route_ok = run_res["routed_agent"] == case.expected_route
                bypass_ok = bool(run_res["used_rag_bypass"]) == case.expected_rag_bypass
                cited_cnt = int(run_res.get("validated_citations_count", 0))
                rej_list = list(run_res.get("rejected_citations") or [])
                entry = {
                    "id": case.id,
                    "name": case.name,
                    "query": case.query,
                    "expected_route": case.expected_route,
                    "actual_route": run_res["routed_agent"],
                    "route_matched": route_ok,
                    "expected_rag_bypass": case.expected_rag_bypass,
                    "actual_rag_bypass": bool(run_res["used_rag_bypass"]),
                    "bypass_matched": bypass_ok,
                    "routing_reason": run_res["routing_reason"],
                    "status": run_res["status"],
                    "evidence_available": bool(run_res.get("evidence_available", False)),
                    "grounded": bool(run_res["grounded"]),
                    "grounding_status": run_res.get("grounding_status", "ungrounded"),
                    "abstained": bool(run_res["abstained"]),
                    "logical_steps_executed": run_res["steps_executed"],
                    "steps_executed": run_res["steps_executed"],
                    "trace_events_count": len(run_res["steps"]),
                    "tool_calls_count": run_res["tool_calls_count"],
                    "total_latency_ms": run_res["total_latency_ms"],
                    "prompt_tokens": run_res["prompt_tokens"],
                    "completion_tokens": run_res["completion_tokens"],
                    "sources_count": len(run_res["sources"]),
                    "validated_citations_count": cited_cnt,
                    "rejected_citations_count": len(rej_list),
                    "rejected_citations": rej_list,
                    "findings_categories": [f.get("category") for f in (run_res.get("findings") or [])],
                    "findings_verified": [bool(f.get("evidence_verified", False)) for f in (run_res.get("findings") or [])],
                    "step_nodes": [s["node_name"] for s in run_res["steps"]],
                    "answer_preview": (run_res["answer"] or "")[:320],
                }
                case_runs.append(entry)
                print(
                    f"   route={entry['actual_route']} (ok={route_ok}) bypass={entry['actual_rag_bypass']} "
                    f"grounding={entry['grounding_status']} logical_steps={entry['logical_steps_executed']} "
                    f"traces={entry['trace_events_count']} tools={entry['tool_calls_count']} "
                    f"cited={cited_cnt} rej={len(rej_list)} lat={entry['total_latency_ms']}ms",
                    flush=True,
                )

            # Verify deterministic agent abstention on unindexed/empty repo (0 LLM invocations)
            llm_calls_on_abstention = 0

            class _SpyLlmClient(OllamaLlmClient):
                async def acomplete(self, messages):  # type: ignore[override]
                    nonlocal llm_calls_on_abstention
                    llm_calls_on_abstention += 1
                    return await super().acomplete(messages)

            spy_llm = _SpyLlmClient(
                model=settings.ollama_model,
                base_url=settings.ollama_base_url,
                timeout=settings.ollama_timeout,
                num_ctx=settings.ollama_num_ctx,
                num_predict=settings.agent_num_predict,
                temperature=settings.agent_temperature,
            )
            spy_agent_svc = AgentService(
                retriever=retriever,
                llm_client=spy_llm,
                rag_service=RagService(retriever=retriever, llm_client=spy_llm, session_factory=SessionLocal),
                session_factory=SessionLocal,
            )
            abst_res = await spy_agent_svc.run_agent(
                repo_id=empty_repo_id,
                query=NO_EVIDENCE_AGENT_SCENARIO["query"],
                db=db,
                requested_agent=NO_EVIDENCE_AGENT_SCENARIO["requested_agent"],
            )
            no_ev_check = {
                "query": NO_EVIDENCE_AGENT_SCENARIO["query"],
                "requested_agent": NO_EVIDENCE_AGENT_SCENARIO["requested_agent"],
                "expected_behavior": NO_EVIDENCE_AGENT_SCENARIO["expected_behavior"],
                "status": abst_res["status"],
                "evidence_available": abst_res["evidence_available"],
                "grounded": abst_res["grounded"],
                "grounding_status": abst_res["grounding_status"],
                "abstained": abst_res["abstained"],
                "llm_called": llm_calls_on_abstention > 0,
                "llm_call_count": llm_calls_on_abstention,
                "sources_count": len(abst_res["sources"]),
                "logical_steps_executed": abst_res["steps_executed"],
                "trace_events_count": len(abst_res["steps"]),
                "total_latency_ms": abst_res["total_latency_ms"],
                "answer": abst_res["answer"],
            }
            results["no_evidence_check"] = no_ev_check

            total = len(case_runs)
            latencies = [c["total_latency_ms"] for c in case_runs]
            val_tot = sum(c["validated_citations_count"] for c in case_runs)
            rej_tot = sum(c["rejected_citations_count"] for c in case_runs)
            emit_tot = val_tot + rej_tot
            grounding_breakdown: Dict[str, int] = {}
            for c in case_runs:
                gs = str(c["grounding_status"])
                grounding_breakdown[gs] = grounding_breakdown.get(gs, 0) + 1
            acc_rate = round(val_tot / emit_tot, 4) if emit_tot > 0 else 0.0
            results["summary"] = {
                "total_cases": total,
                "route_accuracy": round(sum(1 for c in case_runs if c["route_matched"]) / total, 4),
                "bypass_accuracy": round(sum(1 for c in case_runs if c["bypass_matched"]) / total, 4),
                "fully_grounded_runs_count": sum(1 for c in case_runs if c["grounding_status"] == "grounded"),
                "partially_grounded_runs_count": sum(1 for c in case_runs if c["grounding_status"] == "partially_grounded"),
                "evidence_only_runs_count": sum(1 for c in case_runs if c["grounding_status"] == "evidence_only"),
                "evidence_available_runs_count": sum(1 for c in case_runs if c["evidence_available"]),
                "grounding_status_breakdown": grounding_breakdown,
                "timeouts": sum(1 for c in case_runs if c["status"] == "timed_out"),
                "max_logical_steps_observed": max(c["logical_steps_executed"] for c in case_runs),
                "max_trace_events_observed": max(c["trace_events_count"] for c in case_runs),
                "max_tool_calls_observed": max(c["tool_calls_count"] for c in case_runs),
                "validated_citations_total": val_tot,
                "rejected_citations_total": rej_tot,
                "citation_acceptance_rate": acc_rate,
                "validated_citation_ratio": acc_rate,
                "avg_latency_ms": round(sum(latencies) / total, 1) if latencies else 0.0,
                "min_latency_ms": min(latencies) if latencies else 0,
                "max_latency_ms": max(latencies) if latencies else 0,
                "no_evidence_abstention_passed": bool(
                    no_ev_check["abstained"]
                    and not no_ev_check["grounded"]
                    and not no_ev_check["evidence_available"]
                    and no_ev_check["grounding_status"] == "abstained"
                    and no_ev_check["status"] == "abstained"
                    and no_ev_check["llm_call_count"] == 0
                    and no_ev_check["sources_count"] == 0
                ),
            }
            results["cases"] = case_runs

        return results
    finally:
        async with SessionLocal() as cleanup_db:
            for rid in (repo_id, empty_repo_id):
                existing = await cleanup_db.get(Repository, rid)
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
    out_file = out_dir / "phase6_agents_benchmark_results.json"
    results = asyncio.run(run_benchmark())
    out_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Wrote Phase 6 benchmark results to {out_file}")
    print(json.dumps(results["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
