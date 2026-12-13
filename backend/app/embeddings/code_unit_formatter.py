"""
RepoMind Embeddings – Code Unit Formatting & Eligibility Rules (Phase 4)
=========================================================================
Transforms Phase 3 AST-extracted CodeUnit records into bounded, structured
plain-text inputs and safe ChromaDB scalar metadata without executing code
or storing sensitive credentials.
"""

from typing import Any, Dict, Optional, Tuple
from uuid import UUID

ELIGIBLE_UNIT_TYPES = frozenset({"function", "class", "method", "import", "docstring"})


def stable_vector_id(unit_id: UUID | str) -> str:
    """
    Validate and normalize a PostgreSQL CodeUnit UUID as the deterministic ChromaDB ID.
    Maintains a strict 1:1 link between ChromaDB vectors and PostgreSQL code_units.
    """
    try:
        return str(UUID(str(unit_id)))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid CodeUnit identifier for vector ID: {unit_id!r}") from exc


def is_code_unit_eligible(
    unit_type: str,
    source_text: Optional[str],
    file_is_ignored: bool = False,
    file_is_binary: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    Determine whether a Phase 3 CodeUnit is eligible for vector embedding.
    Returns (is_eligible, skip_reason_if_ineligible).
    """
    if file_is_ignored:
        return False, "ignored_file"
    if file_is_binary:
        return False, "binary_file"
    if unit_type not in ELIGIBLE_UNIT_TYPES:
        return False, f"unsupported_unit_type:{unit_type}"
    if not isinstance(source_text, str) or not source_text.strip():
        return False, "empty_source_text"
    return True, None


def format_code_unit_for_embedding(
    *,
    file_path: str,
    language: str,
    unit_type: str,
    start_line: int,
    end_line: int,
    source_text: str,
    name: Optional[str] = None,
    qualified_name: Optional[str] = None,
    docstring: Optional[str] = None,
    max_chars: int = 4000,
) -> str:
    """
    Build a concise, deterministic, semantic-rich text representation of a CodeUnit
    bounded to `max_chars` to avoid excessive RAM and tokenizer bloat on CPU hosts.
    """
    if not isinstance(source_text, str) or not source_text.strip():
        raise ValueError("Cannot format an empty or non-string CodeUnit source_text for embedding.")

    effective_max = max(256, int(max_chars))
    symbol = (qualified_name or name or "").strip()

    header_parts = [
        f"# File: {file_path} (L{start_line}-L{end_line})",
        f"# Language: {language} | Type: {unit_type}" + (f" | Symbol: {symbol}" if symbol else ""),
    ]

    if docstring and isinstance(docstring, str):
        clean_doc = " ".join(docstring.strip().split())
        if clean_doc and unit_type != "docstring":
            if len(clean_doc) > 400:
                clean_doc = clean_doc[:397] + "..."
            header_parts.append(f"# Docstring: {clean_doc}")

    header = "\n".join(header_parts) + "\n"
    clean_source = source_text.strip()

    if len(header) >= effective_max:
        # Preserve minimal header & source prefix safely if file path is unusually long
        return (header + clean_source)[:effective_max]

    remaining_budget = effective_max - len(header)
    if len(clean_source) > remaining_budget:
        suffix = "\n... [truncated]"
        cut = max(32, remaining_budget - len(suffix))
        clean_source = clean_source[:cut].rstrip() + suffix

    return f"{header}{clean_source}"


def format_orm_code_unit(unit: Any, max_chars: int = 4000) -> str:
    """Convenience helper formatting a CodeUnit SQLAlchemy model instance or DTO."""
    return format_code_unit_for_embedding(
        file_path=unit.file_path,
        language=unit.language,
        unit_type=unit.unit_type,
        start_line=unit.start_line,
        end_line=unit.end_line,
        source_text=unit.source_text,
        name=unit.name,
        qualified_name=unit.qualified_name,
        docstring=unit.docstring,
        max_chars=max_chars,
    )


def build_code_unit_metadata(unit: Any, embedding_model: str) -> Dict[str, Any]:
    """
    Construct sanitized, flat scalar metadata for ChromaDB storage.
    ChromaDB requires values to be strictly (str, int, float, bool) — never None or dicts.
    Never includes secrets, tokens, or full source text.
    """
    return {
        "repository_id": str(unit.repository_id),
        "code_unit_id": stable_vector_id(unit.id),
        "file_id": str(unit.file_id),
        "file_path": str(unit.file_path),
        "language": str(unit.language),
        "unit_type": str(unit.unit_type),
        "name": str(unit.name or ""),
        "qualified_name": str(unit.qualified_name or ""),
        "start_line": int(unit.start_line),
        "end_line": int(unit.end_line),
        "content_hash": str(unit.file_hash),
        "embedding_model": str(embedding_model),
    }
