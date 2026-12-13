"""
RepoMind Agents – Read-Only PostgreSQL & ChromaDB Repository Toolkit (Phase 6)
================================================================================
Provides strict `repo_id`-scoped, read-only tools for Phase 6 LangGraph agents:
  - `search_code`: Semantic vector retrieval via Phase 5 `CodeRetriever` (PostgreSQL reconciled)
  - `list_files`: Bounded file-tree listing from PostgreSQL `RepositoryFile`
  - `get_file_content`: Line-windowed source slice from PostgreSQL `RepositoryFile` + matching `CodeUnit`
  - `get_code_structure`: AST summary & bounded `CodeUnit` listing via Phase 3 `CodeIntelligenceService`

Security Guarantees:
  - Zero host-filesystem reads, writes, shell calls, or network calls.
  - Repository UUID (`repo_id`) is server-bound and immutable across tool calls.
  - All returned paths, symbols, and file bodies pass `sanitizer.py` (`U+061C` + tag/delimiter hardening).
  - Hard per-run tool-call quota (`max_tool_calls`) and per-output char caps prevent runaway resource use.
"""

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.sanitizer import (
    sanitize_agent_code_text,
    sanitize_agent_metadata,
    sanitize_tool_args_for_log,
    validate_safe_repo_path,
)
from app.core.config import settings
from app.core.logging import get_logger
from app.models.code_unit import CodeUnit
from app.models.repository import Repository, RepositoryFile
from app.rag.retriever import CodeRetriever
from app.rag.types import RetrievedChunk
from app.services.code_intelligence_service import CodeIntelligenceService
from app.services.concurrency import (
    DELETING_REPOSITORY_STATUSES,
    RepositoryBusyError,
    RepositoryNotFoundError,
)

logger = get_logger(__name__)


class ToolQuotaExceededError(Exception):
    """Raised when an agent run reaches its configured `AGENT_MAX_TOOL_CALLS` limit."""


class AgentToolkit:
    """
    Bounded read-only repository toolkit parameterized cleanly on a single `repo_id`.
    Reuses Phase 3–5 services without duplicating storage or validation logic.
    """

    ALLOWED_TOOLS = frozenset(
        {"search_code", "list_files", "get_file_content", "get_code_structure"}
    )

    def __init__(
        self,
        *,
        repo: Repository,
        db: AsyncSession,
        retriever: Optional[CodeRetriever] = None,
        max_tool_calls: Optional[int] = None,
        max_output_chars: Optional[int] = None,
    ) -> None:
        self.repo = repo
        self.repo_id = repo.id
        self.db = db
        self.retriever = retriever or CodeRetriever()
        self.max_tool_calls = int(
            settings.agent_max_tool_calls if max_tool_calls is None else max_tool_calls
        )
        self.max_output_chars = int(
            settings.agent_max_tool_output_chars if max_output_chars is None else max_output_chars
        )
        self.tool_calls_count = 0

    def _consume_quota(self, tool_name: str) -> None:
        if tool_name not in self.ALLOWED_TOOLS:
            raise ValueError(f"Unsupported read-only agent tool: {tool_name!r}")
        if self.tool_calls_count >= self.max_tool_calls:
            raise ToolQuotaExceededError(
                f"Agent tool budget exhausted ({self.max_tool_calls} max calls per run)."
            )
        self.tool_calls_count += 1

    async def _ensure_repo_active(self) -> None:
        """
        Verify the target repository still exists in PostgreSQL and has not moved into
        a deletion state before executing a read-only repository tool.
        """
        execute_fn = getattr(self.db, "execute", None)
        if not callable(execute_fn):
            return
        res = await execute_fn(
            select(Repository.status).where(Repository.id == self.repo_id)
        )
        repo_status = res.scalar_one_or_none()
        if repo_status is None:
            raise RepositoryNotFoundError(
                f"Repository '{self.repo_id}' no longer exists."
            )
        if repo_status in DELETING_REPOSITORY_STATUSES:
            raise RepositoryBusyError(
                "Repository is currently being deleted; agent tool execution aborted."
            )

    async def release_read_snapshot(self) -> None:
        """
        Close any open read-only PostgreSQL transaction snapshot held by `self.db`
        before long-running inference steps without expiring caller `identity_map` state.
        """
        in_tx = getattr(self.db, "in_transaction", None)
        if callable(in_tx) and not in_tx():
            return
        commit_fn = getattr(self.db, "commit", None)
        if callable(commit_fn):
            await commit_fn()
            return
        rollback_fn = getattr(self.db, "rollback", None)
        if callable(rollback_fn):
            await rollback_fn()

    async def search_code(
        self,
        *,
        query: str,
        top_k: int = 5,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        exclude_docstrings: bool = False,
        min_similarity: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Search indexed code units via semantic similarity reconciled strictly against PostgreSQL."""
        started = time.perf_counter()
        self._consume_quota("search_code")
        await self._ensure_repo_active()

        capped_k = max(1, min(int(top_k), 12))
        overfetch_k = min(20, capped_k * 2 if exclude_docstrings else capped_k)

        _, raw_chunks, clean_query = await self.retriever.retrieve(
            repo_id=self.repo_id,
            query=query,
            db=self.db,
            top_k=overfetch_k,
            language=language,
            unit_type=unit_type,
            min_similarity=min_similarity,
        )

        selected: List[RetrievedChunk] = []
        for ch in raw_chunks:
            if exclude_docstrings and ch.unit_type == "docstring":
                continue
            selected.append(ch)
            if len(selected) >= capped_k:
                break

        # Fall back to raw hits if everything retrieved was docstring so caller doesn't lose real files
        if exclude_docstrings and not selected and raw_chunks:
            selected = list(raw_chunks[:capped_k])

        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        return {
            "tool": "search_code",
            "args": sanitize_tool_args_for_log(
                {
                    "query": clean_query,
                    "top_k": capped_k,
                    "language": language,
                    "unit_type": unit_type,
                    "exclude_docstrings": exclude_docstrings,
                }
            ),
            "chunks": selected,
            "latency_ms": elapsed_ms,
            "summary": f"Retrieved {len(selected)} PostgreSQL-verified code chunk(s).",
        }

    async def list_files(
        self,
        *,
        path_prefix: Optional[str] = None,
        language: Optional[str] = None,
        include_ignored: bool = False,
        limit: int = 80,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List repository-relative files ingested in PostgreSQL (zero host filesystem access)."""
        started = time.perf_counter()
        self._consume_quota("list_files")
        await self._ensure_repo_active()

        clean_prefix: Optional[str] = None
        if path_prefix and path_prefix.strip():
            clean_prefix = validate_safe_repo_path(path_prefix)
            if clean_prefix is None:
                return {
                    "tool": "list_files",
                    "args": sanitize_tool_args_for_log({"path_prefix": path_prefix}),
                    "files": [],
                    "total_matching": 0,
                    "latency_ms": 0,
                    "summary": "Rejected unsafe path_prefix filter.",
                }

        capped_limit = max(1, min(int(limit), 100))
        safe_offset = max(0, int(offset))

        filters = [RepositoryFile.repository_id == self.repo_id]
        if not include_ignored:
            filters.append(RepositoryFile.is_ignored.is_(False))
        if language and language.strip():
            filters.append(RepositoryFile.language == language.strip().lower())
        if clean_prefix:
            filters.append(RepositoryFile.path.startswith(clean_prefix))

        total = int(
            (
                await self.db.execute(select(func.count(RepositoryFile.id)).where(*filters))
            ).scalar()
            or 0
        )

        rows = (
            await self.db.execute(
                select(
                    RepositoryFile.path,
                    RepositoryFile.language,
                    RepositoryFile.size_bytes,
                    RepositoryFile.is_binary,
                    RepositoryFile.parse_status,
                )
                .where(*filters)
                .order_by(RepositoryFile.path.asc())
                .limit(capped_limit)
                .offset(safe_offset)
            )
        ).all()

        files: List[Dict[str, Any]] = []
        modules: Dict[str, int] = {}
        for row_path, row_lang, size_b, is_bin, p_status in rows:
            safe_path = sanitize_agent_metadata(str(row_path), max_len=240, default="")
            if not safe_path:
                continue
            top_dir = safe_path.split("/", 1)[0] if "/" in safe_path else "(root)"
            modules[top_dir] = modules.get(top_dir, 0) + 1
            files.append(
                {
                    "path": safe_path,
                    "language": row_lang,
                    "size_bytes": int(size_b or 0),
                    "is_binary": bool(is_bin),
                    "parse_status": p_status,
                }
            )

        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        return {
            "tool": "list_files",
            "args": sanitize_tool_args_for_log(
                {"path_prefix": clean_prefix, "language": language, "limit": capped_limit, "offset": safe_offset}
            ),
            "files": files,
            "modules_summary": modules,
            "total_matching": total,
            "latency_ms": elapsed_ms,
            "summary": f"Listed {len(files)} of {total} ingested file(s) across {len(modules)} module(s).",
        }

    async def get_file_content(
        self,
        *,
        file_path: str,
        start_line: int = 1,
        end_line: int = 120,
    ) -> Dict[str, Any]:
        """
        Retrieve a bounded line-numbered slice from an ingested PostgreSQL `RepositoryFile`
        and package it as a PostgreSQL-verified `RetrievedChunk` for grounded citations.
        """
        started = time.perf_counter()
        self._consume_quota("get_file_content")
        await self._ensure_repo_active()

        norm_path = validate_safe_repo_path(file_path)
        if not norm_path:
            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            return {
                "tool": "get_file_content",
                "args": sanitize_tool_args_for_log({"file_path": file_path}),
                "chunk": None,
                "found": False,
                "latency_ms": elapsed_ms,
                "summary": "Rejected unsafe or invalid repository path.",
            }

        repo_file = (
            await self.db.execute(
                select(RepositoryFile).where(
                    RepositoryFile.repository_id == self.repo_id,
                    RepositoryFile.path == norm_path,
                )
            )
        ).scalar_one_or_none()

        if repo_file is None or repo_file.is_binary or repo_file.content is None:
            elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
            return {
                "tool": "get_file_content",
                "args": sanitize_tool_args_for_log({"file_path": norm_path}),
                "chunk": None,
                "found": False,
                "latency_ms": elapsed_ms,
                "summary": f"File '{norm_path}' unavailable or binary/empty.",
            }

        lines = repo_file.content.splitlines()
        total_lines = max(1, len(lines))
        s_line = max(1, min(int(start_line), total_lines))
        # Enforce <= 160 lines per slice to respect OLLAMA_NUM_CTX
        e_line = max(s_line, min(int(end_line), s_line + 159, total_lines))
        sliced_text = "\n".join(lines[s_line - 1 : e_line])
        bounded_text = sanitize_agent_code_text(sliced_text, max_chars=self.max_output_chars)

        matching_unit = (
            await self.db.execute(
                select(CodeUnit)
                .where(
                    CodeUnit.repository_id == self.repo_id,
                    CodeUnit.file_id == repo_file.id,
                    CodeUnit.start_line <= e_line,
                    CodeUnit.end_line >= s_line,
                )
                .order_by(CodeUnit.start_line.asc())
                .limit(1)
            )
        ).scalar_one_or_none()

        # When slice encloses or matches an exact AST CodeUnit cleanly, prefer exact unit metadata;
        # otherwise use verified PostgreSQL RepositoryFile line boundaries for citation validation.
        if (
            matching_unit is not None
            and s_line == int(matching_unit.start_line)
            and e_line == int(matching_unit.end_line)
        ):
            unit_id = matching_unit.id
            symbol_name = str(matching_unit.qualified_name or matching_unit.name or norm_path)
            u_type = str(matching_unit.unit_type)
        else:
            unit_id = matching_unit.id if matching_unit is not None else None
            symbol_name = f"{norm_path}:{s_line}-{e_line}"
            u_type = "file_slice"

        chunk = RetrievedChunk(
            rank=1,
            code_unit_id=unit_id,
            file_path=norm_path,
            language=str(repo_file.language or "text"),
            unit_type=u_type,
            symbol_name=symbol_name,
            start_line=s_line,
            end_line=e_line,
            similarity_score=1.0,
            distance=0.0,
            document=bounded_text,
            snippet=bounded_text,
            cited_in_answer=False,
            included_in_prompt=False,
        )
        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        return {
            "tool": "get_file_content",
            "args": sanitize_tool_args_for_log(
                {"file_path": norm_path, "start_line": s_line, "end_line": e_line}
            ),
            "chunk": chunk,
            "found": True,
            "latency_ms": elapsed_ms,
            "summary": f"Loaded {norm_path}:{s_line}-{e_line} from PostgreSQL.",
        }

    async def get_code_structure(
        self,
        *,
        file_path: Optional[str] = None,
        language: Optional[str] = None,
        unit_type: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Inspect AST structural metrics and CodeUnit symbols from Phase 3 CodeIntelligenceService."""
        started = time.perf_counter()
        self._consume_quota("get_code_structure")
        await self._ensure_repo_active()

        clean_path: Optional[str] = None
        if file_path and file_path.strip():
            clean_path = validate_safe_repo_path(file_path)
            if clean_path is None:
                return {
                    "tool": "get_code_structure",
                    "args": sanitize_tool_args_for_log({"file_path": file_path}),
                    "analysis_summary": {},
                    "units": [],
                    "latency_ms": 0,
                    "summary": "Rejected unsafe file_path filter.",
                }

        capped_limit = max(1, min(int(limit), 100))
        summary = await CodeIntelligenceService.get_analysis_summary(
            repo_id=self.repo_id, repo=self.repo, db=self.db
        )
        units_res = await CodeIntelligenceService.get_repository_code_units(
            repo_id=self.repo_id,
            db=self.db,
            language=language.strip().lower() if language else None,
            unit_type=unit_type.strip().lower() if unit_type else None,
            file_path=clean_path,
            limit=capped_limit,
            offset=0,
        )

        sanitized_units: List[Dict[str, Any]] = []
        for u in units_res["items"]:
            sanitized_units.append(
                {
                    "id": str(u.id),
                    "file_path": sanitize_agent_metadata(u.file_path, max_len=160),
                    "language": sanitize_agent_metadata(u.language, max_len=32),
                    "unit_type": sanitize_agent_metadata(u.unit_type, max_len=32),
                    "symbol_name": sanitize_agent_metadata(u.qualified_name or u.name or "", max_len=120),
                    "start_line": int(u.start_line),
                    "end_line": int(u.end_line),
                }
            )

        elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
        return {
            "tool": "get_code_structure",
            "args": sanitize_tool_args_for_log(
                {"file_path": clean_path, "language": language, "unit_type": unit_type, "limit": capped_limit}
            ),
            "analysis_summary": {
                "total_files": summary["total_files"],
                "parsed_files": summary["parsed_files"],
                "total_code_units": summary["total_code_units"],
                "languages": summary["languages"],
                "unit_types": summary["unit_types"],
            },
            "units": sanitized_units,
            "latency_ms": elapsed_ms,
            "summary": f"Loaded AST summary ({summary['total_code_units']} units) and {len(sanitized_units)} symbol(s).",
        }
