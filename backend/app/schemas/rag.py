"""
RepoMind Schemas – Phase 5 RAG Q&A, Retrieval & Conversation Contracts
=======================================================================
Pydantic v2 request and response schemas for semantic retrieval, grounded
Q&A (including deterministic no-evidence abstention), SSE streaming, and
conversation history endpoints.
"""

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RagRetrieveRequest(BaseModel):
    """Request payload for semantic code retrieval without LLM generation."""

    repository_id: UUID
    query: str = Field(..., min_length=1, max_length=4000)
    top_k: Optional[int] = Field(None, ge=1, le=20)
    language: Optional[str] = Field(None, max_length=50)
    unit_type: Optional[str] = Field(None, max_length=50)
    min_similarity: Optional[float] = Field(None, ge=-1.0, le=1.0)

    @field_validator("query")
    @classmethod
    def validate_query_not_blank(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not cleaned:
            raise ValueError("Query cannot be empty or whitespace-only.")
        if "\x00" in cleaned:
            raise ValueError("Query contains invalid null characters.")
        return cleaned

    @field_validator("language", "unit_type")
    @classmethod
    def normalize_optional_filter(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if "\x00" in cleaned:
            raise ValueError("Filter value contains invalid null characters.")
        return cleaned or None


class RagAskRequest(RagRetrieveRequest):
    """Request payload for asking a grounded question (non-streaming or SSE)."""

    conversation_id: Optional[UUID] = None


class SourceReferenceResponse(BaseModel):
    """Verified code citation extracted from PostgreSQL-owned CodeUnits."""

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
    similarity_score: float
    snippet: Optional[str] = None
    cited_in_answer: bool = False
    included_in_prompt: Optional[bool] = None


class RagRetrieveResponse(BaseModel):
    """Ranked semantic retrieval output from ChromaDB + authoritative PostgreSQL reconciliation."""

    repository_id: UUID
    repository_full_name: str
    query: str
    embedding_model: str
    top_k: int
    retrieval_latency_ms: int
    chunks_count: int
    sources: List[SourceReferenceResponse]


class RagAskResponse(BaseModel):
    """
    Complete RAG response with groundedness/abstention status, exact citation telemetry,
    and optional persistence identifiers (`None` when deterministically abstained).
    """

    conversation_id: Optional[UUID] = None
    message_id: Optional[UUID] = None
    repository_id: UUID
    repository_full_name: str
    question: str
    answer: str
    grounded: bool = True
    abstained: bool = False
    model_name: Optional[str] = None
    embedding_model: str
    latency_ms: int
    retrieval_latency_ms: int
    generation_latency_ms: int
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    validated_citations_count: int = 0
    rejected_citations: List[str] = Field(default_factory=list)
    sources: List[SourceReferenceResponse]


class ConversationMessageResponse(BaseModel):
    """Serialized message turn inside a persisted RAG conversation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    role: str
    content: str
    model_name: Optional[str] = None
    retrieved_chunks_count: int = 0
    latency_ms: Optional[int] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    created_at: datetime
    sources: List[SourceReferenceResponse] = Field(default_factory=list)


class ConversationSummaryResponse(BaseModel):
    """Lightweight summary entry for listing stored conversations."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    repository_id: Optional[UUID] = None
    repository_full_name: Optional[str] = None
    title: str
    model_name: str
    embedding_model: Optional[str] = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime


class ConversationDetailResponse(ConversationSummaryResponse):
    """Full conversation history including persisted user/assistant turns and citations."""

    messages: List[ConversationMessageResponse] = Field(default_factory=list)
