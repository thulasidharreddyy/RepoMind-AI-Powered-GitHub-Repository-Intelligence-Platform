"""
RepoMind Schemas – Phase 6 LangGraph Agent Orchestration Contracts
==================================================================
Pydantic v2 request and response schemas for synchronous/SSE multi-agent execution,
logical step vs. trace accounting, explicit grounding semantics (`grounded`,
`partially_grounded`, `evidence_only`, `ungrounded`, `abstained`), structured finding
categories (`confirmed_defect`, `evidence_supported`, `potential_issue`), and
per-specialist source attribution.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_EVIDENCE_ONLY,
    GROUNDING_GROUNDED,
    GROUNDING_PARTIAL,
    GROUNDING_UNGROUNDED,
    VALID_REQUESTED_AGENTS,
)


def normalize_agent_grounding(
    *,
    grounded: bool,
    grounding_status: Optional[str],
    abstained: bool,
    evidence_available: bool,
    status: Optional[str] = None,
) -> tuple[bool, str, bool, bool]:
    """
    Enforce one coherent grounding invariant across persistence and API serialization:
      - `abstained` runs always report `(grounded=False, grounding_status='abstained', abstained=True, evidence_available=False)`.
      - `grounded=True` strictly requires `grounding_status == 'grounded'`, `not abstained`, `evidence_available`, and `status == 'completed'`.
      - `evidence_only`, `partially_grounded`, `ungrounded`, and `abstained` NEVER emit `grounded=True`.
    """
    if abstained or status == "abstained" or grounding_status == GROUNDING_ABSTAINED:
        return False, GROUNDING_ABSTAINED, True, False

    allowed_statuses = {
        GROUNDING_GROUNDED,
        GROUNDING_PARTIAL,
        GROUNDING_EVIDENCE_ONLY,
        GROUNDING_UNGROUNDED,
        GROUNDING_ABSTAINED,
    }
    norm_g = grounding_status if grounding_status in allowed_statuses else None

    if status in {"running", "failed", "timed_out", "cancelled"}:
        return False, GROUNDING_UNGROUNDED, False, bool(evidence_available)

    if not evidence_available:
        return False, GROUNDING_UNGROUNDED, False, False

    if norm_g is None:
        norm_g = GROUNDING_GROUNDED if grounded else GROUNDING_EVIDENCE_ONLY

    if norm_g == GROUNDING_GROUNDED and grounded:
        return True, GROUNDING_GROUNDED, False, True

    if norm_g == GROUNDING_GROUNDED and not grounded:
        return False, GROUNDING_EVIDENCE_ONLY, False, True

    return False, norm_g, False, True


class AgentRunRequest(BaseModel):
    """Request payload to execute the Phase 6 LangGraph router + specialist pipeline."""

    repository_id: UUID
    query: str = Field(..., min_length=1, max_length=4000)
    requested_agent: str = Field(
        "auto",
        description="auto | general_rag | repo_analysis | architecture | documentation | bug_analysis | security",
    )
    conversation_id: Optional[UUID] = None
    max_steps: Optional[int] = Field(None, ge=1, le=20)
    max_tool_calls: Optional[int] = Field(None, ge=1, le=12)
    enable_multi_agent: Optional[bool] = None

    @field_validator("query")
    @classmethod
    def validate_query_not_blank(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned:
            raise ValueError("Query cannot be empty or whitespace-only.")
        if "\x00" in cleaned:
            raise ValueError("Query contains invalid null characters.")
        return cleaned

    @field_validator("requested_agent")
    @classmethod
    def validate_requested_agent(cls, v: str) -> str:
        norm = (v or "auto").strip().lower()
        if norm not in VALID_REQUESTED_AGENTS:
            raise ValueError(
                f"requested_agent must be one of {list(VALID_REQUESTED_AGENTS)}."
            )
        return norm


class AgentStepResponse(BaseModel):
    """Serialized trace event entry recorded in `agent_step_logs`."""

    model_config = ConfigDict(from_attributes=True)

    id: Optional[UUID] = None
    step_index: int
    node_name: str
    agent_name: Optional[str] = None
    tool_name: Optional[str] = None
    tool_args_json: Optional[Dict[str, Any]] = None
    summary: Optional[str] = None
    latency_ms: int = 0
    status: str = "completed"
    created_at: Optional[datetime] = None


class AgentSourceReferenceResponse(BaseModel):
    """Verified code citation reconciled against PostgreSQL with per-specialist attribution."""

    model_config = ConfigDict(from_attributes=True)

    id: Optional[UUID] = None
    code_unit_id: Optional[UUID] = None
    rank: int
    file_path: str
    language: Optional[str] = None
    unit_type: Optional[str] = None
    symbol_name: Optional[str] = None
    start_line: int
    end_line: int
    similarity_score: float = 1.0
    snippet: Optional[str] = None
    cited_in_answer: bool = False
    included_in_prompt: Optional[bool] = None
    agent_name: Optional[str] = None
    source_tool: Optional[str] = None


class AgentStructuredFindingResponse(BaseModel):
    """Structured finding with strict evidence classification and uncertainty tracking."""

    agent_name: str
    category: str
    summary: str
    cited_sources: List[str] = Field(default_factory=list)
    rejected_citations: List[str] = Field(default_factory=list)
    evidence_verified: bool = False
    uncertainty_note: Optional[str] = None


class AgentRunResponse(BaseModel):
    """Complete Phase 6 agent run result with routing metadata, steps, findings, and citations."""

    run_id: Optional[UUID] = None
    repository_id: UUID
    repository_full_name: str
    conversation_id: Optional[UUID] = None
    query: str
    requested_agent: str = "auto"
    routed_agent: str
    routing_reason: str
    used_rag_bypass: bool = False
    evidence_available: bool = False
    grounded: bool = False
    grounding_status: str = "ungrounded"
    abstained: bool = False
    status: str = "completed"
    answer: str
    error_message: Optional[str] = None
    model_name: Optional[str] = None
    steps_executed: int = 0
    tool_calls_count: int = 0
    total_latency_ms: int = 0
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    validated_citations_count: int = 0
    rejected_citations: List[str] = Field(default_factory=list)
    findings: List[AgentStructuredFindingResponse] = Field(default_factory=list)
    steps: List[AgentStepResponse] = Field(default_factory=list)
    sources: List[AgentSourceReferenceResponse] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_grounding_invariant(self) -> "AgentRunDetailResponse":
        g, gs, ab, ev = normalize_agent_grounding(
            grounded=self.grounded,
            grounding_status=self.grounding_status,
            abstained=self.abstained,
            evidence_available=self.evidence_available,
            status=self.status,
        )
        self.grounded = g
        self.grounding_status = gs
        self.abstained = ab
        self.evidence_available = ev
        return self


class AgentRunSummaryResponse(BaseModel):
    """Lightweight summary entry for listing stored agent runs."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    repository_id: UUID
    repository_full_name: Optional[str] = None
    query: str
    requested_agent: Optional[str] = None
    routed_agent: str
    used_rag_bypass: bool = False
    evidence_available: bool = False
    grounded: bool = False
    grounding_status: str = "ungrounded"
    abstained: bool = False
    status: str
    steps_executed: int = 0
    tool_calls_count: int = 0
    model_name: Optional[str] = None
    total_latency_ms: Optional[int] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    @model_validator(mode="after")
    def enforce_grounding_invariant(self) -> "AgentRunSummaryResponse":
        g, gs, ab, ev = normalize_agent_grounding(
            grounded=self.grounded,
            grounding_status=self.grounding_status,
            abstained=self.abstained,
            evidence_available=self.evidence_available,
            status=self.status,
        )
        self.grounded = g
        self.grounding_status = gs
        self.abstained = ab
        self.evidence_available = ev
        return self


class AgentRunDetailResponse(AgentRunSummaryResponse):
    """Full stored agent execution detail including answer, structured findings, steps, and citations."""

    routing_reason: Optional[str] = None
    final_answer: Optional[str] = None
    error_message: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    rejected_citations: List[str] = Field(default_factory=list)
    findings: List[AgentStructuredFindingResponse] = Field(default_factory=list)
    steps: List[AgentStepResponse] = Field(default_factory=list)
    sources: List[AgentSourceReferenceResponse] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_grounding_invariant(self) -> "AgentRunDetailResponse":
        g, gs, ab, ev = normalize_agent_grounding(
            grounded=self.grounded,
            grounding_status=self.grounding_status,
            abstained=self.abstained,
            evidence_available=self.evidence_available,
            status=self.status,
        )
        self.grounded = g
        self.grounding_status = gs
        self.abstained = ab
        self.evidence_available = ev
        return self
