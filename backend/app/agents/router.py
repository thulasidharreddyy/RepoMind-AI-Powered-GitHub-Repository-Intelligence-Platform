"""
RepoMind Agents – Hybrid Intent Router & Direct RAG Bypass (Phase 6)
=====================================================================
Classifies developer requests across:
  - `general_rag`: Focused codebase Q&A handed off directly to Phase 5 RagService (zero agent overhead)
  - `security`: Security review, injection, SSRF, auth, secrets, traversal inspection
  - `architecture`: System architecture, module structure, layers, request lifecycle, dependencies
  - `documentation`: Developer docs, module guides, API contracts, README drafts
  - `bug_analysis`: Bug hunting, race conditions, error-handling flaws, leaks, edge cases
  - `repo_analysis`: Broad repository summary, language breakdown, key entrypoints

Uses fast deterministic intent matching first (avoiding an extra CPU LLM round-trip on
clear intents), with a bounded JSON-schema LLM classifier fallback only for ambiguous
analytical requests.
"""

import json
import re
from typing import Dict, List, Optional, Tuple

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.state import (
    ROUTE_ARCHITECTURE,
    ROUTE_BUG_ANALYSIS,
    ROUTE_DOCUMENTATION,
    ROUTE_GENERAL_RAG,
    ROUTE_REPO_ANALYSIS,
    ROUTE_SECURITY,
    SPECIALIST_ROUTES,
    VALID_REQUESTED_AGENTS,
    VALID_ROUTES,
)
from app.core.logging import get_logger
from app.rag.llm_client import OllamaLlmClient

logger = get_logger(__name__)

_ROUTE_PATTERNS: Dict[str, Tuple[Tuple[str, int], ...]] = {
    ROUTE_SECURITY: (
        (r"\bsecurity\b", 4),
        (r"\bvulnerab\w*", 4),
        (r"\b(?:xss|csrf|ssrf|sqli|sql injection|rce|owasp)\b", 5),
        (r"\b(?:path traversal|symlink|reparse|arbitrary file)\b", 4),
        (r"\b(?:credential|secret|secrets|api[_ ]key|token handling|encrypt\w*|fernet)\b", 3),
        (r"\b(?:auth|authorization|authentication|privilege|bypass|sanitize|sanitization|prompt injection)\b", 3),
        (r"\baudit\b", 2),
    ),
    ROUTE_ARCHITECTURE: (
        (r"\barchitecture\b", 5),
        (r"\barchitectural\b", 5),
        (r"\bsystem design\b", 4),
        (r"\b(?:component|module|service)s?\s+(?:layout|structure|flow|interaction|diagram)\b", 4),
        (r"\b(?:request|data)\s+(?:flow|pipeline|lifecycle)\b", 3),
        (r"\b(?:design pattern|layering|layered|orchestrat\w*)\b", 3),
    ),
    ROUTE_BUG_ANALYSIS: (
        (r"\bbug\b|\bbugs\b", 5),
        (r"\brace condition\w*|\bdeadlock\w*|\bconcurrency\s+(?:issue|bug|flaw|problem)\b", 5),
        (r"\bmemory leak\w*|\bhandle leak\w*|\bresource leak\w*", 4),
        (r"\b(?:defect|flaw|edge case|crash|null pointer|unhandled exception|infinite loop)\b", 4),
        (r"\bwhy does .* fail\b|\btroubleshoot\b", 3),
    ),
    ROUTE_DOCUMENTATION: (
        (r"\bgenerate\s+(?:docs|documentation|readme|guide)\b", 5),
        (r"\b(?:documentation|readme|api\s+docs|developer\s+guide|onboarding\s+guide)\b", 4),
        (r"\bdocument\s+(?:this|the|all|module|api|codebase)\b", 4),
        (r"\bdocstring\w*\s+(?:summary|docs|coverage)\b", 3),
    ),
    ROUTE_REPO_ANALYSIS: (
        (r"\brepository\s+analysis\b|\banalyze\s+(?:this|the)?\s*(?:repo|repository|codebase)\b", 5),
        (r"\b(?:codebase|project|repo)\s+(?:overview|summary|inventory|breakdown)\b", 4),
        (r"\b(?:tech stack|what languages|key entrypoints|summarize this repo)\b", 4),
    ),
}

_ANALYTICAL_AMBIGUOUS_RE = re.compile(
    r"\b(?:overall|comprehensive|deep dive|evaluate|assess|review the entire|audit this repo)\b",
    re.IGNORECASE,
)

_LLM_ROUTER_SYSTEM_PROMPT = """You are the RepoMind Phase 6 Request Router.
Classify the user's request into ONE route from:
- "general_rag": Simple or specific question about one function, class, API detail, or how something works.
- "repo_analysis": High-level repository overview, tech stack, languages, and entrypoints.
- "architecture": System design, module boundaries, layers, data flow, and component structure.
- "documentation": Writing or summarizing developer documentation, READMEs, or module/API guides.
- "bug_analysis": Finding bugs, edge cases, race conditions, error handling gaps, or leaks.
- "security": Finding security issues, vulnerabilities, auth/SSRF/injection risks, or secret handling issues.

Respond ONLY with compact JSON: {"route": "<one_of_six>", "reason": "<short reason>"}"""


def _score_deterministic_routes(query: str) -> List[Tuple[str, int]]:
    q_low = (query or "").lower()
    scores: List[Tuple[str, int]] = []
    for route, weighted_patterns in _ROUTE_PATTERNS.items():
        total = 0
        for pat, weight in weighted_patterns:
            if re.search(pat, q_low):
                total += weight
        if total > 0:
            scores.append((route, total))
    scores.sort(key=lambda item: (-item[1], SPECIALIST_ROUTES.index(item[0])))
    return scores


async def route_user_request(
    *,
    query: str,
    requested_agent: Optional[str] = "auto",
    enable_multi_agent: bool = True,
    max_specialists: int = 2,
    llm_client: Optional[OllamaLlmClient] = None,
) -> Tuple[str, List[str], str, bool]:
    """
    Determine the canonical route and ordered list of specialist agents.
    Returns: `(primary_route, selected_agents, routing_reason, used_rag_bypass)`.
    """
    req = (requested_agent or "auto").strip().lower()
    if req not in VALID_REQUESTED_AGENTS:
        req = "auto"

    if req == ROUTE_GENERAL_RAG:
        return (
            ROUTE_GENERAL_RAG,
            [],
            "Explicitly requested direct Phase 5 RAG Q&A bypass.",
            True,
        )

    if req in SPECIALIST_ROUTES:
        return (
            req,
            [req],
            f"Explicitly requested '{req}' specialist agent.",
            False,
        )

    scored = _score_deterministic_routes(query)
    if scored:
        primary_route, top_score = scored[0]
        selected = [primary_route]
        if (
            enable_multi_agent
            and max_specialists > 1
            and len(scored) > 1
            and scored[1][1] >= max(3, top_score - 2)
        ):
            for sec_route, sec_score in scored[1:]:
                if sec_score >= 3 and len(selected) < max_specialists:
                    selected.append(sec_route)
        reason = (
            f"Deterministic intent match: {scored[0][0]} (score={top_score})"
            + (f" + secondary {selected[1]}" if len(selected) > 1 else "")
        )
        return primary_route, selected, reason, False

    # Only invoke bounded LLM classification fallback if query sounds broad/analytical
    if llm_client is not None and _ANALYTICAL_AMBIGUOUS_RE.search(query or ""):
        try:
            router_client = OllamaLlmClient(
                model=llm_client.model,
                base_url=llm_client.base_url,
                timeout=min(llm_client.timeout, 45),
                num_ctx=min(llm_client.num_ctx, 2048),
                num_predict=96,
                temperature=0.0,
                chat_model=getattr(llm_client, "_chat_model", None),
            )
            resp = await router_client.acomplete(
                [
                    SystemMessage(content=_LLM_ROUTER_SYSTEM_PROMPT),
                    HumanMessage(content=f"User request:\n{query}"),
                ]
            )
            raw_json = resp.content.strip()
            match = re.search(r"\{.*\}", raw_json, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                chosen = str(parsed.get("route", "")).strip().lower()
                if chosen in SPECIALIST_ROUTES:
                    return (
                        chosen,
                        [chosen],
                        f"LLM router classification: {parsed.get('reason', chosen)}",
                        False,
                    )
                if chosen == ROUTE_GENERAL_RAG:
                    return (
                        ROUTE_GENERAL_RAG,
                        [],
                        f"LLM router selected direct RAG: {parsed.get('reason', 'general Q&A')}",
                        True,
                    )
        except Exception as exc:
            logger.warning("llm_router_fallback_defaulting", error=str(exc))

        return (
            ROUTE_REPO_ANALYSIS,
            [ROUTE_REPO_ANALYSIS],
            "Broad analytical request defaulted to Repository Analysis specialist.",
            False,
        )

    return (
        ROUTE_GENERAL_RAG,
        [],
        "Focused codebase question routed directly to Phase 5 RAG Q&A (zero agent overhead).",
        True,
    )
