"""
RepoMind Services – Phase 5 RAG Orchestrator & Conversation Persistence
========================================================================
Coordinates semantic code retrieval, deterministic no-evidence abstention,
budget-bounded prompt assembly, synchronous and SSE-streaming local Ollama inference,
exact citation validation, and bounded-query PostgreSQL conversation CRUD.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from langchain_core.messages import BaseMessage
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.logging import get_logger
import app.database.session as db_session_mod
from app.models.conversation import Conversation, Message, SourceReference
from app.models.repository import Repository
from app.rag.llm_client import OllamaLlmClient
from app.rag.prompts import build_langchain_messages_with_budget
from app.rag.retriever import CodeRetriever, validate_citations
from app.rag.types import (
    CitationValidationResult,
    ConversationNotFoundError,
    LlmServiceError,
    RagInputError,
    RetrievedChunk,
)

logger = get_logger(__name__)

ABSTENTION_RESPONSE_TEXT = (
    "No relevant code evidence was found in the indexed repository snippets matching your query "
    "and filters. No answer was generated."
)


def _derive_conversation_title(question: str, max_chars: int = 120) -> str:
    """Create a clean readable conversation title from the opening user question."""
    collapsed = " ".join((question or "").split())
    if len(collapsed) <= max_chars:
        return collapsed or "Untitled Conversation"
    return collapsed[: max_chars - 3].rstrip() + "..."


def _format_sse(event: str, payload: Dict[str, Any]) -> str:
    """Encode an SSE frame using JSON payload serialization."""
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


def _chunk_to_source_dict(chunk: RetrievedChunk, *, ref_id: Optional[UUID] = None) -> Dict[str, Any]:
    return {
        "id": ref_id,
        "code_unit_id": chunk.code_unit_id,
        "rank": chunk.rank,
        "file_path": chunk.file_path,
        "language": chunk.language,
        "unit_type": chunk.unit_type,
        "symbol_name": chunk.symbol_name,
        "start_line": chunk.start_line,
        "end_line": chunk.end_line,
        "similarity_score": chunk.similarity_score,
        "snippet": chunk.snippet,
        "cited_in_answer": chunk.cited_in_answer,
        "included_in_prompt": chunk.included_in_prompt,
    }


def _chunk_provenance_key(chunk: RetrievedChunk) -> Tuple[Optional[UUID], int, str, int, int]:
    """Stable identity key pairing a retrieved CodeUnit span with its ranking slot."""
    return (chunk.code_unit_id, chunk.rank, chunk.file_path, chunk.start_line, chunk.end_line)


@dataclass(slots=True)
class PreparedRagStream:
    """Pre-validated retrieval + prompt (or deterministic abstention) state handed to SSE streaming."""

    repository_id: UUID
    repository_full_name: str
    conversation_id: Optional[UUID]
    question: str
    model_name: Optional[str]
    embedding_model: str
    retrieval_latency_ms: int
    chunks: List[RetrievedChunk]
    prompt_chunks: List[RetrievedChunk]
    messages: List[BaseMessage]
    abstained: bool = False
    grounded: bool = True
    user_id: Optional[UUID] = None


class RagService:
    """Facade orchestrating Phase 5 RAG retrieval, abstention, generation, streaming, and history CRUD."""

    def __init__(
        self,
        *,
        retriever: Optional[CodeRetriever] = None,
        llm_client: Optional[OllamaLlmClient] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.retriever = retriever or CodeRetriever()
        self.llm_client = llm_client or OllamaLlmClient()
        self._session_factory = session_factory

    def _get_session_factory(self) -> Callable[[], Any]:
        return self._session_factory or db_session_mod.AsyncSessionLocal

    async def _load_conversation_and_history(
        self,
        *,
        conversation_id: Optional[UUID],
        repository_id: UUID,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Conversation], List[Tuple[str, str]]]:
        """
        Validate conversation ownership and fetch ONLY the bounded trailing `N` messages
        from PostgreSQL (`ORDER BY created_at DESC, id DESC LIMIT N`) without materializing
        full conversation history in memory.
        """
        if conversation_id is None:
            return None, []

        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or (user_id is not None and conversation.user_id != user_id):
            raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")
        if conversation.repository_id != repository_id:
            raise RagInputError(
                "Conversation belongs to a different repository than the requested target."
            )

        history_limit = max(0, int(settings.rag_max_history_messages))
        if history_limit == 0:
            return conversation, []

        rows = (
            await db.execute(
                select(Message.role, Message.content)
                .where(Message.conversation_id == conversation.id)
                .order_by(desc(Message.created_at), desc(Message.id))
                .limit(history_limit)
            )
        ).all()
        history: List[Tuple[str, str]] = [(role, content) for role, content in reversed(rows)]
        return conversation, history

    async def _persist_turn(
        self,
        *,
        db: AsyncSession,
        repository_id: UUID,
        conversation_id: Optional[UUID],
        question: str,
        answer: str,
        model_name: str,
        embedding_model: str,
        latency_ms: int,
        prompt_tokens: Optional[int],
        completion_tokens: Optional[int],
        chunks: Sequence[RetrievedChunk],
        user_id: Optional[UUID] = None,
    ) -> Tuple[Conversation, Message, List[SourceReference]]:
        """Persist grounded Conversation, user Message, assistant Message, and verified SourceReferences."""
        now = datetime.now(timezone.utc)
        if conversation_id is not None:
            conversation = await db.get(Conversation, conversation_id)
            if conversation is None or (user_id is not None and conversation.user_id != user_id):
                raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")
            conversation.model_name = model_name
            conversation.embedding_model = embedding_model
            conversation.updated_at = now
        else:
            conversation = Conversation(
                user_id=user_id,
                repository_id=repository_id,
                title=_derive_conversation_title(question),
                model_name=model_name,
                embedding_model=embedding_model,
            )
            db.add(conversation)
            await db.flush()

        user_ts = now
        assistant_ts = now + timedelta(microseconds=1)

        user_msg = Message(
            conversation_id=conversation.id,
            role="user",
            content=question,
            retrieved_chunks_count=0,
            created_at=user_ts,
        )
        db.add(user_msg)
        await db.flush()

        assistant_msg = Message(
            conversation_id=conversation.id,
            role="assistant",
            content=answer,
            model_name=model_name,
            retrieved_chunks_count=len(chunks),
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            created_at=assistant_ts,
        )
        db.add(assistant_msg)
        await db.flush()

        saved_refs: List[SourceReference] = []
        for chunk in chunks:
            ref = SourceReference(
                message_id=assistant_msg.id,
                repository_id=repository_id,
                code_unit_id=chunk.code_unit_id,
                rank=chunk.rank,
                file_path=chunk.file_path,
                language=chunk.language,
                unit_type=chunk.unit_type,
                symbol_name=chunk.symbol_name,
                start_line=chunk.start_line,
                end_line=chunk.end_line,
                similarity_score=chunk.similarity_score,
                snippet=chunk.snippet,
                cited_in_answer=chunk.cited_in_answer,
                included_in_prompt=bool(chunk.included_in_prompt),
            )
            db.add(ref)
            saved_refs.append(ref)

        await db.commit()
        for ref in saved_refs:
            await db.refresh(ref)
        await db.refresh(assistant_msg)
        await db.refresh(conversation)
        return conversation, assistant_msg, saved_refs

    @staticmethod
    def _annotate_prompt_inclusion(
        retrieved_chunks: Sequence[RetrievedChunk],
        prompt_chunks: Sequence[RetrievedChunk],
    ) -> List[RetrievedChunk]:
        """Tag each retrieved chunk with whether it was actually included in LLM prompt messages."""
        prompt_keys = {_chunk_provenance_key(c) for c in prompt_chunks}
        return [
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
                cited_in_answer=False,
                included_in_prompt=(_chunk_provenance_key(chunk) in prompt_keys),
            )
            for chunk in retrieved_chunks
        ]

    @staticmethod
    def _finalize_turn_citations(
        *,
        answer_text: str,
        retrieved_chunks: Sequence[RetrievedChunk],
        prompt_chunks: Sequence[RetrievedChunk],
    ) -> CitationValidationResult:
        """
        Enforce strict citation provenance identically for REST and SSE:
        pass ONLY `prompt_chunks` (chunks physically embedded inside the LLM prompt)
        to `validate_citations()` so retrieved-but-excluded chunks can never be cited.
        """
        prompt_validation = validate_citations(answer_text, prompt_chunks)
        prompt_keys = {_chunk_provenance_key(c) for c in prompt_chunks}
        cited_prompt_keys = {
            _chunk_provenance_key(c)
            for c in prompt_validation.chunks
            if c.cited_in_answer
        }
        annotated_chunks = [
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
                cited_in_answer=(_chunk_provenance_key(chunk) in cited_prompt_keys),
                included_in_prompt=(_chunk_provenance_key(chunk) in prompt_keys),
            )
            for chunk in retrieved_chunks
        ]
        return CitationValidationResult(
            chunks=annotated_chunks,
            validated_citations=prompt_validation.validated_citations,
            rejected_citations=prompt_validation.rejected_citations,
            duplicate_citations_count=prompt_validation.duplicate_citations_count,
        )

    @staticmethod
    def _build_abstention_payload(
        *,
        repository_id: UUID,
        repository_full_name: str,
        conversation_id: Optional[UUID],
        question: str,
        embedding_model: str,
        retrieval_latency_ms: int,
    ) -> Dict[str, Any]:
        """Build standardized deterministic response when zero valid code evidence exists."""
        return {
            "conversation_id": conversation_id,
            "message_id": None,
            "repository_id": repository_id,
            "repository_full_name": repository_full_name,
            "question": question,
            "answer": ABSTENTION_RESPONSE_TEXT,
            "grounded": False,
            "abstained": True,
            "model_name": None,
            "embedding_model": embedding_model,
            "latency_ms": retrieval_latency_ms,
            "retrieval_latency_ms": retrieval_latency_ms,
            "generation_latency_ms": 0,
            "prompt_tokens": None,
            "completion_tokens": None,
            "validated_citations_count": 0,
            "rejected_citations": [],
            "sources": [],
        }

    async def retrieve_only(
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
    ) -> Dict[str, Any]:
        """Run semantic embedding retrieval against ChromaDB + PostgreSQL without invoking Ollama."""
        resolved_top_k = settings.rag_top_k if top_k is None else int(top_k)
        t0 = time.perf_counter()
        ret_kwargs: Dict[str, Any] = {}
        if user_id is not None:
            ret_kwargs["user_id"] = user_id
        repo, chunks, clean_query = await self.retriever.retrieve(
            repo_id=repo_id,
            query=query,
            db=db,
            top_k=resolved_top_k,
            language=language,
            unit_type=unit_type,
            min_similarity=min_similarity,
            **ret_kwargs,
        )
        retrieval_ms = max(0, int((time.perf_counter() - t0) * 1000))
        return {
            "repository_id": repo.id,
            "repository_full_name": repo.full_name,
            "query": clean_query,
            "embedding_model": self.retriever.embedding_service.model_name,
            "top_k": resolved_top_k,
            "retrieval_latency_ms": retrieval_ms,
            "chunks_count": len(chunks),
            "sources": [_chunk_to_source_dict(chunk) for chunk in chunks],
        }

    async def ask_question(
        self,
        *,
        repo_id: UUID,
        query: str,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        conversation_id: Optional[UUID] = None,
        top_k: Optional[int] = None,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        min_similarity: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Execute synchronous end-to-end RAG with deterministic no-evidence abstention:
          retrieve & PG-reconcile -> if empty, abstain without calling Ollama or persisting ->
          otherwise enforce combined context budget -> ChatOllama -> strict citation check -> persist.
        """
        t_total_start = time.perf_counter()
        t_ret_start = time.perf_counter()
        ret_kwargs: Dict[str, Any] = {}
        if user_id is not None:
            ret_kwargs["user_id"] = user_id
        repo, chunks, clean_query = await self.retriever.retrieve(
            repo_id=repo_id,
            query=query,
            db=db,
            top_k=top_k,
            language=language,
            unit_type=unit_type,
            min_similarity=min_similarity,
            **ret_kwargs,
        )
        retrieval_ms = max(0, int((time.perf_counter() - t_ret_start) * 1000))

        conversation, history = await self._load_conversation_and_history(
            conversation_id=conversation_id,
            repository_id=repo.id,
            db=db,
            user_id=user_id,
        )

        # Deterministic abstention before touching Ollama or saving an ungrounded turn
        if not chunks:
            logger.info(
                "rag_abstained_no_evidence",
                repo_id=str(repo.id),
                conversation_id=str(conversation.id) if conversation else None,
                retrieval_ms=retrieval_ms,
            )
            return self._build_abstention_payload(
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                conversation_id=conversation.id if conversation else None,
                question=clean_query,
                embedding_model=self.retriever.embedding_service.model_name,
                retrieval_latency_ms=retrieval_ms,
            )

        messages, included_chunks, _ = build_langchain_messages_with_budget(
            clean_query,
            chunks,
            history=history,
            num_ctx=self.llm_client.num_ctx,
            model_name=self.llm_client.model,
        )
        if not included_chunks:
            raise RagInputError(
                "No code evidence could fit inside the remaining model context budget."
            )

        t_gen_start = time.perf_counter()
        llm_resp = await self.llm_client.acomplete(messages)
        generation_ms = max(0, int((time.perf_counter() - t_gen_start) * 1000))
        total_ms = max(0, int((time.perf_counter() - t_total_start) * 1000))

        validation = self._finalize_turn_citations(
            answer_text=llm_resp.content,
            retrieved_chunks=chunks,
            prompt_chunks=included_chunks,
        )
        verified_chunks = validation.chunks
        rejected_list = [c.raw_text for c in validation.rejected_citations]
        if rejected_list:
            logger.warning(
                "rag_rejected_invalid_citations",
                repo_id=str(repo.id),
                rejected_count=len(rejected_list),
                rejected=rejected_list[:10],
            )

        saved_conv, saved_msg, saved_refs = await self._persist_turn(
            db=db,
            repository_id=repo.id,
            conversation_id=conversation.id if conversation else None,
            question=clean_query,
            answer=llm_resp.content,
            model_name=llm_resp.model_name,
            embedding_model=self.retriever.embedding_service.model_name,
            latency_ms=total_ms,
            prompt_tokens=llm_resp.prompt_tokens,
            completion_tokens=llm_resp.completion_tokens,
            chunks=verified_chunks,
            user_id=user_id,
        )

        logger.info(
            "rag_ask_completed",
            repo_id=str(repo.id),
            conversation_id=str(saved_conv.id),
            model=llm_resp.model_name,
            chunks=len(verified_chunks),
            validated_citations=len(validation.validated_citations),
            rejected_citations=len(rejected_list),
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            latency_ms=total_ms,
        )

        return {
            "conversation_id": saved_conv.id,
            "message_id": saved_msg.id,
            "repository_id": repo.id,
            "repository_full_name": repo.full_name,
            "question": clean_query,
            "answer": llm_resp.content,
            "grounded": True,
            "abstained": False,
            "model_name": llm_resp.model_name,
            "embedding_model": self.retriever.embedding_service.model_name,
            "latency_ms": total_ms,
            "retrieval_latency_ms": retrieval_ms,
            "generation_latency_ms": generation_ms,
            "prompt_tokens": llm_resp.prompt_tokens,
            "completion_tokens": llm_resp.completion_tokens,
            "validated_citations_count": len(validation.validated_citations),
            "rejected_citations": rejected_list,
            "sources": [
                _chunk_to_source_dict(chunk, ref_id=ref.id)
                for chunk, ref in zip(verified_chunks, saved_refs)
            ],
        }

    async def prepare_stream(
        self,
        *,
        repo_id: UUID,
        query: str,
        db: AsyncSession,
        user_id: Optional[UUID] = None,
        conversation_id: Optional[UUID] = None,
        top_k: Optional[int] = None,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        min_similarity: Optional[float] = None,
    ) -> PreparedRagStream:
        """
        Pre-validate repo/conversation, retrieve chunks, and build budget-safe messages
        (or prepare deterministic abstention) before opening the SSE response.
        """
        t_ret_start = time.perf_counter()
        ret_kwargs: Dict[str, Any] = {}
        if user_id is not None:
            ret_kwargs["user_id"] = user_id
        repo, chunks, clean_query = await self.retriever.retrieve(
            repo_id=repo_id,
            query=query,
            db=db,
            top_k=top_k,
            language=language,
            unit_type=unit_type,
            min_similarity=min_similarity,
            **ret_kwargs,
        )
        retrieval_ms = max(0, int((time.perf_counter() - t_ret_start) * 1000))

        conversation, history = await self._load_conversation_and_history(
            conversation_id=conversation_id,
            repository_id=repo.id,
            db=db,
            user_id=user_id,
        )

        if not chunks:
            logger.info(
                "rag_stream_abstained_no_evidence",
                repo_id=str(repo.id),
                conversation_id=str(conversation.id) if conversation else None,
                retrieval_ms=retrieval_ms,
            )
            return PreparedRagStream(
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                conversation_id=conversation.id if conversation else None,
                question=clean_query,
                model_name=None,
                embedding_model=self.retriever.embedding_service.model_name,
                retrieval_latency_ms=retrieval_ms,
                chunks=[],
                prompt_chunks=[],
                messages=[],
                abstained=True,
                grounded=False,
                user_id=user_id,
            )

        messages, included_chunks, _ = build_langchain_messages_with_budget(
            clean_query,
            chunks,
            history=history,
            num_ctx=self.llm_client.num_ctx,
            model_name=self.llm_client.model,
        )
        if not included_chunks:
            raise RagInputError(
                "No code evidence could fit inside the remaining model context budget."
            )

        annotated_retrieved = self._annotate_prompt_inclusion(chunks, included_chunks)
        return PreparedRagStream(
            repository_id=repo.id,
            repository_full_name=repo.full_name,
            conversation_id=conversation.id if conversation else None,
            question=clean_query,
            model_name=self.llm_client.model,
            embedding_model=self.retriever.embedding_service.model_name,
            retrieval_latency_ms=retrieval_ms,
            chunks=annotated_retrieved,
            prompt_chunks=list(included_chunks),
            messages=messages,
            abstained=False,
            grounded=True,
            user_id=user_id,
        )

    async def iter_sse_events(self, prepared: PreparedRagStream) -> AsyncIterator[str]:
        """
        Emit SSE frames (`metadata`, optional `token`, terminal `done` or `error`).
        If `prepared.abstained` is True, deterministically emits the non-grounded
        abstention frame without invoking Ollama or persisting any DB turn.
        """
        if prepared.abstained:
            yield _format_sse(
                "metadata",
                {
                    "conversation_id": str(prepared.conversation_id) if prepared.conversation_id else None,
                    "repository_id": str(prepared.repository_id),
                    "repository_full_name": prepared.repository_full_name,
                    "grounded": False,
                    "abstained": True,
                    "model_name": None,
                    "embedding_model": prepared.embedding_model,
                    "retrieval_latency_ms": prepared.retrieval_latency_ms,
                    "sources": [],
                },
            )
            yield _format_sse(
                "done",
                {
                    "conversation_id": str(prepared.conversation_id) if prepared.conversation_id else None,
                    "message_id": None,
                    "repository_id": str(prepared.repository_id),
                    "repository_full_name": prepared.repository_full_name,
                    "question": prepared.question,
                    "answer": ABSTENTION_RESPONSE_TEXT,
                    "grounded": False,
                    "abstained": True,
                    "model_name": None,
                    "embedding_model": prepared.embedding_model,
                    "latency_ms": prepared.retrieval_latency_ms,
                    "retrieval_latency_ms": prepared.retrieval_latency_ms,
                    "generation_latency_ms": 0,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "validated_citations_count": 0,
                    "rejected_citations": [],
                    "sources": [],
                },
            )
            return

        t_gen_start = time.perf_counter()
        yield _format_sse(
            "metadata",
            {
                "conversation_id": str(prepared.conversation_id) if prepared.conversation_id else None,
                "repository_id": str(prepared.repository_id),
                "repository_full_name": prepared.repository_full_name,
                "grounded": True,
                "abstained": False,
                "model_name": prepared.model_name,
                "embedding_model": prepared.embedding_model,
                "retrieval_latency_ms": prepared.retrieval_latency_ms,
                "sources": [_chunk_to_source_dict(c) for c in prepared.chunks],
            },
        )

        collected_tokens: List[str] = []
        prompt_tokens: Optional[int] = None
        completion_tokens: Optional[int] = None
        resolved_model = prepared.model_name or self.llm_client.model

        try:
            async for delta in self.llm_client.astream(prepared.messages):
                if delta.model_name:
                    resolved_model = delta.model_name
                if delta.token:
                    collected_tokens.append(delta.token)
                    yield _format_sse("token", {"token": delta.token})
                if delta.done:
                    prompt_tokens = delta.prompt_tokens
                    completion_tokens = delta.completion_tokens
        except asyncio.CancelledError:
            logger.info("rag_stream_cancelled", repo_id=str(prepared.repository_id))
            raise
        except LlmServiceError as llm_err:
            yield _format_sse("error", {"detail": str(llm_err)})
            return
        except Exception as exc:
            logger.error("rag_stream_unexpected_error", error=str(exc))
            yield _format_sse("error", {"detail": "Streaming generation failed unexpectedly."})
            return

        answer_text = "".join(collected_tokens).strip()
        if not answer_text:
            yield _format_sse("error", {"detail": "Local LLM returned an empty streamed response."})
            return

        generation_ms = max(0, int((time.perf_counter() - t_gen_start) * 1000))
        total_ms = prepared.retrieval_latency_ms + generation_ms
        validation = self._finalize_turn_citations(
            answer_text=answer_text,
            retrieved_chunks=prepared.chunks,
            prompt_chunks=prepared.prompt_chunks,
        )
        verified_chunks = validation.chunks
        rejected_list = [c.raw_text for c in validation.rejected_citations]

        session_factory = self._get_session_factory()
        async with session_factory() as stream_db:
            try:
                saved_conv, saved_msg, saved_refs = await self._persist_turn(
                    db=stream_db,
                    repository_id=prepared.repository_id,
                    conversation_id=prepared.conversation_id,
                    question=prepared.question,
                    answer=answer_text,
                    model_name=resolved_model,
                    embedding_model=prepared.embedding_model,
                    latency_ms=total_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    chunks=verified_chunks,
                    user_id=prepared.user_id,
                )
            except Exception:
                await stream_db.rollback()
                logger.exception("rag_stream_persist_failed", repo_id=str(prepared.repository_id))
                yield _format_sse("error", {"detail": "Failed to save completed conversation message."})
                return

        yield _format_sse(
            "done",
            {
                "conversation_id": str(saved_conv.id),
                "message_id": str(saved_msg.id),
                "repository_id": str(prepared.repository_id),
                "repository_full_name": prepared.repository_full_name,
                "question": prepared.question,
                "answer": answer_text,
                "grounded": True,
                "abstained": False,
                "model_name": resolved_model,
                "embedding_model": prepared.embedding_model,
                "latency_ms": total_ms,
                "retrieval_latency_ms": prepared.retrieval_latency_ms,
                "generation_latency_ms": generation_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "validated_citations_count": len(validation.validated_citations),
                "rejected_citations": rejected_list,
                "sources": [
                    _chunk_to_source_dict(chunk, ref_id=ref.id)
                    for chunk, ref in zip(verified_chunks, saved_refs)
                ],
            },
        )

    @staticmethod
    async def list_conversations(
        db: AsyncSession,
        *,
        repository_id: Optional[UUID] = None,
        user_id: Optional[UUID] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List stored conversations ordered by most recently updated."""
        stmt = (
            select(
                Conversation,
                Repository.full_name.label("repo_full_name"),
                func.count(Message.id).label("msg_count"),
            )
            .outerjoin(Repository, Conversation.repository_id == Repository.id)
            .outerjoin(Message, Conversation.id == Message.conversation_id)
            .group_by(Conversation.id, Repository.full_name)
            .order_by(desc(Conversation.updated_at))
            .limit(max(1, min(int(limit), 200)))
        )
        if user_id is not None:
            stmt = stmt.where(Conversation.user_id == user_id)
        if repository_id is not None:
            stmt = stmt.where(Conversation.repository_id == repository_id)

        rows = (await db.execute(stmt)).all()
        return [
            {
                "id": conv.id,
                "repository_id": conv.repository_id,
                "repository_full_name": repo_full_name,
                "title": conv.title,
                "model_name": conv.model_name,
                "embedding_model": conv.embedding_model,
                "message_count": int(msg_count or 0),
                "created_at": conv.created_at,
                "updated_at": conv.updated_at,
            }
            for conv, repo_full_name, msg_count in rows
        ]

    @staticmethod
    async def get_conversation_detail(
        conversation_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> Dict[str, Any]:
        """Return full conversation details including ordered messages and source citations."""
        stmt = (
            select(Conversation)
            .options(
                selectinload(Conversation.repository),
                selectinload(Conversation.messages).selectinload(Message.source_references),
            )
            .where(Conversation.id == conversation_id)
        )
        if user_id is not None:
            stmt = stmt.where(Conversation.user_id == user_id)
        conv = (await db.execute(stmt)).scalar_one_or_none()
        if conv is None:
            raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")

        ordered_msgs = sorted(conv.messages, key=lambda m: m.created_at)
        return {
            "id": conv.id,
            "repository_id": conv.repository_id,
            "repository_full_name": conv.repository.full_name if conv.repository else None,
            "title": conv.title,
            "model_name": conv.model_name,
            "embedding_model": conv.embedding_model,
            "message_count": len(ordered_msgs),
            "created_at": conv.created_at,
            "updated_at": conv.updated_at,
            "messages": [
                {
                    "id": msg.id,
                    "role": msg.role,
                    "content": msg.content,
                    "model_name": msg.model_name,
                    "retrieved_chunks_count": msg.retrieved_chunks_count,
                    "latency_ms": msg.latency_ms,
                    "prompt_tokens": msg.prompt_tokens,
                    "completion_tokens": msg.completion_tokens,
                    "created_at": msg.created_at,
                    "sources": [
                        {
                            "id": ref.id,
                            "code_unit_id": ref.code_unit_id,
                            "rank": ref.rank,
                            "file_path": ref.file_path,
                            "language": ref.language,
                            "unit_type": ref.unit_type,
                            "symbol_name": ref.symbol_name,
                            "start_line": ref.start_line,
                            "end_line": ref.end_line,
                            "similarity_score": ref.similarity_score,
                            "snippet": ref.snippet,
                            "cited_in_answer": ref.cited_in_answer,
                            "included_in_prompt": ref.included_in_prompt,
                        }
                        for ref in sorted(msg.source_references, key=lambda r: r.rank)
                    ],
                }
                for msg in ordered_msgs
            ],
        }

    @staticmethod
    async def delete_conversation(
        conversation_id: UUID,
        db: AsyncSession,
        *,
        user_id: Optional[UUID] = None,
    ) -> None:
        """Delete a conversation and cascade delete its messages and source references."""
        conv = await db.get(Conversation, conversation_id)
        if conv is None or (user_id is not None and conv.user_id != user_id):
            raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.")
        await db.delete(conv)
        await db.commit()
