"""
RepoMind Vector Store – Persistent ChromaDB Repository Store (Phase 4)
=======================================================================
Manages per-repository ChromaDB collections backed by local persistent disk storage.

Design & Safety Guarantees:
  - Collection names derive deterministically from validated UUIDs + validated prefix
    (user strings cannot inject unsafe collection names or paths)
  - Idempotent upsert keyed by stable CodeUnit UUID avoids duplicate vectors
  - Scalar-only metadata contract prevents storing secrets or unindexed objects
  - Reuses persistent client instances cleanly with safe lock protection
  - Exposes minimal similarity query primitive for Phase 4 gate & Phase 5 RAG handoff
"""

import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_SAFE_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,39}$")


class VectorStoreError(Exception):
    """Base exception for ChromaDB persistence and operation errors."""


class VectorStoreConfigError(VectorStoreError):
    """Raised when persist path or collection naming configuration is unsafe or invalid."""


def build_collection_name(repo_id: UUID, prefix: Optional[str] = None) -> str:
    """
    Construct a safe, deterministic ChromaDB collection name from a repository UUID.
    Format: `<prefix><uuid_hex>` (<= 72 chars capped to ChromaDB's 3-63 char limit).
    """
    if not isinstance(repo_id, UUID):
        try:
            repo_id = UUID(str(repo_id))
        except (ValueError, TypeError) as exc:
            raise VectorStoreConfigError(f"Invalid repository UUID: {repo_id!r}") from exc

    resolved_prefix = (prefix if prefix is not None else settings.chroma_collection_prefix).strip()
    if not _SAFE_PREFIX_RE.fullmatch(resolved_prefix):
        raise VectorStoreConfigError(
            "Collection prefix must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{1,39}$"
        )

    # 32 hex chars + <=31 prefix chars fits comfortably within ChromaDB 63-char limit
    name = f"{resolved_prefix}{repo_id.hex}"
    if len(name) > 63:
        raise VectorStoreConfigError(
            f"Constructed collection name exceeds ChromaDB 63-char limit ({len(name)} chars)."
        )
    return name


def _validate_metadata_scalars(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure ChromaDB metadata contains only supported primitive scalar types."""
    if not isinstance(meta, dict):
        raise VectorStoreError("Vector metadata must be a dictionary.")
    sanitized: Dict[str, Any] = {}
    for k, v in meta.items():
        if not isinstance(k, str) or not k:
            raise VectorStoreError(f"Invalid metadata key: {k!r}")
        if v is None:
            sanitized[k] = ""
        elif isinstance(v, (bool, int, float, str)):
            sanitized[k] = v
        else:
            raise VectorStoreError(
                f"Metadata key '{k}' has unsupported value type {type(v).__name__}; expected scalar."
            )
    return sanitized


class ChromaVectorStore:
    """
    Persistent ChromaDB wrapper isolating per-repository code-unit vector collections.
    All disk and SQLite writes execute under instance locking so worker threads stay safe.
    """

    def __init__(
        self,
        persist_dir: Optional[str] = None,
        collection_prefix: Optional[str] = None,
        anonymized_telemetry: Optional[bool] = None,
    ) -> None:
        raw_dir = (persist_dir or settings.chroma_persist_dir).strip()
        if not raw_dir or "\x00" in raw_dir:
            raise VectorStoreConfigError("CHROMA_PERSIST_DIR must be a valid non-empty path.")
        self.persist_dir = Path(raw_dir).resolve()
        self.collection_prefix = (collection_prefix or settings.chroma_collection_prefix).strip()
        if not _SAFE_PREFIX_RE.fullmatch(self.collection_prefix):
            raise VectorStoreConfigError("Invalid Chroma collection prefix configuration.")
        self.anonymized_telemetry = bool(
            settings.chroma_anonymized_telemetry
            if anonymized_telemetry is None
            else anonymized_telemetry
        )

        self._lock = threading.Lock()
        self._client: Optional[Any] = None

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is not None:
                return self._client
            try:
                self.persist_dir.mkdir(parents=True, exist_ok=True)
                self._client = chromadb.PersistentClient(
                    path=str(self.persist_dir),
                    settings=ChromaSettings(
                        anonymized_telemetry=self.anonymized_telemetry,
                        allow_reset=False,
                    ),
                )
                return self._client
            except Exception as exc:
                logger.error("chromadb_client_init_failed", path=str(self.persist_dir), error=str(exc))
                raise VectorStoreError(f"Failed to initialize ChromaDB persistent store: {exc}") from exc

    def close(self) -> None:
        """Cleanly close persistent client resources and release shared Chroma system refs."""
        with self._lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    close_fn()
            except Exception:
                pass

    def _has_persisted_store(self) -> bool:
        return self._client is not None or (self.persist_dir / "chroma.sqlite3").exists()

    def _get_existing_collection(self, repo_id: UUID) -> Optional[Any]:
        if not self._has_persisted_store():
            return None
        name = build_collection_name(repo_id, self.collection_prefix)
        client = self._get_client()
        existing_names = {c.name if hasattr(c, "name") else str(c) for c in client.list_collections()}
        if name not in existing_names:
            return None
        return client.get_collection(name=name)

    def collection_exists(self, repo_id: UUID) -> bool:
        return self._get_existing_collection(repo_id) is not None

    def get_collection_metadata(self, repo_id: UUID) -> Optional[Dict[str, Any]]:
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return None
        return dict(getattr(coll, "metadata", None) or {})

    def get_or_create_collection(
        self,
        repo_id: UUID,
        embedding_model: Optional[str] = None,
        reset_on_model_mismatch: bool = False,
    ) -> Any:
        """
        Retrieve or initialize the persistent collection for `repo_id` using cosine space.
        Prevents vector dimension collisions if the configured embedding model changed.
        """
        name = build_collection_name(repo_id, self.collection_prefix)
        client = self._get_client()

        with self._lock:
            existing_names = {c.name if hasattr(c, "name") else str(c) for c in client.list_collections()}
            if name in existing_names:
                coll = client.get_collection(name=name)
                meta = dict(getattr(coll, "metadata", None) or {})
                stored_model = meta.get("embedding_model")
                if embedding_model and stored_model and stored_model != embedding_model:
                    if coll.count() > 0:
                        if not reset_on_model_mismatch:
                            raise VectorStoreError(
                                f"Collection '{name}' was built with model '{stored_model}', "
                                f"cannot mix with '{embedding_model}'."
                            )
                        logger.warning(
                            "chromadb_collection_recreate_model_change",
                            collection=name,
                            old_model=stored_model,
                            new_model=embedding_model,
                        )
                        client.delete_collection(name=name)
                    else:
                        meta["embedding_model"] = embedding_model
                        coll.modify(metadata=meta)
                        return coll
                else:
                    if embedding_model and not stored_model:
                        meta["embedding_model"] = embedding_model
                        coll.modify(metadata=meta)
                    return coll

            coll_meta: Dict[str, Any] = {
                "hnsw:space": "cosine",
                "repository_id": str(repo_id),
            }
            if embedding_model:
                coll_meta["embedding_model"] = embedding_model

            return client.get_or_create_collection(name=name, metadata=coll_meta)

    def count_vectors(self, repo_id: UUID) -> int:
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return 0
        return int(coll.count())

    def upsert_vectors(
        self,
        repo_id: UUID,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str],
        metadatas: Sequence[Dict[str, Any]],
        embedding_model: Optional[str] = None,
        batch_size: int = 100,
    ) -> int:
        """
        Idempotently insert or update vectors by stable identifier in bounded chunks.
        Returns count of upserted records.
        """
        n = len(ids)
        if n == 0:
            return 0
        if not (len(embeddings) == len(documents) == len(metadatas) == n):
            raise VectorStoreError(
                "ids, embeddings, documents, and metadatas must have identical lengths."
            )

        clean_ids = [str(UUID(str(vid))) for vid in ids]
        clean_docs = [str(doc) for doc in documents]
        clean_metas = [_validate_metadata_scalars(m) for m in metadatas]

        expected_dim: Optional[int] = None
        clean_embs: List[List[float]] = []
        for idx, vec in enumerate(embeddings):
            floats = [float(x) for x in vec]
            if not floats:
                raise VectorStoreError(f"Empty embedding vector at index {idx}.")
            if expected_dim is None:
                expected_dim = len(floats)
            elif len(floats) != expected_dim:
                raise VectorStoreError(
                    f"Inconsistent vector dimension in upsert batch: expected {expected_dim}, got {len(floats)}."
                )
            clean_embs.append(floats)

        coll = self.get_or_create_collection(
            repo_id=repo_id,
            embedding_model=embedding_model,
            reset_on_model_mismatch=False,
        )

        chunk_size = max(1, int(batch_size))
        for start in range(0, n, chunk_size):
            end = start + chunk_size
            try:
                coll.upsert(
                    ids=clean_ids[start:end],
                    embeddings=clean_embs[start:end],
                    documents=clean_docs[start:end],
                    metadatas=clean_metas[start:end],
                )
            except Exception as exc:
                logger.error("chromadb_upsert_failed", repo_id=str(repo_id), error=str(exc))
                raise VectorStoreError(f"Failed to persist vectors in ChromaDB: {exc}") from exc
        return n

    def get_vectors_by_ids(
        self,
        repo_id: UUID,
        ids: Sequence[str],
        include: Sequence[str] = ("metadatas", "documents"),
    ) -> Dict[str, Dict[str, Any]]:
        """Retrieve stored vector entries keyed by their stable CodeUnit identifier."""
        if not ids:
            return {}
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return {}

        target_ids = [str(UUID(str(vid))) for vid in ids]
        raw = coll.get(ids=target_ids, include=list(include))
        found_ids = raw.get("ids") or []
        metas = raw.get("metadatas") or [None] * len(found_ids)
        docs = raw.get("documents") or [None] * len(found_ids)
        embs = raw.get("embeddings")
        if embs is None:
            embs = [None] * len(found_ids)

        results: Dict[str, Dict[str, Any]] = {}
        for idx, vid in enumerate(found_ids):
            entry: Dict[str, Any] = {"id": vid}
            if "metadatas" in include:
                entry["metadata"] = metas[idx]
            if "documents" in include:
                entry["document"] = docs[idx]
            if "embeddings" in include:
                emb_val = embs[idx]
                entry["embedding"] = emb_val.tolist() if hasattr(emb_val, "tolist") else emb_val
            results[vid] = entry
        return results

    def get_all_vector_metadata(
        self,
        repo_id: UUID,
        page_size: int = 500,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Paginate through a repository collection reading only IDs + lightweight metadata
        (no float embeddings or source documents loaded into RAM).
        """
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return {}

        total = int(coll.count())
        if total == 0:
            return {}

        limit = max(1, int(page_size))
        metadata_map: Dict[str, Dict[str, Any]] = {}
        offset = 0
        while offset < total:
            page = coll.get(limit=limit, offset=offset, include=["metadatas"])
            ids = page.get("ids") or []
            metas = page.get("metadatas") or []
            if not ids:
                break
            for idx, vid in enumerate(ids):
                meta = metas[idx] if idx < len(metas) and metas[idx] is not None else {}
                metadata_map[vid] = dict(meta)
            offset += len(ids)
        return metadata_map

    def delete_vectors(
        self,
        repo_id: UUID,
        ids: Sequence[str],
        batch_size: int = 200,
    ) -> int:
        """Delete specific vector IDs from a repository collection in bounded chunks."""
        if not ids:
            return 0
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return 0

        deduped = list(dict.fromkeys(str(UUID(str(vid))) for vid in ids))
        chunk_size = max(1, int(batch_size))
        for start in range(0, len(deduped), chunk_size):
            coll.delete(ids=deduped[start:start + chunk_size])
        return len(deduped)

    def delete_repository_collection(self, repo_id: UUID) -> bool:
        """Delete an entire repository vector collection cleanly (safe no-op if absent)."""
        if not self._has_persisted_store():
            return False
        name = build_collection_name(repo_id, self.collection_prefix)
        client = self._get_client()
        with self._lock:
            existing = {c.name if hasattr(c, "name") else str(c) for c in client.list_collections()}
            if name not in existing:
                return False
            client.delete_collection(name=name)
            logger.info("chromadb_collection_deleted", repo_id=str(repo_id), collection=name)
            return True

    def query_similar(
        self,
        repo_id: UUID,
        query_embedding: Sequence[float],
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Minimal internal vector similarity search helper for Phase 4 gate checks and
        future Phase 5 RAG retrieval integration.
        """
        coll = self._get_existing_collection(repo_id)
        if coll is None:
            return []
        total = int(coll.count())
        if total == 0:
            return []

        n_results = min(max(1, int(top_k)), total)
        kwargs: Dict[str, Any] = {
            "query_embeddings": [[float(x) for x in query_embedding]],
            "n_results": n_results,
            "include": ["metadatas", "documents", "distances"],
        }
        if where:
            kwargs["where"] = where

        raw = coll.query(**kwargs)
        ids = (raw.get("ids") or [[]])[0]
        docs = (raw.get("documents") or [[]])[0]
        metas = (raw.get("metadatas") or [[]])[0]
        dists = (raw.get("distances") or [[]])[0]

        hits: List[Dict[str, Any]] = []
        for idx, vid in enumerate(ids):
            dist = float(dists[idx]) if idx < len(dists) else 1.0
            hits.append(
                {
                    "id": vid,
                    "distance": dist,
                    "similarity_score": round(1.0 - dist, 6),
                    "document": docs[idx] if idx < len(docs) else "",
                    "metadata": metas[idx] if idx < len(metas) and metas[idx] is not None else {},
                }
            )
        return hits


_store_lock = threading.Lock()
_default_vector_store: Optional[ChromaVectorStore] = None


def get_vector_store() -> ChromaVectorStore:
    """Return the process-wide persistent ChromaVectorStore instance."""
    global _default_vector_store
    if _default_vector_store is not None:
        return _default_vector_store
    with _store_lock:
        if _default_vector_store is None:
            _default_vector_store = ChromaVectorStore()
        return _default_vector_store


def reset_vector_store_cache() -> None:
    """Close and clear the cached global ChromaVectorStore singleton."""
    global _default_vector_store
    with _store_lock:
        if _default_vector_store is not None:
            _default_vector_store.close()
            _default_vector_store = None
