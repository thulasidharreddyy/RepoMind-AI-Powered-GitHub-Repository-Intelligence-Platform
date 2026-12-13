"""
RepoMind RAG – Shared Types & Exceptions (Phase 5)
===================================================
Defines typed domain structures shared cleanly across the retriever,
prompt builder, Ollama LLM client, RAG service, and API routes.
"""

from dataclasses import dataclass, field
from typing import List, Optional
from uuid import UUID


class RagError(Exception):
    """Base error for Phase 5 RAG pipeline failures."""


class RagInputError(RagError):
    """Raised when the user query, filter parameters, or conversation target is invalid."""


class ConversationNotFoundError(RagError):
    """Raised when a requested conversation UUID does not exist."""


class LlmServiceError(RagError):
    """Raised when local Ollama inference fails, times out, or lacks the configured model."""

    def __init__(self, message: str, *, is_timeout: bool = False) -> None:
        super().__init__(message)
        self.is_timeout = is_timeout


@dataclass(slots=True)
class RetrievedChunk:
    """Single verified code chunk retrieved from ChromaDB and reconciled with PostgreSQL."""

    rank: int
    code_unit_id: Optional[UUID]
    file_path: str
    language: str
    unit_type: str
    symbol_name: str
    start_line: int
    end_line: int
    similarity_score: float
    distance: float
    document: str
    snippet: str
    cited_in_answer: bool = False
    included_in_prompt: bool = False


@dataclass(slots=True)
class ParsedCitation:
    """Structured representation of one citation token extracted from LLM output."""

    raw_text: str
    file_path: str
    start_line: int
    end_line: int
    is_well_formed: bool = True
    rejection_reason: Optional[str] = None


@dataclass(slots=True)
class CitationValidationResult:
    """Result of validating model-generated citations strictly against retrieved CodeUnits."""

    chunks: List[RetrievedChunk]
    validated_citations: List[ParsedCitation] = field(default_factory=list)
    rejected_citations: List[ParsedCitation] = field(default_factory=list)
    duplicate_citations_count: int = 0


@dataclass(slots=True)
class PromptBudgetUsage:
    """Conservative token-budget estimate and character accounting for the assembled LLM prompt."""

    num_ctx: int
    reserved_generation_tokens: int
    max_prompt_chars: int
    total_prompt_chars: int
    estimated_prompt_tokens: int
    system_chars: int
    history_chars: int
    code_context_chars: int
    query_chars: int
    history_messages_included: int
    chunks_included: int
    available_input_tokens: int = 0
    counted_prompt_tokens: int = 0
    safety_buffer_tokens: int = 32
    token_count_mode: str = "qwen2_aligned_estimate"
    uses_model_tokenizer: bool = True
    is_exact_tokenizer: bool = False
    tokenizer_model: Optional[str] = None
    history_tokens: int = 0
    code_context_tokens: int = 0
    chunks_dropped_for_budget: int = 0


@dataclass(slots=True)
class LlmResponse:
    """Completed local LLM generation result with optional token counts."""

    content: str
    model_name: str
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


@dataclass(slots=True)
class LlmStreamDelta:
    """Incremental streamed token event (or final metadata marker) from Ollama."""

    token: str = ""
    done: bool = False
    model_name: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
