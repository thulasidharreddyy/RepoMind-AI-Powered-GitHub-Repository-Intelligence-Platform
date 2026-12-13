"""
RepoMind Vector Store Package (Phase 4)
========================================
Persistent ChromaDB vector storage scoped strictly by validated repository UUIDs.
"""

from app.vector_store.chroma_store import (
    ChromaVectorStore,
    VectorStoreConfigError,
    VectorStoreError,
    build_collection_name,
    get_vector_store,
    reset_vector_store_cache,
)

__all__ = [
    "ChromaVectorStore",
    "VectorStoreConfigError",
    "VectorStoreError",
    "build_collection_name",
    "get_vector_store",
    "reset_vector_store_cache",
]
