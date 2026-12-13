"""
RepoMind Schemas – Phase 4 Embedding & Vector Store Contracts
==============================================================
Pydantic v2 response schemas for repository embedding status, incremental
synchronization results, and vector-store cleanup endpoints.
"""

from datetime import datetime
from typing import Optional
from uuid import UUID
from pydantic import BaseModel


class RepositoryEmbeddingStatusResponse(BaseModel):
    """Current PostgreSQL + ChromaDB embedding synchronization status for a repository."""

    repository_id: UUID
    full_name: str
    repository_status: str
    embedding_status: str
    embedding_status_message: Optional[str] = None
    embedding_model: str
    total_code_units: int
    eligible_code_units: int
    embedded_units: int
    pending_units: int
    skipped_units: int
    error_units: int
    vector_count: int
    last_embedded_at: Optional[datetime] = None


class RepositoryEmbeddingSyncResponse(BaseModel):
    """Structured metrics returned after an incremental repository embedding sync."""

    repository_id: UUID
    full_name: str
    embedding_status: str
    embedding_status_message: Optional[str] = None
    embedding_model: str
    total_code_units: int
    eligible_code_units: int
    newly_embedded_units: int
    reused_unchanged_units: int
    recovered_units: int
    skipped_ineligible_units: int
    removed_stale_vectors: int
    error_units: int
    vector_count: int
    last_embedded_at: Optional[datetime] = None


class RepositoryEmbeddingDeleteResponse(BaseModel):
    """Structured result of clearing stored ChromaDB vectors for a repository."""

    repository_id: UUID
    full_name: str
    collection_deleted: bool
    reset_code_units: int
    embedding_status: str
