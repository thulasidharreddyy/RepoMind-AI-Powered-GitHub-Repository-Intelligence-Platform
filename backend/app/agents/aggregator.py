"""
RepoMind Agents – Evidence Aggregator & Per-Specialist Citation Reconciler (Phase 6)
====================================================================================
Combines specialist findings while preserving STRICT per-specialist evidence attribution:
  - Specialist A is validated ONLY against Specialist A's own prompt-visible chunks
    (never against another specialist's exclusive evidence).
  - Explicit grounding semantics:
      * `abstained`: no indexed repository evidence available (0 LLM calls).
      * `evidence_only`: evidence was in the prompt, 0 validated citations, 0 rejected citations.
      * `ungrounded`: evidence was in the prompt, 0 validated citations, >=1 rejected citation.
      * `partially_grounded`: >=1 validated citation, yet >=1 finding/specialist lacks support
        or rejected citations exist (`grounded=False` — never falsely claims full grounding).
      * `grounded`: every specialist and finding has verified support and 0 rejected citations (`grounded=True`).
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from app.agents.specialists import evaluate_specialist_finding
from app.agents.state import (
    GROUNDING_ABSTAINED,
    GROUNDING_EVIDENCE_ONLY,
    GROUNDING_GROUNDED,
    GROUNDING_PARTIAL,
    GROUNDING_UNGROUNDED,
    SpecialistFinding,
    SpecialistSourceProvenance,
)
from app.rag.retriever import validate_citations
from app.rag.types import RetrievedChunk

AGENT_ABSTENTION_TEXT = (
    "No indexed source files or code units with relevant evidence were found in this "
    "repository to complete the requested agent analysis. No grounded findings were generated."
)

_AGENT_DISPLAY_LABELS: Dict[str, str] = {
    "repo_analysis": "Repository Analysis",
    "architecture": "Architecture Analysis",
    "documentation": "Documentation",
    "bug_analysis": "Bug Analysis",
    "security": "Security Review",
}


@dataclass(slots=True)
class AggregatedAgentResult:
    """Rich reconciliation result preserving per-specialist provenance and explicit grounding status."""

    final_answer: str
    evidence_available: bool
    grounded: bool
    grounding_status: str
    abstained: bool
    provenance_sources: List[SpecialistSourceProvenance] = field(default_factory=list)
    validated_citations_count: int = 0
    rejected_citations: List[str] = field(default_factory=list)
    structured_findings: List[Dict[str, object]] = field(default_factory=list)


def _chunk_identity_key(ch: RetrievedChunk) -> Tuple[str, int, int, str]:
    return (ch.file_path, int(ch.start_line), int(ch.end_line), ch.symbol_name)


def aggregate_specialist_findings_detailed(
    *,
    findings: Sequence[SpecialistFinding],
    all_evidence_chunks: Sequence[RetrievedChunk],
    prompt_visible_chunks: Sequence[RetrievedChunk],
    source_tools: Optional[Dict[str, str]] = None,
) -> AggregatedAgentResult:
    """
    Aggregate specialist outputs verifying every claim strictly against the originating
    specialist's own prompt-visible chunks and preserving per-specialist provenance.
    """
    has_prompt_evidence = bool(
        prompt_visible_chunks or any(bool(f.chunks_used) for f in findings)
    )
    if not has_prompt_evidence or not findings:
        return AggregatedAgentResult(
            final_answer=AGENT_ABSTENTION_TEXT,
            evidence_available=False,
            grounded=False,
            grounding_status=GROUNDING_ABSTAINED,
            abstained=True,
        )

    evaluated_findings: List[SpecialistFinding] = []
    for f in findings:
        # Always validate ONLY against THAT specialist's own `chunks_used`
        specialist_prompt = list(f.chunks_used or [])
        evaluated = evaluate_specialist_finding(
            agent_name=f.agent_name,
            summary_markdown=f.summary_markdown,
            prompt_chunks=specialist_prompt,
            prompt_tokens=f.prompt_tokens,
            completion_tokens=f.completion_tokens,
        )
        evaluated_findings.append(evaluated)

    if len(evaluated_findings) == 1:
        combined_text = evaluated_findings[0].summary_markdown.strip()
    else:
        sections: List[str] = []
        for ef in evaluated_findings:
            title = _AGENT_DISPLAY_LABELS.get(ef.agent_name, ef.agent_name)
            sections.append(f"### {title}\n{ef.summary_markdown.strip()}")
        combined_text = "\n\n".join(sections)

    if not combined_text:
        return AggregatedAgentResult(
            final_answer=AGENT_ABSTENTION_TEXT,
            evidence_available=False,
            grounded=False,
            grounding_status=GROUNDING_ABSTAINED,
            abstained=True,
        )

    tool_lookup = dict(source_tools or {})
    provenance_sources: List[SpecialistSourceProvenance] = []
    prompt_seen_keys: set[Tuple[str, int, int, str]] = set()
    unique_validated_citations: List[str] = []
    seen_val_raw: set[str] = set()
    unique_rejected_citations: List[str] = []
    seen_rej_raw: set[str] = set()
    all_structured_findings: List[Dict[str, object]] = []

    rank_counter = 1
    for ef in evaluated_findings:
        all_structured_findings.extend(ef.structured_findings)

        for vr in ef.validated_citations:
            if vr not in seen_val_raw:
                seen_val_raw.add(vr)
                unique_validated_citations.append(vr)
        for rr in ef.rejected_citations:
            if rr not in seen_rej_raw:
                seen_rej_raw.add(rr)
                unique_rejected_citations.append(rr)

        specialist_cit = validate_citations(ef.summary_markdown, ef.chunks_used)
        cited_keys_for_specialist = {
            _chunk_identity_key(c) for c in specialist_cit.chunks if c.cited_in_answer
        }
        seen_in_this_specialist: set[Tuple[str, int, int, str]] = set()
        for ch in ef.chunks_used:
            ck = _chunk_identity_key(ch)
            if ck in seen_in_this_specialist:
                continue
            seen_in_this_specialist.add(ck)
            prompt_seen_keys.add(ck)

            span_key = f"{ch.file_path}:{ch.start_line}-{ch.end_line}"
            cloned_chunk = RetrievedChunk(
                rank=rank_counter,
                code_unit_id=ch.code_unit_id,
                file_path=ch.file_path,
                language=ch.language,
                unit_type=ch.unit_type,
                symbol_name=ch.symbol_name,
                start_line=ch.start_line,
                end_line=ch.end_line,
                similarity_score=ch.similarity_score,
                distance=ch.distance,
                document=ch.document,
                snippet=ch.snippet,
                cited_in_answer=(ck in cited_keys_for_specialist),
                included_in_prompt=True,
            )
            rank_counter += 1
            provenance_sources.append(
                SpecialistSourceProvenance(
                    agent_name=ef.agent_name,
                    chunk=cloned_chunk,
                    source_tool=tool_lookup.get(span_key, "search_code"),
                )
            )

    # Preserve retrieved-but-prompt-excluded chunks explicitly with included_in_prompt=False
    excluded_seen: set[Tuple[str, int, int, str]] = set()
    for ch in all_evidence_chunks:
        ck = _chunk_identity_key(ch)
        if ck in prompt_seen_keys or ck in excluded_seen:
            continue
        excluded_seen.add(ck)
        span_key = f"{ch.file_path}:{ch.start_line}-{ch.end_line}"
        excluded_chunk = RetrievedChunk(
            rank=rank_counter,
            code_unit_id=ch.code_unit_id,
            file_path=ch.file_path,
            language=ch.language,
            unit_type=ch.unit_type,
            symbol_name=ch.symbol_name,
            start_line=ch.start_line,
            end_line=ch.end_line,
            similarity_score=ch.similarity_score,
            distance=ch.distance,
            document=ch.document,
            snippet=ch.snippet,
            cited_in_answer=False,
            included_in_prompt=False,
        )
        rank_counter += 1
        provenance_sources.append(
            SpecialistSourceProvenance(
                agent_name="gather_evidence",
                chunk=excluded_chunk,
                source_tool=tool_lookup.get(span_key, "search_code"),
            )
        )

    total_validated = len(unique_validated_citations)
    all_specialists_grounded = all(
        ef.grounding_status == GROUNDING_GROUNDED for ef in evaluated_findings
    )
    all_findings_verified = bool(all_structured_findings) and all(
        bool(item.get("evidence_verified")) for item in all_structured_findings
    )

    if total_validated == 0:
        grounding_status = (
            GROUNDING_UNGROUNDED if unique_rejected_citations else GROUNDING_EVIDENCE_ONLY
        )
        fully_grounded = False
    elif all_specialists_grounded and all_findings_verified and not unique_rejected_citations:
        grounding_status = GROUNDING_GROUNDED
        fully_grounded = True
    else:
        grounding_status = GROUNDING_PARTIAL
        fully_grounded = False

    # Surface concise uncertainty/unverified note if unverified claims exist in bug/security output
    unverified_cnt = sum(1 for item in all_structured_findings if not item.get("evidence_verified"))
    final_markdown = combined_text
    if unverified_cnt > 0 and any(
        ef.agent_name in {"bug_analysis", "security"} for ef in evaluated_findings
    ):
        final_markdown += (
            f"\n\n> Uncertainty Notice: {unverified_cnt} finding(s) lacked sufficient verified "
            "supporting evidence in cited source code and are classified as potential/unverified issues pending manual inspection."
        )

    return AggregatedAgentResult(
        final_answer=final_markdown,
        evidence_available=True,
        grounded=fully_grounded,
        grounding_status=grounding_status,
        abstained=False,
        provenance_sources=provenance_sources,
        validated_citations_count=total_validated,
        rejected_citations=unique_rejected_citations,
        structured_findings=all_structured_findings,
    )


def aggregate_specialist_findings(
    *,
    findings: Sequence[SpecialistFinding],
    all_evidence_chunks: Sequence[RetrievedChunk],
    prompt_visible_chunks: Sequence[RetrievedChunk],
) -> Tuple[str, bool, bool, List[RetrievedChunk], int, List[str]]:
    """Backwards-compatible tuple facade delegating to `aggregate_specialist_findings_detailed`."""
    res = aggregate_specialist_findings_detailed(
        findings=findings,
        all_evidence_chunks=all_evidence_chunks,
        prompt_visible_chunks=prompt_visible_chunks,
    )
    return (
        res.final_answer,
        res.grounded,
        res.abstained,
        [p.chunk for p in res.provenance_sources],
        res.validated_citations_count,
        res.rejected_citations,
    )
