"""
RepoMind RAG – Semantic Code Retriever & Exact Citation Validator (Phase 5)
===========================================================================
Combines Phase 4 CPU embeddings (`EmbeddingService`) and persistent ChromaDB
storage (`ChromaVectorStore`) with authoritative PostgreSQL `CodeUnit` ownership
reconciliation and strict citation parsing/validation.
"""

import asyncio
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from langchain_chroma import Chroma
from langchain_core.embeddings import Embeddings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.embeddings.embedding_service import EmbeddingService, get_embedding_service
from app.models.code_unit import CodeUnit
from app.models.repository import Repository
from app.rag.prompts import normalize_user_query
from app.rag.types import (
    CitationValidationResult,
    ParsedCitation,
    RagInputError,
    RetrievedChunk,
)
from app.services.concurrency import (
    BUSY_REPOSITORY_STATUSES,
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryInvalidStateError,
    RepositoryNotFoundError,
    get_repository_lock,
    run_vector_read,
)
from app.vector_store.chroma_store import (
    ChromaVectorStore,
    build_collection_name,
    get_vector_store,
)

logger = get_logger(__name__)

_DEFAULT_SNIPPET_MAX_CHARS = 1500

# Canonical bracket citation format: `[path/to/file.ext:start-end]`
_CANONICAL_CITATION_INNER_RE = re.compile(
    r"^(?P<path>[^\s:\[\]`\"'][^\[\]`\"'\r\n]*\.[A-Za-z0-9_+-]+):(?P<start>\d+)-(?P<end>\d+)$"
)
# Matches any bracketed token so malformed citation attempts (e.g. `[foo.py:42]`, `[foo.py:a-b]`, `[foo.py]`)
# are flagged and never silently accepted.
_BRACKET_SPAN_RE = re.compile(r"\[([^\[\]\r\n]+)\]")
_SOURCE_LABEL_RE = re.compile(r"^Source\s+\d+$", re.IGNORECASE)
_CODE_EXT_OR_PATH_HINT_RE = re.compile(
    r"(?:[/\\]|[a-zA-Z0-9_-]+\.[A-Za-z0-9_+-]+|file_path|start_line|end_line|:\d)",
    re.IGNORECASE,
)


class _RepoMindLangChainEmbeddings(Embeddings):
    """Lightweight LangChain Embeddings adapter backed by RepoMind EmbeddingService."""

    def __init__(self, embedding_service: EmbeddingService) -> None:
        self._service = embedding_service

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._service.embed_texts(texts)

    def embed_query(self, text: str) -> List[float]:
        return self._service.embed_query(text)


def extract_clean_snippet(
    *,
    source_text: Optional[str],
    chroma_document: str,
    max_chars: int = _DEFAULT_SNIPPET_MAX_CHARS,
) -> str:
    """
    Produce a bounded, readable code snippet using authoritative PostgreSQL `CodeUnit.source_text`.
    Preserves both opening signature/docstring and trailing body/return statements when bounded.
    """
    raw = (source_text or "").strip()
    if not raw:
        lines = (chroma_document or "").splitlines()
        code_lines = [ln for ln in lines if not ln.startswith(("# File:", "# Language:", "# Docstring:"))]
        raw = "\n".join(code_lines).strip() or (chroma_document or "").strip()

    if len(raw) <= max_chars:
        return raw
    marker = "\n... [middle truncated] ...\n"
    usable = max(120, max_chars - len(marker))
    head_len = int(usable * 0.65)
    tail_len = max(40, usable - head_len)
    return f"{raw[:head_len].rstrip()}{marker}{raw[-tail_len:].lstrip()}"


def _normalize_repo_path(path: str) -> str:
    """Normalize POSIX/Windows path separators and strip leading `./` without discarding directories."""
    norm = (path or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def parse_answer_citations(answer_text: str) -> Tuple[List[ParsedCitation], List[ParsedCitation], int]:
    """
    Extract structured citations strictly matching `[<relative_path>:<start_line>-<end_line>]`
    and separate well-formed unique citations from malformed citation attempts.

    Returns `(well_formed_unique, malformed_unique, duplicate_count)`.
    """
    well_formed: List[ParsedCitation] = []
    malformed: List[ParsedCitation] = []
    seen_well_formed: set[tuple[str, int, int]] = set()
    seen_malformed: set[str] = set()
    duplicates = 0

    for match in _BRACKET_SPAN_RE.finditer(answer_text or ""):
        raw_bracket = match.group(0)
        inner = match.group(1).strip()
        if not inner or _SOURCE_LABEL_RE.fullmatch(inner):
            continue

        m = _CANONICAL_CITATION_INNER_RE.fullmatch(inner)
        if not m:
            # Record bracketed citation-like strings (file paths, colons, line words) as malformed
            if _CODE_EXT_OR_PATH_HINT_RE.search(inner) and not inner.startswith(("http://", "https://")):
                if raw_bracket not in seen_malformed:
                    seen_malformed.add(raw_bracket)
                    malformed.append(
                        ParsedCitation(
                            raw_text=raw_bracket,
                            file_path="",
                            start_line=0,
                            end_line=0,
                            is_well_formed=False,
                            rejection_reason="malformed_citation_format",
                        )
                    )
                else:
                    duplicates += 1
            continue

        norm_path = _normalize_repo_path(m.group("path"))
        start_line = int(m.group("start"))
        end_line = int(m.group("end"))

        if (
            not norm_path
            or "file_path" in norm_path.lower()
            or ".." in norm_path.split("/")
            or start_line < 1
            or end_line < start_line
        ):
            if raw_bracket not in seen_malformed:
                seen_malformed.add(raw_bracket)
                malformed.append(
                    ParsedCitation(
                        raw_text=raw_bracket,
                        file_path=norm_path,
                        start_line=start_line,
                        end_line=end_line,
                        is_well_formed=False,
                        rejection_reason="invalid_line_range_or_path",
                    )
                )
            else:
                duplicates += 1
            continue

        key = (norm_path, start_line, end_line)
        if key in seen_well_formed:
            duplicates += 1
            continue
        seen_well_formed.add(key)
        well_formed.append(
            ParsedCitation(
                raw_text=raw_bracket,
                file_path=norm_path,
                start_line=start_line,
                end_line=end_line,
                is_well_formed=True,
                rejection_reason=None,
            )
        )

    return well_formed, malformed, duplicates


def validate_citations(
    answer_text: str,
    chunks: Sequence[RetrievedChunk],
) -> CitationValidationResult:
    """
    Strictly validate LLM citations against retrieved, PostgreSQL-verified CodeUnits.

    Rules enforced:
      - Citation must follow canonical `[relative_path:start_line-end_line]` format.
      - Normalized full path (`relative_path`) must equal an eligible retrieved chunk's `file_path`
        (filename-only citations for nested files are rejected).
      - Line range `(start_line, end_line)` must match the retrieved chunk's exact `(start_line, end_line)`.
      - Unmatched/fabricated paths, invalid/partial ranges, and malformed citations are rejected
        into `rejected_citations` and never promote unverified sources or wrong sibling chunks.
    """
    parsed_good, malformed, duplicates = parse_answer_citations(answer_text)

    chunks_by_exact_key: Dict[Tuple[str, int, int], List[int]] = {}
    for idx, chunk in enumerate(chunks):
        key = (_normalize_repo_path(chunk.file_path), int(chunk.start_line), int(chunk.end_line))
        chunks_by_exact_key.setdefault(key, []).append(idx)

    matched_indices: set[int] = set()
    validated: List[ParsedCitation] = []
    rejected: List[ParsedCitation] = list(malformed)

    for cit in parsed_good:
        key = (cit.file_path, cit.start_line, cit.end_line)
        indices = chunks_by_exact_key.get(key)
        if not indices:
            rejected.append(
                ParsedCitation(
                    raw_text=cit.raw_text,
                    file_path=cit.file_path,
                    start_line=cit.start_line,
                    end_line=cit.end_line,
                    is_well_formed=True,
                    rejection_reason="no_matching_retrieved_code_unit",
                )
            )
            continue

        matched_indices.update(indices)
        validated.append(cit)

    updated_chunks: List[RetrievedChunk] = [
        RetrievedChunk(
            rank=chunk.rank,
            code_unit_id=chunk.code_unit_id,
            file_path=chunk.file_path,
            language=chunk.language,
            unit_type=chunk.unit_type,
            symbol_name=chunk.symbol_name,
            start_line=chunk.start_line,
            end_line=chunk.end_line,
            similarity_score=chunk.similarity_score,
            distance=chunk.distance,
            document=chunk.document,
            snippet=chunk.snippet,
            cited_in_answer=(idx in matched_indices),
        )
        for idx, chunk in enumerate(chunks)
    ]

    return CitationValidationResult(
        chunks=updated_chunks,
        validated_citations=validated,
        rejected_citations=rejected,
        duplicate_citations_count=duplicates,
    )


def mark_cited_chunks(answer_text: str, chunks: Sequence[RetrievedChunk]) -> List[RetrievedChunk]:
    """
    Return retrieved chunks with `cited_in_answer=True` ONLY for exact validated citations.
    """
    return validate_citations(answer_text, chunks).chunks


class CodeRetriever:
    """Retrieves and verifies semantically relevant code chunks for a repository query."""

    def __init__(
        self,
        embedding_service: Optional[EmbeddingService] = None,
        vector_store: Optional[ChromaVectorStore] = None,
    ) -> None:
        self.embedding_service = embedding_service or get_embedding_service()
        self.vector_store = vector_store or get_vector_store()

    def build_langchain_chroma(self, repo_id: UUID) -> Chroma:
        """
        Expose a read-oriented `langchain_chroma.Chroma` store sharing Phase 4's
        PersistentClient and deterministic collection naming for LangChain interop.
        """
        return Chroma(
            client=self.vector_store._get_client(),
            collection_name=build_collection_name(repo_id, self.vector_store.collection_prefix),
            embedding_function=_RepoMindLangChainEmbeddings(self.embedding_service),
        )

    async def validate_repository_for_rag(
        self,
        repo_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Tuple[Repository, int]:
        """
        Verify repository exists, belongs to `user_id` when supplied, is not busy/deleting,
        finished ingestion, and finished embedding initialization before running retrieval.

        Returns `(repo, vector_count)`. Repositories that have never been embedded fail
        fast with `RepositoryInvalidStateError` (`HTTP 400`). Repositories with
        `embedding_status in {'ready', 'partial'}` and 0 vectors pass validation cleanly so
        downstream retrieval/abstention treats them as having zero evidence rather than failing.
        """
        repo = await db.get(Repository, repo_id)
        if not repo or (user_id is not None and repo.user_id != user_id):
            raise RepositoryNotFoundError(f"Repository '{repo_id}' not found.")

        if (
            repo.status in DELETING_REPOSITORY_STATUSES
            or repo.embedding_status in DELETING_REPOSITORY_STATUSES
        ):
            raise RepositoryBusyError(
                "Repository is pending or undergoing deletion and cannot be queried."
            )

        if (
            get_repository_lock(repo.id).locked()
            or repo.status in BUSY_REPOSITORY_STATUSES
            or repo.embedding_status == "embedding"
        ):
            raise RepositoryBusyError(
                "Repository ingestion, analysis, or embedding sync is currently in progress."
            )

        if repo.status != "ready":
            raise RepositoryInvalidStateError(
                f"Repository status is '{repo.status}'. Repository must finish ingestion ('ready') before querying."
            )

        vector_count = await run_vector_read(asyncio.to_thread(self.vector_store.count_vectors, repo.id))
        if repo.embedding_status not in {"ready", "partial"} and vector_count == 0:
            raise RepositoryInvalidStateError(
                "Repository embeddings have not been generated yet. Run POST /api/v1/repositories/{repo_id}/embeddings first."
            )

        return repo, int(vector_count)

    @staticmethod
    def _is_redundant_nested_span(candidate: RetrievedChunk, existing: Sequence[RetrievedChunk]) -> bool:
        """
        Skip redundant child spans (for example nested docstrings or closely overlapping
        sub-blocks from the exact same file) when a higher-ranked enclosing block is already kept.
        """
        for kept in existing:
            if kept.file_path != candidate.file_path:
                continue
            if kept.start_line <= candidate.start_line and candidate.end_line <= kept.end_line:
                if candidate.unit_type == "docstring":
                    return True
                kept_len = kept.end_line - kept.start_line
                cand_len = candidate.end_line - candidate.start_line
                if kept_len - cand_len <= 40:
                    return True
        return False

    @staticmethod
    def _build_where_filter(
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        clauses: List[Dict[str, Any]] = []
        if language and language.strip():
            clauses.append({"language": language.strip().lower()})
        if unit_type and unit_type.strip():
            clauses.append({"unit_type": unit_type.strip().lower()})
        if not clauses:
            return None
        if len(clauses) == 1:
            return clauses[0]
        return {"$and": clauses}

    async def retrieve(
        self,
        *,
        repo_id: UUID,
        query: str,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        top_k: Optional[int] = None,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        min_similarity: Optional[float] = None,
    ) -> Tuple[Repository, List[RetrievedChunk], str]:
        """
        Embed `query`, retrieve top-k matching vectors scoped to `repo_id`, and strictly
        reconcile every returned vector against authoritative PostgreSQL `CodeUnit` ownership.

        Vectors that cannot be resolved to a `CodeUnit` owned by `repo.id` (including stale,
        deleted, malformed, or cross-repo vectors) are rejected unconditionally — ChromaDB
        metadata is never promoted as standalone evidence.
        """
        clean_query = normalize_user_query(query)
        resolved_top_k = settings.rag_top_k if top_k is None else int(top_k)
        if resolved_top_k < 1 or resolved_top_k > 20:
            raise RagInputError("top_k must be between 1 and 20.")

        sim_floor = (
            settings.rag_min_similarity_score
            if min_similarity is None
            else float(min_similarity)
        )

        ret_kwargs: Dict[str, Any] = {}
        if user_id is not None:
            ret_kwargs["user_id"] = user_id
        repo, vector_count = await self.validate_repository_for_rag(repo_id, db, **ret_kwargs)
        if vector_count == 0:
            return repo, [], clean_query

        query_embedding = await run_vector_read(self.embedding_service.aembed_query(clean_query))
        where_filter = self._build_where_filter(language=language, unit_type=unit_type)

        raw_hits = await run_vector_read(
            asyncio.to_thread(
                self.vector_store.query_similar,
                repo.id,
                query_embedding,
                min(max(resolved_top_k * 2, resolved_top_k + 4), 40),
                where_filter,
            )
        )
        if not raw_hits:
            return repo, [], clean_query

        # Resolve all candidate vector UUIDs strictly against PostgreSQL CodeUnits owned by repo.id
        candidate_uuids: List[UUID] = []
        for hit in raw_hits:
            meta = hit.get("metadata") or {}
            raw_id = meta.get("code_unit_id") or hit.get("id")
            try:
                candidate_uuids.append(UUID(str(raw_id)))
            except (ValueError, TypeError):
                continue

        db_units_by_id: Dict[UUID, CodeUnit] = {}
        if candidate_uuids:
            rows = (
                await db.execute(
                    select(CodeUnit).where(
                        CodeUnit.repository_id == repo.id,
                        CodeUnit.id.in_(candidate_uuids),
                    )
                )
            ).scalars().all()
            db_units_by_id = {u.id: u for u in rows}

        chunks: List[RetrievedChunk] = []
        seen_spans: set[tuple[str, int, int, str]] = set()

        for hit in raw_hits:
            score = float(hit.get("similarity_score", 0.0))
            if score < sim_floor:
                continue

            meta = hit.get("metadata") or {}
            meta_repo = str(meta.get("repository_id") or "").strip()
            if meta_repo and meta_repo != str(repo.id):
                logger.warning(
                    "rag_skipped_repo_mismatch",
                    repo_id=str(repo.id),
                    meta_repo_id=meta_repo,
                )
                continue

            raw_id = meta.get("code_unit_id") or hit.get("id")
            parsed_unit_id: Optional[UUID] = None
            try:
                parsed_unit_id = UUID(str(raw_id))
            except (ValueError, TypeError):
                parsed_unit_id = None

            # Authoritative PostgreSQL ownership requirement: never fall back to Chroma metadata
            db_unit = db_units_by_id.get(parsed_unit_id) if parsed_unit_id else None
            if db_unit is None:
                logger.warning(
                    "rag_skipped_unreconciled_vector",
                    repo_id=str(repo.id),
                    vector_id=str(raw_id),
                )
                continue

            file_path = _normalize_repo_path(str(db_unit.file_path))
            if not file_path:
                continue

            start_line = int(db_unit.start_line)
            end_line = int(db_unit.end_line)
            unit_type_val = str(db_unit.unit_type)
            language_val = str(db_unit.language)
            symbol_name = str(db_unit.qualified_name or db_unit.name or "")

            span_key = (file_path, start_line, end_line, symbol_name)
            if span_key in seen_spans:
                continue
            seen_spans.add(span_key)

            chroma_doc = str(hit.get("document") or "")
            snippet = extract_clean_snippet(
                source_text=db_unit.source_text,
                chroma_document=chroma_doc,
            )

            candidate = RetrievedChunk(
                rank=len(chunks) + 1,
                code_unit_id=db_unit.id,
                file_path=file_path,
                language=language_val,
                unit_type=unit_type_val,
                symbol_name=symbol_name,
                start_line=start_line,
                end_line=end_line,
                similarity_score=round(score, 6),
                distance=round(float(hit.get("distance", 1.0 - score)), 6),
                document=chroma_doc,
                snippet=snippet,
                cited_in_answer=False,
            )
            if self._is_redundant_nested_span(candidate, chunks):
                continue

            chunks.append(candidate)
            if len(chunks) >= resolved_top_k:
                break

        return repo, chunks, clean_query
