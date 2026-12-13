"""
RepoMind Agents – LangGraph StateGraph Orchestrator (Phase 6)
===============================================================
Constructs and executes the bounded `StateGraph`:
    router -> (rag_bypass -> END)
           |  (gather_evidence -> (specialist | END) -> [followup_tool -> (specialist | END)] -> (aggregator | END) -> END)

Guarantees:
  - Strict logical step invariant: `steps_executed <= max_steps` AND exact node-invocation
    count <= `max_steps` (`1` logical step = `1` graph node invocation; when budget hits
    `0` remaining, routing terminates directly at `END` with zero extra stop/aggregator nodes).
  - Run-wide `deadline_monotonic` checked at node entry prevents overrun across stages.
  - Per-specialist evidence provenance preserved through aggregation and PostgreSQL storage.
  - Simple codebase Q&A triggers zero specialist/tool overhead (`used_rag_bypass=True`).
"""

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from langgraph.graph import END, START, StateGraph

from app.agents.aggregator import (
    AGENT_ABSTENTION_TEXT,
    aggregate_specialist_findings_detailed,
)
from app.agents.router import route_user_request
from app.agents.sanitizer import sanitize_agent_query
from app.agents.specialists import (
    gather_initial_evidence,
    merge_evidence_chunks,
    run_specialist_node,
)
from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_UNGROUNDED,
    ROUTE_GENERAL_RAG,
    AgentState,
    AgentStepTrace,
    SpecialistFinding,
)
from app.agents.tools import AgentToolkit, ToolQuotaExceededError
from app.core.config import settings
from app.rag.llm_client import OllamaLlmClient
from app.rag.tokenizer import ModelTokenCounter

ProgressCallback = Callable[[AgentStepTrace], Awaitable[None]]


def _check_deadline(state: AgentState) -> None:
    """Enforce run-wide timeout boundary before executing each LangGraph node."""
    deadline = state.get("deadline_monotonic")
    if deadline is not None and time.monotonic() > float(deadline):
        raise asyncio.TimeoutError("Agent run timeout budget exceeded.")


def _budget_remaining(state: AgentState) -> int:
    max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
    steps_used = max(0, int(state.get("steps_executed", 0)))
    return max(0, max_steps - steps_used)


def build_agent_graph(
    *,
    toolkit: Optional[AgentToolkit],
    llm_client: OllamaLlmClient,
    token_counter: Optional[ModelTokenCounter] = None,
    progress_cb: Optional[ProgressCallback] = None,
):
    """Build and compile the Phase 6 LangGraph StateGraph for one bounded execution."""

    async def _record_step(
        state: AgentState,
        *,
        node_name: str,
        agent_name: Optional[str] = None,
        tool_name: Optional[str] = None,
        tool_args: Optional[Dict[str, Any]] = None,
        summary: str = "",
        latency_ms: int = 0,
        status: str = "completed",
    ) -> AgentStepTrace:
        traces = list(state.get("step_traces") or [])
        trace = AgentStepTrace(
            step_index=len(traces) + 1,
            node_name=node_name,
            agent_name=agent_name,
            tool_name=tool_name,
            tool_args=dict(tool_args or {}),
            summary=summary,
            latency_ms=latency_ms,
            status=status,
        )
        traces.append(trace)
        state["step_traces"] = traces
        if progress_cb is not None:
            await progress_cb(trace)
        return trace

    async def _release_read_snapshot() -> None:
        if toolkit is None:
            return
        release_fn = getattr(toolkit, "release_read_snapshot", None)
        if callable(release_fn):
            await release_fn()

    async def router_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            return {
                "step_budget_exhausted": True,
                "error_message": "Agent step budget exhausted before routing.",
                "grounded": False,
                "grounding_status": GROUNDING_UNGROUNDED,
                "evidence_available": False,
                "abstained": False,
            }

        started = time.perf_counter()
        clean_q = sanitize_agent_query(state.get("query", ""))
        primary, selected, reason, bypass = await route_user_request(
            query=clean_q,
            requested_agent=state.get("requested_agent", "auto"),
            enable_multi_agent=bool(
                state.get("enable_multi_agent", settings.agent_enable_multi_agent)
            ),
            max_specialists=int(
                state.get("max_specialists", settings.agent_max_specialists_per_run)
            ),
            llm_client=llm_client,
        )
        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        new_steps = steps_used + 1
        state_view = dict(state)
        await _record_step(
            state_view,
            node_name="router",
            agent_name=primary,
            summary=reason,
            latency_ms=elapsed_ms,
        )
        out: Dict[str, Any] = {
            "query": clean_q,
            "route": primary,
            "selected_agents": selected,
            "routing_reason": reason,
            "used_rag_bypass": bypass,
            "steps_executed": new_steps,
            "step_traces": state_view["step_traces"],
        }
        if new_steps >= max_steps:
            out.update(
                {
                    "step_budget_exhausted": True,
                    "error_message": f"Agent step budget exhausted ({new_steps}/{max_steps} logical steps).",
                    "final_answer": "",
                    "evidence_available": False,
                    "grounded": False,
                    "grounding_status": GROUNDING_UNGROUNDED,
                    "abstained": False,
                }
            )
        return out

    async def rag_bypass_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            return {
                "step_budget_exhausted": True,
                "error_message": "Agent step budget exhausted before RAG handoff.",
                "grounded": False,
                "grounding_status": GROUNDING_UNGROUNDED,
            }

        state_view = dict(state)
        await _record_step(
            state_view,
            node_name="rag_bypass",
            agent_name=ROUTE_GENERAL_RAG,
            summary="Bypassing multi-agent graph overhead; handing off directly to Phase 5 RAG.",
            latency_ms=0,
        )
        return {
            "used_rag_bypass": True,
            "steps_executed": steps_used + 1,
            "step_traces": state_view["step_traces"],
        }

    async def gather_evidence_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            return {
                "step_budget_exhausted": True,
                "error_message": "Agent step budget exhausted before evidence gathering.",
                "grounded": False,
                "grounding_status": GROUNDING_UNGROUNDED,
                "evidence_available": False,
                "abstained": False,
            }

        if toolkit is None:
            new_steps = steps_used + 1
            out: Dict[str, Any] = {
                "evidence_chunks": [],
                "chunk_source_tools": {},
                "repo_structure_summary": {},
                "file_tree_preview": [],
                "tool_calls_count": 0,
                "steps_executed": new_steps,
            }
            if new_steps >= max_steps:
                out.update(
                    {
                        "step_budget_exhausted": True,
                        "error_message": f"Agent step budget exhausted ({new_steps}/{max_steps} logical steps).",
                        "final_answer": "",
                        "evidence_available": False,
                        "grounded": False,
                        "grounding_status": GROUNDING_UNGROUNDED,
                        "abstained": False,
                    }
                )
            return out

        gathered = await gather_initial_evidence(
            toolkit=toolkit,
            query=state["query"],
            primary_route=state["route"],
            selected_agents=state.get("selected_agents") or [state["route"]],
        )
        await _release_read_snapshot()
        state_view = dict(state)
        for tr in gathered["traces"]:
            await _record_step(
                state_view,
                node_name=tr["node"],
                agent_name=tr["agent"],
                tool_name=tr["tool"],
                tool_args=tr["args"],
                summary=tr["summary"],
                latency_ms=tr["latency_ms"],
                status=tr["status"],
            )
        new_steps = steps_used + 1
        out = {
            "evidence_chunks": gathered["chunks"],
            "chunk_source_tools": gathered["source_tools"],
            "repo_structure_summary": gathered["structure_summary"],
            "file_tree_preview": gathered["file_tree_preview"],
            "tool_calls_count": toolkit.tool_calls_count,
            "steps_executed": new_steps,
            "step_traces": state_view["step_traces"],
        }
        if new_steps >= max_steps:
            out.update(
                {
                    "step_budget_exhausted": True,
                    "error_message": f"Agent step budget exhausted ({new_steps}/{max_steps} logical steps).",
                    "final_answer": "",
                    "evidence_available": bool(gathered["chunks"]),
                    "grounded": False,
                    "grounding_status": GROUNDING_UNGROUNDED,
                    "abstained": False,
                }
            )
        return out

    async def specialist_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            return {
                "step_budget_exhausted": True,
                "error_message": "Agent step budget exhausted before specialist execution.",
                "followup_requests": [],
                "grounded": False,
                "grounding_status": GROUNDING_UNGROUNDED,
            }

        chunks = list(state.get("evidence_chunks") or [])
        structure_summary = dict(state.get("repo_structure_summary") or {})
        selected = list(state.get("selected_agents") or [state["route"]])
        findings = list(state.get("specialist_findings") or [])
        visible = list(state.get("prompt_visible_chunks") or [])
        visible_keys = {
            (c.file_path, int(c.start_line), int(c.end_line), c.symbol_name)
            for c in visible
        }

        if not chunks and not structure_summary.get("total_files"):
            state_view = dict(state)
            new_steps = steps_used + 1
            await _record_step(
                state_view,
                node_name="specialist",
                agent_name=selected[0],
                summary="No indexed files or code evidence available; skipping LLM call for deterministic abstention.",
                status="abstained",
            )
            out_abs: Dict[str, Any] = {
                "specialist_findings": findings,
                "prompt_visible_chunks": visible,
                "steps_executed": new_steps,
                "step_traces": state_view["step_traces"],
                "followup_requests": [],
            }
            if new_steps >= max_steps:
                out_abs.update(
                    {
                        "step_budget_exhausted": True,
                        "error_message": f"Agent step budget exhausted ({new_steps}/{max_steps} logical steps).",
                        "final_answer": "",
                        "evidence_available": False,
                        "grounded": False,
                        "grounding_status": GROUNDING_UNGROUNDED,
                        "abstained": False,
                    }
                )
            return out_abs

        # Allow follow-up loop ONLY when full 4 remaining steps exist:
        #   Pass 1 specialist (+1) + followup_tool (+1) + Pass 2 specialist (+1) + aggregator (+1) <= max_steps
        allow_followup = (
            toolkit is not None
            and not bool(state.get("followup_completed", False))
            and toolkit.tool_calls_count < int(state.get("max_tool_calls", settings.agent_max_tool_calls))
            and (steps_used + 4) <= max_steps
            and len(selected) == 1
        )

        # Sequential specialist execution protects CPU/RAM and strictly obeys `max_steps`
        next_idx = len(findings)
        active_agents = selected[next_idx:] if not bool(state.get("followup_completed")) else selected[-1:]
        followup_reqs: List[Dict[str, Any]] = []
        state_view = dict(state)
        total_p_tok = int(state.get("prompt_tokens", 0))
        total_c_tok = int(state.get("completion_tokens", 0))
        budget_note_triggered = False

        for loop_idx, agent_name in enumerate(active_agents):
            _check_deadline(state)
            if steps_used >= max_steps:
                budget_note_triggered = True
                break
            # For composite multi-specialist runs, preserve 1 step for aggregator once at least 1 ran
            if loop_idx > 0 and (steps_used + 1) >= max_steps:
                budget_note_triggered = True
                await _record_step(
                    state_view,
                    node_name="specialist",
                    agent_name=agent_name,
                    summary=f"Skipped secondary specialist '{agent_name}' to preserve step budget ({steps_used}/{max_steps}) for aggregation.",
                    status="skipped",
                )
                break

            started = time.perf_counter()
            finding, used_chunks, followup = await run_specialist_node(
                agent_name=agent_name,
                repo_full_name=state.get("repository_full_name", "repository"),
                query=state["query"],
                structure_summary=structure_summary,
                file_tree_preview=state.get("file_tree_preview") or [],
                chunks=chunks,
                allow_followup_hint=allow_followup,
                llm_client=llm_client,
                token_counter=token_counter,
            )
            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            steps_used += 1
            total_p_tok += finding.prompt_tokens
            total_c_tok += finding.completion_tokens

            for u_ch in used_chunks:
                k = (u_ch.file_path, int(u_ch.start_line), int(u_ch.end_line), u_ch.symbol_name)
                if k not in visible_keys:
                    visible_keys.add(k)
                    visible.append(u_ch)

            if bool(state.get("followup_completed")) and findings and findings[-1].agent_name == agent_name:
                findings[-1] = finding
            else:
                findings.append(finding)

            await _record_step(
                state_view,
                node_name="specialist",
                agent_name=agent_name,
                summary=(
                    f"Completed '{agent_name}' analysis using {len(used_chunks)} prompt-visible chunk(s) "
                    f"(grounding={finding.grounding_status})."
                    if followup is None
                    else f"Requested targeted follow-up file slice `{followup[0]}:{followup[1]}-{followup[2]}`."
                ),
                latency_ms=elapsed_ms,
            )
            if followup is not None:
                followup_reqs.append(
                    {"path": followup[0], "start_line": followup[1], "end_line": followup[2]}
                )
                break

        out_spec: Dict[str, Any] = {
            "specialist_findings": findings,
            "prompt_visible_chunks": visible,
            "prompt_tokens": total_p_tok,
            "completion_tokens": total_c_tok,
            "steps_executed": steps_used,
            "followup_requests": followup_reqs,
            "step_traces": state_view["step_traces"],
            "step_budget_exhausted": False,
        }
        if steps_used >= max_steps:
            # No step remains for aggregator (or follow-up): terminate directly after specialist
            out_spec.update(
                {
                    "step_budget_exhausted": True,
                    "followup_requests": [],
                    "error_message": f"Agent step budget exhausted ({steps_used}/{max_steps} logical steps).",
                    "final_answer": "",
                    "evidence_available": bool(visible or chunks),
                    "grounded": False,
                    "grounding_status": GROUNDING_UNGROUNDED,
                    "abstained": False,
                }
            )
        return out_spec

    async def followup_tool_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            return {
                "followup_requests": [],
                "followup_completed": True,
                "step_budget_exhausted": True,
                "error_message": "Agent step budget exhausted before follow-up tool execution.",
            }

        reqs = list(state.get("followup_requests") or [])
        chunks = list(state.get("evidence_chunks") or [])
        source_tools = dict(state.get("chunk_source_tools") or {})
        state_view = dict(state)

        if toolkit is not None and reqs:
            req = reqs[0]
            try:
                file_res = await toolkit.get_file_content(
                    file_path=str(req["path"]),
                    start_line=int(req.get("start_line", 1)),
                    end_line=int(req.get("end_line", 120)),
                )
                if file_res.get("found") and file_res.get("chunk") is not None:
                    chunks = merge_evidence_chunks(
                        chunks, [file_res["chunk"]], source_tools, "get_file_content"
                    )
                await _record_step(
                    state_view,
                    node_name="followup_tool",
                    agent_name=state["route"],
                    tool_name="get_file_content",
                    tool_args=file_res["args"],
                    summary=file_res["summary"],
                    latency_ms=file_res["latency_ms"],
                )
            except ToolQuotaExceededError as q_err:
                await _record_step(
                    state_view,
                    node_name="followup_tool",
                    agent_name=state["route"],
                    tool_name="get_file_content",
                    summary=str(q_err),
                    status="skipped",
                )

        await _release_read_snapshot()
        new_steps = steps_used + 1
        out_followup: Dict[str, Any] = {
            "evidence_chunks": chunks,
            "chunk_source_tools": source_tools,
            "tool_calls_count": toolkit.tool_calls_count if toolkit is not None else 0,
            "followup_requests": [],
            "followup_completed": True,
            "steps_executed": new_steps,
            "step_traces": state_view["step_traces"],
        }
        if new_steps >= max_steps:
            out_followup.update(
                {
                    "step_budget_exhausted": True,
                    "error_message": f"Agent step budget exhausted ({new_steps}/{max_steps} logical steps).",
                    "final_answer": "",
                    "evidence_available": bool(chunks),
                    "grounded": False,
                    "grounding_status": GROUNDING_UNGROUNDED,
                    "abstained": False,
                }
            )
        return out_followup

    async def aggregator_node(state: AgentState) -> Dict[str, Any]:
        _check_deadline(state)
        max_steps = max(1, int(state.get("max_steps", settings.agent_max_steps)))
        steps_used = max(0, int(state.get("steps_executed", 0)))
        if steps_used >= max_steps:
            # Strict invariant: aggregator MUST NEVER increment `steps_executed` beyond `max_steps`
            state_view = dict(state)
            await _record_step(
                state_view,
                node_name="aggregator",
                agent_name="aggregator",
                summary=f"Step budget exhausted ({steps_used}/{max_steps}) before aggregation.",
                status="skipped",
            )
            return {
                "step_budget_exhausted": True,
                "error_message": f"Agent step budget exhausted ({steps_used}/{max_steps} logical steps).",
                "final_answer": "",
                "evidence_available": bool(state.get("prompt_visible_chunks") or state.get("evidence_chunks")),
                "grounded": False,
                "grounding_status": GROUNDING_UNGROUNDED,
                "abstained": False,
                "steps_executed": steps_used,
                "step_traces": state_view["step_traces"],
            }

        started = time.perf_counter()
        findings = list(state.get("specialist_findings") or [])
        all_chunks = list(state.get("evidence_chunks") or [])
        visible_chunks = list(state.get("prompt_visible_chunks") or [])
        source_tools = dict(state.get("chunk_source_tools") or {})

        agg = aggregate_specialist_findings_detailed(
            findings=findings,
            all_evidence_chunks=all_chunks,
            prompt_visible_chunks=visible_chunks,
            source_tools=source_tools,
        )
        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        state_view = dict(state)
        await _record_step(
            state_view,
            node_name="aggregator",
            agent_name="aggregator",
            summary=(
                "Abstained deterministically due to missing code evidence."
                if agg.abstained
                else (
                    f"Aggregated {len(findings)} specialist(s); grounding={agg.grounding_status}, "
                    f"validated {agg.validated_citations_count} citation(s), rejected {len(agg.rejected_citations)}."
                )
            ),
            latency_ms=elapsed_ms,
            status="abstained" if agg.abstained else "completed",
        )
        return {
            "final_answer": AGENT_ABSTENTION_TEXT if agg.abstained else agg.final_answer,
            "evidence_available": agg.evidence_available,
            "grounded": agg.grounded,
            "grounding_status": agg.grounding_status if not agg.abstained else GROUNDING_ABSTAINED,
            "abstained": agg.abstained,
            "model_name": None if agg.abstained else llm_client.model,
            "source_provenance": agg.provenance_sources,
            "evidence_chunks": [p.chunk for p in agg.provenance_sources],
            "validated_citations_count": agg.validated_citations_count,
            "rejected_citations": agg.rejected_citations,
            "findings": agg.structured_findings,
            "steps_executed": steps_used + 1,
            "step_traces": state_view["step_traces"],
        }

    def route_after_router(state: AgentState) -> str:
        if state.get("step_budget_exhausted") or _budget_remaining(state) <= 0:
            return "end"
        if state.get("used_rag_bypass") or state.get("route") == ROUTE_GENERAL_RAG:
            return "rag_bypass"
        return "gather_evidence"

    def route_after_gather(state: AgentState) -> str:
        if state.get("step_budget_exhausted") or _budget_remaining(state) <= 0:
            return "end"
        return "specialist"

    def route_after_specialist(state: AgentState) -> str:
        if state.get("step_budget_exhausted") or _budget_remaining(state) <= 0:
            return "end"
        remaining = _budget_remaining(state)
        # Follow-up requires 3 more logical steps after Pass 1 (`followup_tool` + Pass 2 + `aggregator`)
        if (
            list(state.get("followup_requests") or [])
            and not bool(state.get("followup_completed", False))
            and remaining >= 3
        ):
            return "followup_tool"
        return "aggregator"

    def route_after_followup(state: AgentState) -> str:
        if state.get("step_budget_exhausted") or _budget_remaining(state) <= 0:
            return "end"
        return "specialist"

    workflow = StateGraph(AgentState)
    workflow.add_node("router", router_node)
    workflow.add_node("rag_bypass", rag_bypass_node)
    workflow.add_node("gather_evidence", gather_evidence_node)
    workflow.add_node("specialist", specialist_node)
    workflow.add_node("followup_tool", followup_tool_node)
    workflow.add_node("aggregator", aggregator_node)

    workflow.add_edge(START, "router")
    workflow.add_conditional_edges(
        "router",
        route_after_router,
        {
            "rag_bypass": "rag_bypass",
            "gather_evidence": "gather_evidence",
            "end": END,
        },
    )
    workflow.add_edge("rag_bypass", END)
    workflow.add_conditional_edges(
        "gather_evidence",
        route_after_gather,
        {"specialist": "specialist", "end": END},
    )
    workflow.add_conditional_edges(
        "specialist",
        route_after_specialist,
        {
            "followup_tool": "followup_tool",
            "aggregator": "aggregator",
            "end": END,
        },
    )
    workflow.add_conditional_edges(
        "followup_tool",
        route_after_followup,
        {"specialist": "specialist", "end": END},
    )
    workflow.add_edge("aggregator", END)

    return workflow.compile()
