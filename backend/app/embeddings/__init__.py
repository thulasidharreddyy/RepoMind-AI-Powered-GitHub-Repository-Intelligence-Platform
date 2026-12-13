"""
RepoMind Embeddings Package (Phase 4)
======================================
Provides CPU-compatible code-unit text formatting, SentenceTransformer embedding
generation, and configuration helpers for persistent vector indexing.
"""

from app.embeddings.code_unit_formatter import (
    ELIGIBLE_UNIT_TYPES,
    build_code_unit_metadata,
    format_code_unit_for_embedding,
    is_code_unit_eligible,
    stable_vector_id,
)
from app.embeddings.embedding_service import (
    EmbeddingError,
    EmbeddingInputError,
    EmbeddingModelError,
    EmbeddingService,
    get_embedding_service,
    reset_embedding_service_cache,
)

__all__ = [
    "ELIGIBLE_UNIT_TYPES",
    "build_code_unit_metadata",
    "format_code_unit_for_embedding",
    "is_code_unit_eligible",
    "stable_vector_id",
    "EmbeddingError",
    "EmbeddingInputError",
    "EmbeddingModelError",
    "EmbeddingService",
    "get_embedding_service",
    "reset_embedding_service_cache",
]
