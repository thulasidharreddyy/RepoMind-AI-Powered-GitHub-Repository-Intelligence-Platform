"""
RepoMind Agents – Shared State & Route Contracts (Phase 6)
===========================================================
Defines the LangGraph `AgentState`, route identifiers across the 5 specialists +
general RAG bypass, explicit grounding & finding categories, per-specialist source
provenance records, and bounded execution contracts.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, TypedDict
from uuid import UUID

from app.rag.types import RetrievedChunk

ROUTE_GENERAL_RAG = "general_rag"
ROUTE_REPO_ANALYSIS = "repo_analysis"
ROUTE_ARCHITECTURE = "architecture"
ROUTE_DOCUMENTATION = "documentation"
ROUTE_BUG_ANALYSIS = "bug_analysis"
ROUTE_SECURITY = "security"

SPECIALIST_ROUTES = (
    ROUTE_REPO_ANALYSIS,
    ROUTE_ARCHITECTURE,
    ROUTE_DOCUMENTATION,
    ROUTE_BUG_ANALYSIS,
    ROUTE_SECURITY,
)

VALID_ROUTES = (ROUTE_GENERAL_RAG, *SPECIALIST_ROUTES)
VALID_REQUESTED_AGENTS = ("auto", *VALID_ROUTES)

RouteType = Literal[
    "general_rag",
    "repo_analysis",
    "architecture",
    "documentation",
    "bug_analysis",
    "security",
]

GROUNDING_GROUNDED = "grounded"
GROUNDING_PARTIAL = "partially_grounded"
GROUNDING_EVIDENCE_ONLY = "evidence_only"
GROUNDING_UNGROUNDED = "ungrounded"
GROUNDING_ABSTAINED = "abstained"

FINDING_CONFIRMED_DEFECT = "confirmed_defect"
FINDING_EVIDENCE_SUPPORTED = "evidence_supported"
FINDING_POTENTIAL_ISSUE = "potential_issue"
FINDING_ANALYSIS = "analysis"


@dataclass(slots=True)
class AgentStepTrace:
    """In-memory trace record for fine-grained router, tool, specialist, and aggregator events."""

    step_index: int
    node_name: str
    agent_name: Optional[str] = None
    tool_name: Optional[str] = None
    tool_args: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    latency_ms: int = 0
    status: str = "completed"


@dataclass(slots=True)
class SpecialistSourceProvenance:
    """Per-specialist provenance record pairing an evidence chunk with its owning specialist."""

    agent_name: str
    chunk: RetrievedChunk
    source_tool: str = "search_code"


@dataclass(slots=True)
class SpecialistFinding:
    """Structured analysis output emitted and citation-reconciled for ONE specialist node."""

    agent_name: str
    summary_markdown: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    chunks_used: List[RetrievedChunk] = field(default_factory=list)
    validated_citations: List[str] = field(default_factory=list)
    rejected_citations: List[str] = field(default_factory=list)
    grounding_status: str = GROUNDING_EVIDENCE_ONLY
    structured_findings: List[Dict[str, Any]] = field(default_factory=list)


class AgentState(TypedDict, total=False):
    """Shared state passed cleanly between LangGraph StateGraph nodes."""

    # Request identity & bounds
    repository_id: UUID
    repository_full_name: str
    query: str
    requested_agent: str
    conversation_id: Optional[UUID]
    max_steps: int
    max_tool_calls: int
    enable_multi_agent: bool
    max_specialists: int
    deadline_monotonic: float

    # Routing state
    route: str
    selected_agents: List[str]
    routing_reason: str
    used_rag_bypass: bool

    # Execution counters & tool evidence
    steps_executed: int
    tool_calls_count: int
    step_budget_exhausted: bool
    evidence_chunks: List[RetrievedChunk]
    chunk_source_tools: Dict[str, str]
    repo_structure_summary: Dict[str, Any]
    file_tree_preview: List[Dict[str, Any]]
    followup_requests: List[Dict[str, Any]]
    followup_completed: bool

    # Specialist outputs & Aggregator synthesis
    specialist_findings: List[SpecialistFinding]
    prompt_visible_chunks: List[RetrievedChunk]
    source_provenance: List[SpecialistSourceProvenance]
    final_answer: str
    evidence_available: bool
    grounded: bool
    grounding_status: str
    abstained: bool
    findings: List[Dict[str, Any]]
    model_name: Optional[str]
    prompt_tokens: int
    completion_tokens: int
    validated_citations_count: int
    rejected_citations: List[str]
    step_traces: List[AgentStepTrace]
    error_message: Optional[str]
