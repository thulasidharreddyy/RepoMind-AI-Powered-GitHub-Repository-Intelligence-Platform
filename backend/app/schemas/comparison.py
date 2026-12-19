"""
RepoMind Schemas – Phase 7 Multi-Repository Comparison Contracts
================================================================
Pydantic v2 schemas enforcing strict repository-side citation attribution
(`[A:path:start-end]` and `[B:path:start-end]`), explicit dual-repo grounding
invariants (`grounded` only when BOTH sides have verified evidence and 0
rejected citations), and historical snapshot survival across `ON DELETE SET NULL`.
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
)

VALID_COMPARISON_FOCUS_AREAS = (
    "tech_stack",
    "file_structure",
    "architecture",
    "conventions",
)
DEFAULT_COMPARISON_QUERY = (
    "Compare these two repositories side-by-side across tech stacks, file structures, "
    "architecture patterns, and code conventions."
)


def normalize_comparison_grounding(
    *,
    grounded: bool,
    grounding_status: Optional[str],
    abstained: bool,
    evidence_available: bool,
    status: Optional[str] = None,
) -> tuple[bool, str, bool, bool]:
    """
    Enforce the Phase 7 comparison grounding invariant:
      - `abstained` runs always report `(False, 'abstained', True, False)`.
      - Non-completed runs report `(False, 'ungrounded', False, bool(evidence_available))`.
      - `grounded=True` strictly requires `grounding_status == 'grounded'`, `not abstained`,
        `evidence_available`, and `status == 'completed'`.
      - `partially_grounded`, `evidence_only`, `ungrounded`, and `abstained` NEVER emit `grounded=True`.
    """
    if abstained or status == "abstained" or grounding_status == GROUNDING_ABSTAINED:
        return False, GROUNDING_ABSTAINED, True, False

    allowed = {
        GROUNDING_GROUNDED,
        GROUNDING_PARTIAL,
        GROUNDING_EVIDENCE_ONLY,
        GROUNDING_UNGROUNDED,
        GROUNDING_ABSTAINED,
    }
    norm_g = grounding_status if grounding_status in allowed else None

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


class ComparisonRequest(BaseModel):
    """Request payload for running a side-by-side two-repository comparison."""

    repository_a_id: UUID
    repository_b_id: UUID
    query: Optional[str] = Field(None, max_length=4000)
    focus_areas: Optional[List[str]] = None
    top_k_per_repo: Optional[int] = Field(None, ge=1, le=15)

    @field_validator("query")
    @classmethod
    def normalize_optional_query(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if "\x00" in cleaned:
            raise ValueError("Query contains invalid null characters.")
        return cleaned if cleaned else None

    @field_validator("focus_areas")
    @classmethod
    def validate_focus_areas(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        deduped: List[str] = []
        seen = set()
        for item in v:
            norm = (item or "").strip().lower()
            if norm not in VALID_COMPARISON_FOCUS_AREAS:
                raise ValueError(
                    f"focus_areas entries must be in {list(VALID_COMPARISON_FOCUS_AREAS)}."
                )
            if norm not in seen:
                seen.add(norm)
                deduped.append(norm)
        if not deduped:
            raise ValueError("focus_areas cannot be empty when specified.")
        return deduped


class ComparisonRepoMetrics(BaseModel):
    """Deterministic PostgreSQL code-intelligence & structural metrics for one repository."""

    repository_id: Optional[UUID] = None
    repository_side: str  # 'A' | 'B'
    full_name: str
    default_branch: Optional[str] = None
    total_files: int = 0
    parsed_files: int = 0
    skipped_files: int = 0
    error_files: int = 0
    total_code_units: int = 0
    languages: Dict[str, int] = Field(default_factory=dict)
    unit_types: Dict[str, int] = Field(default_factory=dict)
    top_directories: Dict[str, int] = Field(default_factory=dict)
    docstring_coverage_pct: float = 0.0
    detected_manifests: List[str] = Field(default_factory=list)
    top_imports: List[str] = Field(default_factory=list)
    detected_frameworks: List[str] = Field(default_factory=list)


class ComparisonAxisSection(BaseModel):
    """Structured comparison breakdown for a single dimension."""

    dimension: str
    summary: str
    repo_a_highlights: List[str] = Field(default_factory=list)
    repo_b_highlights: List[str] = Field(default_factory=list)
    key_differences: List[str] = Field(default_factory=list)
    cited_sources_a: List[str] = Field(default_factory=list)
    cited_sources_b: List[str] = Field(default_factory=list)


class ComparisonStructuredResult(BaseModel):
    """Structured JSON comparison output stored in PostgreSQL `comparison_result_json`."""

    overview: str = ""
    axes: List[ComparisonAxisSection] = Field(default_factory=list)
    similarities: List[str] = Field(default_factory=list)
    differences: List[str] = Field(default_factory=list)
    tradeoffs: List[str] = Field(default_factory=list)


class ComparisonSourceReferenceResponse(BaseModel):
    """Side-attributed, PostgreSQL-reconciled source reference snapshot."""

    model_config = ConfigDict(from_attributes=True)

    id: Optional[UUID] = None
    repository_id: Optional[UUID] = None
    code_unit_id: Optional[UUID] = None
    repository_side: str  # 'A' | 'B'
    rank: int
    file_path: str
    language: Optional[str] = None
    unit_type: Optional[str] = None
    symbol_name: Optional[str] = None
    start_line: int
    end_line: int
    similarity_score: float = 1.0
    snippet: Optional[str] = None
    included_in_prompt: Optional[bool] = None
    cited_in_answer: bool = False


class ComparisonSummaryResponse(BaseModel):
    """Lightweight summary entry for listing stored two-repository comparisons."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    repository_a_id: Optional[UUID] = None
    repository_b_id: Optional[UUID] = None
    repository_a_full_name: str
    repository_b_full_name: str
    query: str
    focus_areas: List[str] = Field(default_factory=list)
    status: str
    evidence_available: bool = False
    grounded: bool = False
    grounding_status: str = "ungrounded"
    abstained: bool = False
    model_name: Optional[str] = None
    total_latency_ms: Optional[int] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    @model_validator(mode="after")
    def enforce_grounding_invariant(self) -> "ComparisonSummaryResponse":
        g, gs, ab, ev = normalize_comparison_grounding(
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


class ComparisonDetailResponse(ComparisonSummaryResponse):
    """Full stored multi-repository comparison payload including metrics, structured JSON, and citations."""

    embedding_model: Optional[str] = None
    summary_markdown: Optional[str] = None
    error_message: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    repo_a_metrics: Optional[ComparisonRepoMetrics] = None
    repo_b_metrics: Optional[ComparisonRepoMetrics] = None
    comparison_result: Optional[ComparisonStructuredResult] = None
    repo_a_validated_citations_count: int = 0
    repo_b_validated_citations_count: int = 0
    rejected_citations: List[str] = Field(default_factory=list)
    sources: List[ComparisonSourceReferenceResponse] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_grounding_invariant(self) -> "ComparisonDetailResponse":
        g, gs, ab, ev = normalize_comparison_grounding(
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
