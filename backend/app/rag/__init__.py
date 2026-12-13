"""
RepoMind RAG Package (Phase 5)
==============================
Retrieval-Augmented Generation components for codebase Q&A:
  - types: Shared RAG exceptions and structured value objects
  - prompts: Grounded Q&A prompts, query validation, combined context budget, and injection hardening
  - retriever: Phase 4 embedding + ChromaDB + authoritative PostgreSQL CodeUnit verification & exact citation validator
  - llm_client: Local Ollama LLM wrapper via langchain-ollama ChatOllama
"""

from app.rag.llm_client import OllamaLlmClient
from app.rag.prompts import (
    RAG_SYSTEM_PROMPT,
    build_code_context_block,
    build_langchain_messages,
    build_langchain_messages_with_budget,
    compute_prompt_char_budget,
    normalize_user_query,
    sanitize_untrusted_code_text,
)
from app.rag.retriever import (
    CodeRetriever,
    mark_cited_chunks,
    parse_answer_citations,
    validate_citations,
)
from app.rag.types import (
    CitationValidationResult,
    ConversationNotFoundError,
    LlmResponse,
    LlmServiceError,
    LlmStreamDelta,
    ParsedCitation,
    PromptBudgetUsage,
    RagError,
    RagInputError,
    RetrievedChunk,
)

__all__ = [
    "CitationValidationResult",
    "CodeRetriever",
    "ConversationNotFoundError",
    "LlmResponse",
    "LlmServiceError",
    "LlmStreamDelta",
    "OllamaLlmClient",
    "ParsedCitation",
    "PromptBudgetUsage",
    "RAG_SYSTEM_PROMPT",
    "RagError",
    "RagInputError",
    "RetrievedChunk",
    "build_code_context_block",
    "build_langchain_messages",
    "build_langchain_messages_with_budget",
    "compute_prompt_char_budget",
    "mark_cited_chunks",
    "normalize_user_query",
    "parse_answer_citations",
    "sanitize_untrusted_code_text",
    "validate_citations",
]
