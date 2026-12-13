"""
RepoMind Agents – Sanitization & Boundary Protection (Phase 6)
===============================================================
Hardens agent inputs, tool arguments, tool outputs, and source metadata against
delimiter/role injection (`<developer>`, `</code_context>`, ChatML control tokens),
spoofed `[Source N]` citations, and bidirectional override characters including
`U+061C` (Arabic Letter Mark), closing the Phase 5.1 metadata sanitizer gap
cleanly inside the Phase 6 agent layer without modifying Phase 5.1 contracts.
"""

import re
from typing import Any, Dict, Optional

from app.rag.prompts import (
    _redact_prompt_boundary_tokens,
    sanitize_fence_language,
    sanitize_untrusted_code_text,
    sanitize_untrusted_metadata,
)

# Explicitly strips U+061C (Arabic Letter Mark) alongside standard bidi/zero-width overrides
_AGENT_BIDI_EXTRA_RE = re.compile(r"[\u061c\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_PATH_TRAVERSAL_RE = re.compile(r"(?:^|/)\.\.(?:/|$)")
_SENSITIVE_ERROR_RE = re.compile(
    r"(?:postgresql(?:\+\w+)?://\S+|https?://\S+|"
    r"[A-Za-z]:\\[^\s'\"]+|/(?:home|Users|var|etc|app|opt|tmp)/[^\s'\"]+|"
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER)\s+.+\s+(?:FROM|INTO|TABLE)\b|"
    r"traceback \(most recent call last\)|gh[pousr]_[A-Za-z0-9_]+|bearer\s+\S+)",
    re.IGNORECASE,
)


def strip_agent_bidi_controls(text: str) -> str:
    """Remove U+061C and standard invisible/bidi formatting characters."""
    return _AGENT_BIDI_EXTRA_RE.sub("", text or "")


def sanitize_agent_metadata(
    value: Optional[str],
    *,
    max_len: int = 160,
    default: str = "",
) -> str:
    """
    Sanitize repository-derived metadata (file paths, symbol names, tool names/summaries)
    using Phase 5.1 structural metadata protection plus explicit `U+061C` removal.
    """
    cleaned = strip_agent_bidi_controls(str(value or ""))
    return sanitize_untrusted_metadata(cleaned, max_len=max_len, default=default)


def sanitize_agent_code_text(text: str, *, max_chars: int = 4000) -> str:
    """
    Sanitize untrusted code/text retrieved by agent tools and enforce strict character bounds
    before inserting it into agent prompts or persisting summaries.
    """
    cleaned = strip_agent_bidi_controls(text or "")
    safe = sanitize_untrusted_code_text(cleaned)
    if max_chars > 64 and len(safe) > max_chars:
        half = (max_chars - 36) // 2
        safe = (
            f"{safe[:half]}\n"
            "... [truncated for agent context safety] ...\n"
            f"{safe[-half:]}"
        )
    elif len(safe) > max_chars:
        safe = safe[:max_chars]
    return safe


def sanitize_agent_query(text: str, *, max_chars: int = 4000) -> str:
    """Sanitize natural-language agent query strings while preserving developer intent."""
    cleaned = strip_agent_bidi_controls(text or "")
    cleaned = _redact_prompt_boundary_tokens(cleaned, "[tag-redacted]").strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
    return cleaned


def validate_safe_repo_path(raw_path: str) -> Optional[str]:
    """
    Normalize a requested repository-relative path and reject traversal, Windows drive
    letters, null bytes, or control characters before querying PostgreSQL.
    """
    if not isinstance(raw_path, str):
        return None
    stripped = strip_agent_bidi_controls(raw_path).replace("\\", "/").strip()
    if not stripped or "\x00" in stripped:
        return None
    if stripped.startswith("/") or (len(stripped) >= 2 and stripped[1] == ":"):
        return None
    if _PATH_TRAVERSAL_RE.search(stripped):
        return None
    while "//" in stripped:
        stripped = stripped.replace("//", "/")
    return stripped.strip("/")


def sanitize_tool_args_for_log(tool_args: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize serialized tool arguments prior to writing AgentStepLog JSON to PostgreSQL."""
    safe_args: Dict[str, Any] = {}
    for k, v in (tool_args or {}).items():
        clean_k = sanitize_agent_metadata(str(k), max_len=64, default="arg")
        if isinstance(v, (int, float, bool)) or v is None:
            safe_args[clean_k] = v
        else:
            safe_args[clean_k] = sanitize_agent_metadata(str(v), max_len=240, default="")
    return safe_args


def sanitize_public_text(raw: Optional[str], *, max_len: int = 240, fallback: str = "Internal agent execution error.") -> str:
    """Redact credentials, SQL statements, DSNs, URLs, paths, and stack traces from public text."""
    text = strip_agent_bidi_controls(str(raw or ""))
    text = " ".join(text.splitlines()).strip()
    if not text or _SENSITIVE_ERROR_RE.search(text):
        return fallback
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "..."
    return text


def sanitize_public_error(exc: BaseException, *, is_timeout: Optional[bool] = None) -> str:
    """
    Map internal/domain exceptions strictly to safe public error messages for SSE, HTTP
    responses, and persisted `AgentRun.error_message` without leaking SQL, DSNs, paths,
    credentials, stack traces, or raw tool outputs.
    """
    import asyncio

    # Lazy-resolved class names to avoid circular imports while keeping clean category mapping
    cls_name = type(exc).__name__

    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "Agent execution was cancelled."
    if is_timeout is True or isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "Agent execution timed out."
    if cls_name == "LlmServiceError":
        if getattr(exc, "is_timeout", False):
            return "Local LLM generation timed out."
        raw_l = str(exc or "").lower()
        if "not available" in raw_l or "ollama pull" in raw_l:
            return "Configured local Ollama model is unavailable."
        if "unavailable" in raw_l or "ollama serve" in raw_l:
            return "Local Ollama service is unavailable."
        return "Local LLM generation failed."
    if cls_name == "AgentRunBusyError":
        return "Cannot delete an active agent run while execution is still running."
    if cls_name == "RepositoryBusyError":
        return "Repository is currently busy with another operation; retry shortly."
    if cls_name == "RepositoryNotFoundError":
        return "Target repository was not found."
    if cls_name == "AgentRunNotFoundError":
        return "Requested agent run was not found."
    if cls_name == "RepositoryInvalidStateError":
        return "Repository analysis and embeddings must complete before running agents."
    if cls_name == "RagInputError":
        return sanitize_public_text(
            str(exc), max_len=200, fallback="Invalid agent request parameters."
        )
    if cls_name in {"EmbeddingError", "VectorStoreError"}:
        return "Embedding service or vector database is unavailable."
    if cls_name == "ToolQuotaExceededError":
        return "Agent tool execution quota reached."
    return "Internal agent execution error."


__all__ = [
    "sanitize_agent_code_text",
    "sanitize_agent_metadata",
    "sanitize_agent_query",
    "sanitize_fence_language",
    "sanitize_public_error",
    "sanitize_public_text",
    "sanitize_tool_args_for_log",
    "strip_agent_bidi_controls",
    "validate_safe_repo_path",
]
