"""
RepoMind Comparison – Side-Namespaced Citation Validation & Result Parsing (Phase 7)
====================================================================================
Enforces strict per-repository citation provenance:
  - Expected canonical format: `[A:relative/path.ext:start_line-end_line]` or
    `[B:relative/path.ext:start_line-end_line]`.
  - `[A:...]` validates ONLY against Repository A's prompt-included chunks.
  - `[B:...]` validates ONLY against Repository B's prompt-included chunks.
  - Unprefixed citations (e.g. `[app/main.py:1-20]`), unknown side prefixes (`[C:...]`),
    cross-side swaps, fabricated spans, and malformed references are rejected explicitly.
  - Grounding rule: `grounded=True` ONLY when BOTH Repository A and Repository B have >= 1
    validated prompt-included citation AND zero rejected citations. If only one side has
    verified citations or rejected citations exist alongside valid ones, `grounding_status`
    is `partially_grounded` (`grounded=False`).
"""

from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.agents.sanitizer import sanitize_public_text, strip_agent_bidi_controls
from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_EVIDENCE_ONLY,
    GROUNDING_GROUNDED,
    GROUNDING_PARTIAL,
    GROUNDING_UNGROUNDED,
)
from app.rag.retriever import _normalize_repo_path
from app.rag.types import RetrievedChunk

# Canonical prefixed citation inside brackets: `A:path/file.ext:10-25` or `B:...`
_SIDE_CITATION_INNER_RE = re.compile(
    r"^(?P<side>[A-Za-z]):\s*(?P<path>[^\s:\[\]`\"'][^\[\]`\"'\r\n]*\.[A-Za-z0-9_+-]+):(?P<start>\d+)-(?P<end>\d+)$"
)
# Detect unprefixed code citations so they are flagged as missing repository side prefix
_UNPREFIXED_CODE_CITATION_RE = re.compile(
    r"^[^\s:\[\]`\"'][^\[\]`\"'\r\n]*\.[A-Za-z0-9_+-]+:\d+-\d+$"
)
_BRACKET_SPAN_RE = re.compile(r"\[([^\[\]\r\n]+)\]")
_CODE_HINT_RE = re.compile(
    r"(?:[/\\]|[a-zA-Z0-9_-]+\.[A-Za-z0-9_+-]+|file_path|start_line|end_line|:\d|^[AB]:)",
    re.IGNORECASE,
)

_AXIS_HEADINGS = (
    ("tech_stack", ("tech stack", "dependencies", "stack")),
    ("file_structure", ("file structure", "directory layout", "modules", "project structure")),
    ("architecture", ("architecture", "design pattern", "request flow", "data flow")),
    ("conventions", ("code conventions", "conventions", "coding style", "idioms")),
)


@dataclass(slots=True)
class ComparisonParsedCitation:
    """Structured citation extracted from comparison output with explicit side provenance."""

    raw_text: str
    side: Optional[str]  # 'A' | 'B' | None
    file_path: str
    start_line: int
    end_line: int
    is_well_formed: bool = True
    rejection_reason: Optional[str] = None


@dataclass(slots=True)
class ComparisonCitationResult:
    """Validated side-by-side citations, updated chunks per side, and strict grounding outcome."""

    chunks_a: List[RetrievedChunk]
    chunks_b: List[RetrievedChunk]
    validated_a: List[ComparisonParsedCitation] = field(default_factory=list)
    validated_b: List[ComparisonParsedCitation] = field(default_factory=list)
    rejected_citations: List[ComparisonParsedCitation] = field(default_factory=list)
    duplicate_citations_count: int = 0
    evidence_available: bool = False
    grounded: bool = False
    grounding_status: str = GROUNDING_UNGROUNDED
    abstained: bool = False


def parse_comparison_citations(
    answer_text: str,
) -> Tuple[List[ComparisonParsedCitation], List[ComparisonParsedCitation], int]:
    """
    Extract canonical side-namespaced `[A:path:start-end]` and `[B:path:start-end]` citations
    while recording malformed or unprefixed citation attempts in the rejected list.
    """
    well_formed: List[ComparisonParsedCitation] = []
    rejected_parse: List[ComparisonParsedCitation] = []
    seen_good: set[tuple[str, str, int, int]] = set()
    seen_bad: set[str] = set()
    duplicates = 0

    for match in _BRACKET_SPAN_RE.finditer(answer_text or ""):
        raw_bracket = match.group(0)
        inner = strip_agent_bidi_controls(match.group(1)).strip()
        if not inner:
            continue
        if re.fullmatch(r"(?:Source\s+[AB]?-?\d+)", inner, re.IGNORECASE):
            continue

        m = _SIDE_CITATION_INNER_RE.fullmatch(inner)
        if not m:
            if inner.startswith(("http://", "https://")):
                continue
            if _UNPREFIXED_CODE_CITATION_RE.fullmatch(inner):
                reason = "missing_repository_side_prefix"
            elif _CODE_HINT_RE.search(inner):
                reason = "malformed_comparison_citation_format"
            else:
                continue

            if raw_bracket not in seen_bad:
                seen_bad.add(raw_bracket)
                rejected_parse.append(
                    ComparisonParsedCitation(
                        raw_text=raw_bracket,
                        side=None,
                        file_path="",
                        start_line=0,
                        end_line=0,
                        is_well_formed=False,
                        rejection_reason=reason,
                    )
                )
            else:
                duplicates += 1
            continue

        side = m.group("side").upper()
        norm_path = _normalize_repo_path(m.group("path"))
        start_line = int(m.group("start"))
        end_line = int(m.group("end"))

        if side not in {"A", "B"}:
            if raw_bracket not in seen_bad:
                seen_bad.add(raw_bracket)
                rejected_parse.append(
                    ComparisonParsedCitation(
                        raw_text=raw_bracket,
                        side=side,
                        file_path=norm_path,
                        start_line=start_line,
                        end_line=end_line,
                        is_well_formed=False,
                        rejection_reason="invalid_repository_side",
                    )
                )
            else:
                duplicates += 1
            continue

        if (
            not norm_path
            or "file_path" in norm_path.lower()
            or ".." in norm_path.split("/")
            or start_line < 1
            or end_line < start_line
        ):
            if raw_bracket not in seen_bad:
                seen_bad.add(raw_bracket)
                rejected_parse.append(
                    ComparisonParsedCitation(
                        raw_text=raw_bracket,
                        side=side,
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

        key = (side, norm_path, start_line, end_line)
        if key in seen_good:
            duplicates += 1
            continue
        seen_good.add(key)
        well_formed.append(
            ComparisonParsedCitation(
                raw_text=raw_bracket,
                side=side,
                file_path=norm_path,
                start_line=start_line,
                end_line=end_line,
                is_well_formed=True,
                rejection_reason=None,
            )
        )

    return well_formed, rejected_parse, duplicates


def compute_comparison_grounding(
    *,
    abstained: bool,
    prompt_chunks_a: Sequence[RetrievedChunk],
    prompt_chunks_b: Sequence[RetrievedChunk],
    validated_a_count: int,
    validated_b_count: int,
    rejected_count: int,
) -> Tuple[bool, bool, str, bool]:
    """
    Compute strict `(evidence_available, grounded, grounding_status, abstained)` for Phase 7.
    Both sides MUST have >= 1 validated prompt-included citation (with zero rejected citations)
    to achieve `grounded=True` (`grounding_status='grounded'`).
    """
    ev_avail = (not abstained) and bool(prompt_chunks_a or prompt_chunks_b)
    if abstained or not ev_avail:
        return False, False, GROUNDING_ABSTAINED, True

    total_valid = int(validated_a_count) + int(validated_b_count)
    if total_valid == 0:
        status = GROUNDING_UNGROUNDED if int(rejected_count) > 0 else GROUNDING_EVIDENCE_ONLY
        return True, False, status, False

    if int(validated_a_count) >= 1 and int(validated_b_count) >= 1 and int(rejected_count) == 0:
        return True, True, GROUNDING_GROUNDED, False

    return True, False, GROUNDING_PARTIAL, False


def _copy_chunk_with_flags(
    chunk: RetrievedChunk,
    *,
    cited: bool,
    included_in_prompt: bool,
) -> RetrievedChunk:
    return RetrievedChunk(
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
        cited_in_answer=cited,
        included_in_prompt=included_in_prompt,
    )


def validate_comparison_citations(
    *,
    answer_text: str,
    prompt_chunks_a: Sequence[RetrievedChunk],
    prompt_chunks_b: Sequence[RetrievedChunk],
    abstained: bool = False,
) -> ComparisonCitationResult:
    """
    Validate citations strictly against Repository A's prompt-included chunks (`[A:...]`)
    and Repository B's prompt-included chunks (`[B:...]`).
    """
    parsed_good, rejected_parse, duplicates = parse_comparison_citations(answer_text)

    index_a: Dict[Tuple[str, int, int], List[int]] = {}
    for idx, ch in enumerate(prompt_chunks_a):
        index_a.setdefault(
            (_normalize_repo_path(ch.file_path), int(ch.start_line), int(ch.end_line)), []
        ).append(idx)

    index_b: Dict[Tuple[str, int, int], List[int]] = {}
    for idx, ch in enumerate(prompt_chunks_b):
        index_b.setdefault(
            (_normalize_repo_path(ch.file_path), int(ch.start_line), int(ch.end_line)), []
        ).append(idx)

    matched_a: set[int] = set()
    matched_b: set[int] = set()
    validated_a: List[ComparisonParsedCitation] = []
    validated_b: List[ComparisonParsedCitation] = []
    rejected: List[ComparisonParsedCitation] = list(rejected_parse)

    for cit in parsed_good:
        key = (cit.file_path, cit.start_line, cit.end_line)
        if cit.side == "A":
            hits = index_a.get(key)
            if not hits:
                rejected.append(
                    ComparisonParsedCitation(
                        raw_text=cit.raw_text,
                        side="A",
                        file_path=cit.file_path,
                        start_line=cit.start_line,
                        end_line=cit.end_line,
                        is_well_formed=True,
                        rejection_reason="no_matching_repo_a_prompt_code_unit",
                    )
                )
                continue
            matched_a.update(hits)
            validated_a.append(cit)
        else:
            hits = index_b.get(key)
            if not hits:
                rejected.append(
                    ComparisonParsedCitation(
                        raw_text=cit.raw_text,
                        side="B",
                        file_path=cit.file_path,
                        start_line=cit.start_line,
                        end_line=cit.end_line,
                        is_well_formed=True,
                        rejection_reason="no_matching_repo_b_prompt_code_unit",
                    )
                )
                continue
            matched_b.update(hits)
            validated_b.append(cit)

    out_chunks_a = [
        _copy_chunk_with_flags(
            ch,
            cited=(idx in matched_a),
            included_in_prompt=True,
        )
        for idx, ch in enumerate(prompt_chunks_a)
    ]
    out_chunks_b = [
        _copy_chunk_with_flags(
            ch,
            cited=(idx in matched_b),
            included_in_prompt=True,
        )
        for idx, ch in enumerate(prompt_chunks_b)
    ]

    ev_avail, is_grounded, g_status, is_abstained = compute_comparison_grounding(
        abstained=abstained,
        prompt_chunks_a=prompt_chunks_a,
        prompt_chunks_b=prompt_chunks_b,
        validated_a_count=len(validated_a),
        validated_b_count=len(validated_b),
        rejected_count=len(rejected),
    )

    return ComparisonCitationResult(
        chunks_a=out_chunks_a,
        chunks_b=out_chunks_b,
        validated_a=validated_a,
        validated_b=validated_b,
        rejected_citations=rejected,
        duplicate_citations_count=duplicates,
        evidence_available=ev_avail,
        grounded=is_grounded,
        grounding_status=g_status,
        abstained=is_abstained,
    )


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    """Extract optional fenced ```json ... ``` payload produced at the end of synthesis."""
    if not text:
        return None
    matches = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    for candidate in reversed(matches):
        try:
            loaded = json.loads(candidate)
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            continue
    return None


def _strip_json_fence(text: str) -> str:
    return re.sub(r"\s*```json\s*\{.*?\}\s*```\s*", "\n", text or "", flags=re.DOTALL | re.IGNORECASE).strip()


def _filter_side_citations(
    raw_items: Any,
    valid_a_raws: set[str],
    valid_b_raws: set[str],
    *,
    side: str,
) -> List[str]:
    allowed = valid_a_raws if side == "A" else valid_b_raws
    out: List[str] = []
    for item in raw_items or []:
        s = str(item or "").strip()
        if s in allowed and s not in out:
            out.append(s)
    return out


def _as_string_list(val: Any, *, max_items: int = 8) -> List[str]:
    if isinstance(val, list):
        items = [sanitize_public_text(str(x), max_len=280, fallback="") for x in val]
        return [x for x in items if x][:max_items]
    return []


def _classify_heading_dimension(heading: str) -> Optional[str]:
    low = (heading or "").lower()
    for dim, keywords in _AXIS_HEADINGS:
        if any(k in low for k in keywords):
            return dim
    return None


def parse_comparison_llm_output(
    *,
    raw_text: str,
    validated_a: Sequence[ComparisonParsedCitation],
    validated_b: Sequence[ComparisonParsedCitation],
    focus_areas: Sequence[str],
) -> Tuple[Dict[str, Any], str]:
    """
    Parse model comparison output into clean `comparison_result_json` + Markdown narrative.
    Gracefully supports either Markdown + trailing ```json``` block or pure Markdown sections,
    and attaches only actually validated side-scoped citations (`[A:...]`, `[B:...]`).
    """
    valid_a_set = {c.raw_text for c in validated_a}
    valid_b_set = {c.raw_text for c in validated_b}

    parsed_json = _extract_json_block(raw_text)
    clean_markdown = _strip_json_fence(raw_text) or (raw_text or "").strip()

    if isinstance(parsed_json, dict) and (
        "axes" in parsed_json or "overview" in parsed_json or "similarities" in parsed_json
    ):
        axes_out: List[Dict[str, Any]] = []
        raw_axes = parsed_json.get("axes")
        if isinstance(raw_axes, list):
            for entry in raw_axes:
                if not isinstance(entry, dict):
                    continue
                dim = str(entry.get("dimension") or "").strip().lower()
                summary = sanitize_public_text(
                    str(entry.get("summary") or ""), max_len=1200, fallback=""
                )
                cited_a = _filter_side_citations(
                    entry.get("cited_sources_a"), valid_a_set, valid_b_set, side="A"
                )
                cited_b = _filter_side_citations(
                    entry.get("cited_sources_b"), valid_a_set, valid_b_set, side="B"
                )
                if not cited_a:
                    c_a_inline, _, _ = parse_comparison_citations(summary)
                    cited_a = [c.raw_text for c in c_a_inline if c.raw_text in valid_a_set]
                if not cited_b:
                    c_b_inline, _, _ = parse_comparison_citations(summary)
                    cited_b = [c.raw_text for c in c_b_inline if c.raw_text in valid_b_set]

                if dim:
                    axes_out.append(
                        {
                            "dimension": dim,
                            "summary": summary,
                            "repo_a_highlights": _as_string_list(entry.get("repo_a_highlights")),
                            "repo_b_highlights": _as_string_list(entry.get("repo_b_highlights")),
                            "key_differences": _as_string_list(entry.get("key_differences")),
                            "cited_sources_a": cited_a,
                            "cited_sources_b": cited_b,
                        }
                    )

        overview = sanitize_public_text(
            str(parsed_json.get("overview") or ""), max_len=1200, fallback=""
        )
        structured = {
            "overview": overview or (clean_markdown.splitlines()[0][:500] if clean_markdown else ""),
            "axes": axes_out,
            "similarities": _as_string_list(parsed_json.get("similarities")),
            "differences": _as_string_list(parsed_json.get("differences")),
            "tradeoffs": _as_string_list(parsed_json.get("tradeoffs")),
        }
        return structured, clean_markdown

    # Deterministic Markdown heading fallback when local model returns pure prose
    sections: Dict[str, List[str]] = {}
    similarities: List[str] = []
    differences: List[str] = []
    tradeoffs: List[str] = []
    overview_lines: List[str] = []
    current_bucket: Optional[str] = None

    for line in clean_markdown.splitlines():
        stripped = line.strip()
        heading_m = re.match(r"^#{1,4}\s+(.+)$", stripped)
        if heading_m:
            h_text = heading_m.group(1).strip()
            h_low = h_text.lower()
            dim = _classify_heading_dimension(h_text)
            if dim:
                current_bucket = dim
                sections.setdefault(dim, [])
            elif "similarit" in h_low:
                current_bucket = "_similarities"
            elif "differen" in h_low:
                current_bucket = "_differences"
            elif "tradeoff" in h_low or "trade-off" in h_low:
                current_bucket = "_tradeoffs"
            else:
                current_bucket = "_overview"
            continue

        if not stripped:
            continue
        if current_bucket is None or current_bucket == "_overview":
            overview_lines.append(stripped)
        elif current_bucket == "_similarities":
            similarities.append(stripped.lstrip("-* ").strip())
        elif current_bucket == "_differences":
            differences.append(stripped.lstrip("-* ").strip())
        elif current_bucket == "_tradeoffs":
            tradeoffs.append(stripped.lstrip("-* ").strip())
        else:
            sections.setdefault(current_bucket, []).append(stripped)

    axes_fallback: List[Dict[str, Any]] = []
    for dim in focus_areas:
        lines_for_dim = sections.get(dim, [])
        body = "\n".join(lines_for_dim).strip()
        parsed_inline, _, _ = parse_comparison_citations(body)
        cited_a = [c.raw_text for c in parsed_inline if c.raw_text in valid_a_set]
        cited_b = [c.raw_text for c in parsed_inline if c.raw_text in valid_b_set]
        if body:
            axes_fallback.append(
                {
                    "dimension": dim,
                    "summary": body[:1200],
                    "repo_a_highlights": [],
                    "repo_b_highlights": [],
                    "key_differences": [],
                    "cited_sources_a": cited_a,
                    "cited_sources_b": cited_b,
                }
            )

    overview_text = " ".join(overview_lines)[:1000].strip()
    if not overview_text and clean_markdown:
        overview_text = clean_markdown[:500].strip()

    structured_fallback = {
        "overview": overview_text,
        "axes": axes_fallback,
        "similarities": similarities[:8],
        "differences": differences[:8],
        "tradeoffs": tradeoffs[:8],
    }
    return structured_fallback, clean_markdown
