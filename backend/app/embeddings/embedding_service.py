"""
RepoMind Embeddings – Local Embedding Service (Phase 4)
========================================================
Manages thread-safe lazy loading and CPU-compatible batched inference for
SentenceTransformer models (baseline: BAAI/bge-small-en-v1.5).

Key guarantees:
  - Loads the configured model at most once per service instance (no per-request reloads)
  - Supports configurable batching and memory cleanup (gc.collect between batches)
  - Validates non-empty input, finite float vectors, and uniform dimensionality
  - Executes blocking PyTorch inference outside the FastAPI event loop via asyncio.to_thread
"""

import asyncio
import gc
import math
import os
import threading
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class EmbeddingError(Exception):
    """Base error for embedding generation and model lifecycle failures."""


class EmbeddingInputError(EmbeddingError):
    """Raised when caller supplies malformed or empty text input."""


class EmbeddingModelError(EmbeddingError):
    """Raised when model initialization or vector inference fails."""


def _default_model_loader(model_name: str, cache_dir: str, device: str) -> Any:
    """Load SentenceTransformer lazily on demand using configured local cache and device."""
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)

    from sentence_transformers import SentenceTransformer

    # PyTorch CUDA availability guard: fall back safely to CPU if requested CUDA isn't available
    resolved_device = device
    if resolved_device == "auto":
        try:
            import torch
            resolved_device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            resolved_device = "cpu"

    logger.info(
        "loading_embedding_model",
        model=model_name,
        device=resolved_device,
        cache_dir=str(cache_path),
    )
    return SentenceTransformer(
        model_name_or_path=model_name,
        cache_folder=str(cache_path),
        device=resolved_device,
    )


class EmbeddingService:
    """
    Thread-safe local embedding service wrapping SentenceTransformer inference.
    Designed for 16 GB RAM / CPU-only workstations with explicit batching.
    """

    def __init__(
        self,
        model_name: Optional[str] = None,
        cache_dir: Optional[str] = None,
        device: Optional[str] = None,
        batch_size: Optional[int] = None,
        normalize: Optional[bool] = None,
        model_loader: Optional[Callable[[str, str, str], Any]] = None,
    ) -> None:
        self.model_name = (model_name or settings.embedding_model).strip()
        self.cache_dir = (cache_dir or settings.embedding_cache_dir).strip()
        self.device = (device or settings.embedding_device).strip().lower()
        self.batch_size = max(1, int(batch_size if batch_size is not None else settings.embedding_batch_size))
        self.normalize = bool(settings.embedding_normalize if normalize is None else normalize)
        self._model_loader = model_loader or _default_model_loader

        self._lock = threading.Lock()
        self._model: Optional[Any] = None
        self._dimension: Optional[int] = None

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def embedding_dimension(self) -> Optional[int]:
        if self._dimension is not None:
            return self._dimension
        if self._model is not None:
            dim = self._probe_model_dimension(self._model)
            self._dimension = dim
            return dim
        return None

    @staticmethod
    def _probe_model_dimension(model: Any) -> Optional[int]:
        for attr in ("get_embedding_dimension", "get_sentence_embedding_dimension"):
            probe = getattr(model, attr, None)
            if callable(probe):
                try:
                    val = probe()
                    if isinstance(val, int) and val > 0:
                        return val
                except Exception:
                    return None
        return None

    def load_model(self) -> Any:
        """
        Lazily initialize and cache the embedding model in a thread-safe manner.
        Subsequent calls reuse the already-loaded model instance.
        """
        if self._model is not None:
            return self._model

        with self._lock:
            if self._model is not None:
                return self._model
            try:
                model = self._model_loader(self.model_name, self.cache_dir, self.device)
                if model is None:
                    raise EmbeddingModelError(f"Model loader returned None for '{self.model_name}'.")
                self._model = model
                self._dimension = self._probe_model_dimension(model)
                logger.info(
                    "embedding_model_ready",
                    model=self.model_name,
                    dimension=self._dimension,
                    device=self.device,
                )
                return self._model
            except EmbeddingError:
                raise
            except Exception as exc:
                logger.error("embedding_model_load_failed", model=self.model_name, error=str(exc))
                raise EmbeddingModelError(
                    f"Failed to initialize embedding model '{self.model_name}': {exc}"
                ) from exc

    def unload(self) -> None:
        """Release the loaded model reference cleanly to free system RAM."""
        with self._lock:
            self._model = None
            self._dimension = None
        gc.collect()

    @staticmethod
    def _validate_texts(texts: Sequence[str]) -> List[str]:
        if isinstance(texts, (str, bytes)):
            raise EmbeddingInputError("texts must be a sequence of strings, not a single string/bytes object.")
        items = list(texts)
        for idx, item in enumerate(items):
            if not isinstance(item, str) or not item.strip():
                raise EmbeddingInputError(
                    f"Embedding input at index {idx} must be a non-empty string."
                )
        return items

    @staticmethod
    def _normalize_vector_output(raw_vectors: Any, expected_count: int) -> List[List[float]]:
        if raw_vectors is None:
            raise EmbeddingModelError("Embedding model returned None.")
        rows = raw_vectors.tolist() if hasattr(raw_vectors, "tolist") else list(raw_vectors)
        if len(rows) != expected_count:
            raise EmbeddingModelError(
                f"Embedding vector count mismatch: expected {expected_count}, got {len(rows)}."
            )

        cleaned: List[List[float]] = []
        for idx, row in enumerate(rows):
            vec = [float(x) for x in (row.tolist() if hasattr(row, "tolist") else row)]
            if not vec:
                raise EmbeddingModelError(f"Empty vector produced at batch index {idx}.")
            if not all(math.isfinite(x) for x in vec):
                raise EmbeddingModelError(f"Non-finite vector value detected at batch index {idx}.")
            cleaned.append(vec)
        return cleaned

    def embed_texts(
        self,
        texts: Sequence[str],
        batch_size: Optional[int] = None,
    ) -> List[List[float]]:
        """
        Synchronously encode a sequence of code texts in memory-bounded batches.
        Returns an empty list for empty input; validates consistent vector dimensionality.
        """
        validated = self._validate_texts(texts)
        if not validated:
            return []

        eff_batch = max(1, int(batch_size if batch_size is not None else self.batch_size))
        model = self.load_model()

        all_vectors: List[List[float]] = []
        expected_dim: Optional[int] = self._dimension

        for start in range(0, len(validated), eff_batch):
            chunk = validated[start:start + eff_batch]
            try:
                raw = model.encode(
                    chunk,
                    batch_size=eff_batch,
                    normalize_embeddings=self.normalize,
                    show_progress_bar=False,
                    convert_to_numpy=True,
                )
            except Exception as exc:
                logger.error("embedding_inference_failed", model=self.model_name, batch_len=len(chunk), error=str(exc))
                raise EmbeddingModelError(f"Embedding generation failed: {exc}") from exc

            chunk_vectors = self._normalize_vector_output(raw, expected_count=len(chunk))
            for vec in chunk_vectors:
                if expected_dim is None:
                    expected_dim = len(vec)
                elif len(vec) != expected_dim:
                    raise EmbeddingModelError(
                        f"Inconsistent embedding dimensions from '{self.model_name}': "
                        f"expected {expected_dim}, got {len(vec)}."
                    )
            all_vectors.extend(chunk_vectors)

            # Release intermediate tensor/numpy buffers between chunks on large runs
            if len(validated) > eff_batch:
                gc.collect()

        if expected_dim is not None and self._dimension is None:
            self._dimension = expected_dim

        return all_vectors

    def embed_query(self, query: str) -> List[float]:
        """Encode a single natural-language query cleanly (interface ready for Phase 5 RAG)."""
        if not isinstance(query, str) or not query.strip():
            raise EmbeddingInputError("Query text must be a non-empty string.")
        return self.embed_texts([query.strip()], batch_size=1)[0]

    async def aembed_texts(
        self,
        texts: Sequence[str],
        batch_size: Optional[int] = None,
    ) -> List[List[float]]:
        """Non-blocking async wrapper running CPU inference off the event loop."""
        return await asyncio.to_thread(self.embed_texts, texts, batch_size)

    async def aembed_query(self, query: str) -> List[float]:
        """Non-blocking async query embedding wrapper."""
        return await asyncio.to_thread(self.embed_query, query)


_service_lock = threading.Lock()
_default_embedding_service: Optional[EmbeddingService] = None


def get_embedding_service() -> EmbeddingService:
    """Return the process-wide cached EmbeddingService instance."""
    global _default_embedding_service
    if _default_embedding_service is not None:
        return _default_embedding_service
    with _service_lock:
        if _default_embedding_service is None:
            _default_embedding_service = EmbeddingService()
        return _default_embedding_service


def reset_embedding_service_cache() -> None:
    """Unload and clear the global EmbeddingService singleton (primarily for tests/shutdown)."""
    global _default_embedding_service
    with _service_lock:
        if _default_embedding_service is not None:
            _default_embedding_service.unload()
            _default_embedding_service = None
