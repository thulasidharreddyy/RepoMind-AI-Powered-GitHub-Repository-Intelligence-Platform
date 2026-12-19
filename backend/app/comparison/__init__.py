"""
RepoMind Phase 7 – Multi-Repository Comparison Domain Package
=============================================================
Contains deterministic structural metrics collection, balanced token-budget prompt
assembly with untrusted-data isolation, and strict `[A:...]`/`[B:...]` side-scoped
citation verification.
"""

from app.comparison.citations import (
    ComparisonCitationResult,
    ComparisonParsedCitation,
    compute_comparison_grounding,
    parse_comparison_citations,
    parse_comparison_llm_output,
    validate_comparison_citations,
)
from app.comparison.metrics import collect_repo_comparison_metrics
from app.comparison.prompts import (
    build_comparison_messages,
    format_comparison_source_block,
    normalize_comparison_focus_areas,
    normalize_comparison_query,
)

__all__ = [
    "ComparisonCitationResult",
    "ComparisonParsedCitation",
    "build_comparison_messages",
    "collect_repo_comparison_metrics",
    "compute_comparison_grounding",
    "format_comparison_source_block",
    "normalize_comparison_focus_areas",
    "normalize_comparison_query",
    "parse_comparison_citations",
    "parse_comparison_llm_output",
    "validate_comparison_citations",
]
