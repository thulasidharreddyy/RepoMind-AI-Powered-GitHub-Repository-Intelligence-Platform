"""
RepoMind Architecture – Safe Mermaid Architecture Diagram Generator (Phase 8)
=============================================================================
Converts an already-constructed `DependencyGraphData` into bounded, sanitized
Mermaid `flowchart LR` definitions cleanly separated from graph extraction.

Security & Stability Rules:
- Uses strictly opaque alphanumeric node identifiers (`N0`, `N1`, ...) so
  repository file names or import strings never become Mermaid directives/tokens.
- Strips HTML/script angle brackets, quotes, backticks, control/bidi characters,
  semicolons, hashes, pipes, and Mermaid bracket/arrow syntax from node labels.
- Enforces node, edge, and character ceilings to avoid oversized browser renders.
"""

from dataclasses import dataclass
import re
from typing import Dict, List, Optional, Set, Tuple

from app.architecture.graph_builder import (
    DependencyGraphData,
    DependencyGraphEdge,
    DependencyGraphNode,
)

DEFAULT_MERMAID_MAX_NODES = 50
DEFAULT_MERMAID_MAX_EDGES = 100
DEFAULT_MERMAID_MAX_CHARS = 12000

_BIDI_AND_CONTROL_RE = re.compile(
    r"[\x00-\x1f\x7f\u061c\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_MERMAID_UNSAFE_CHARS_RE = re.compile(r'[<>"\'`;#|\[\]{}()\\]')


@dataclass(frozen=True)
class MermaidDiagramResult:
    """Generated Mermaid diagram text and safety metadata."""

    diagram: Optional[str]
    truncated: bool
    warning: Optional[str]
    rendered_nodes_count: int
    rendered_edges_count: int


def sanitize_mermaid_label(raw_label: str, *, max_len: int = 56) -> str:
    """
    Sanitize repository-controlled labels for safe embedding inside double-quoted
    Mermaid node strings without HTML or directive breakout risk.
    """
    cleaned = _BIDI_AND_CONTROL_RE.sub(" ", raw_label or "")
    cleaned = _MERMAID_UNSAFE_CHARS_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("--", "-").replace("==", "=")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = "unknown"
    # Prevent directive keywords at the start of a label
    lower = cleaned.lower()
    if lower in ("end", "subgraph", "click", "style", "classdef", "linkstyle"):
        cleaned = f"mod {cleaned}"
    if len(cleaned) > max_len:
        cleaned = f"...{cleaned[-(max_len - 3) :]}"
    return cleaned


def _display_node_text(node: DependencyGraphNode) -> str:
    if node.node_type == "file":
        return sanitize_mermaid_label(node.file_path or node.label)
    if node.node_type == "unresolved_module":
        return sanitize_mermaid_label(f"{node.label} (unresolved)")
    return sanitize_mermaid_label(node.label)


def generate_mermaid_diagram(
    graph: DependencyGraphData,
    *,
    max_nodes: int = DEFAULT_MERMAID_MAX_NODES,
    max_edges: int = DEFAULT_MERMAID_MAX_EDGES,
    max_chars: int = DEFAULT_MERMAID_MAX_CHARS,
) -> MermaidDiagramResult:
    """
    Generate a clean Mermaid `flowchart LR` definition from constructed graph data.
    Returns empty/None safely when no nodes exist, and truncates cleanly when oversized.
    """
    if not graph.nodes:
        return MermaidDiagramResult(
            diagram=None,
            truncated=False,
            warning=None,
            rendered_nodes_count=0,
            rendered_edges_count=0,
        )

    truncated = bool(graph.stats.truncated)
    warnings: List[str] = []
    if truncated:
        warnings.append("Source graph was capped to fit display limits.")

    # Prioritize internal files and unresolved targets over external libraries
    def _rank(n: DependencyGraphNode) -> Tuple[int, int, str]:
        prio = 0 if n.node_type == "file" else (1 if n.node_type == "unresolved_module" else 2)
        deg = int(n.metadata.get("in_degree", 0)) + int(n.metadata.get("out_degree", 0))
        return (prio, -deg, n.id)

    ranked_nodes = sorted(graph.nodes, key=_rank)
    if len(ranked_nodes) > max_nodes:
        selected_nodes = ranked_nodes[:max_nodes]
        truncated = True
        warnings.append(f"Mermaid view shows top {max_nodes} of {len(graph.nodes)} nodes.")
    else:
        selected_nodes = ranked_nodes

    selected_ids: Set[str] = {n.id for n in selected_nodes}
    candidate_edges: List[DependencyGraphEdge] = [
        e for e in graph.edges if e.source in selected_ids and e.target in selected_ids
    ]
    candidate_edges.sort(
        key=lambda e: (
            0 if e.relationship_type == "imports_file" else (1 if e.relationship_type == "unresolved_import" else 2),
            e.source,
            e.target,
        )
    )
    if len(candidate_edges) > max_edges:
        selected_edges = candidate_edges[:max_edges]
        truncated = True
        warnings.append(f"Mermaid view shows top {max_edges} of {len(candidate_edges)} edges.")
    else:
        selected_edges = candidate_edges

    # Canonical declaration order
    ordered_nodes = sorted(
        selected_nodes,
        key=lambda n: (
            0 if n.node_type == "file" else (1 if n.node_type == "unresolved_module" else 2),
            n.file_path or n.label,
            n.id,
        ),
    )

    id_map: Dict[str, str] = {node.id: f"N{idx}" for idx, node in enumerate(ordered_nodes)}
    lines: List[str] = ["flowchart LR"]

    for node in ordered_nodes:
        mid = id_map[node.id]
        label = _display_node_text(node)
        if node.node_type == "unresolved_module":
            lines.append(f'  {mid}(["{label}"])')
        elif node.node_type == "external_module":
            lines.append(f'  {mid}[["{label}"]]')
        else:
            lines.append(f'  {mid}["{label}"]')

    rendered_edges = 0
    for edge in selected_edges:
        src = id_map.get(edge.source)
        tgt = id_map.get(edge.target)
        if not src or not tgt:
            continue
        if edge.relationship_type == "unresolved_import":
            edge_line = f"  {src} -.->|unresolved| {tgt}"
        elif edge.relationship_type == "imports_module":
            edge_line = f"  {src} -.-> {tgt}"
        else:
            edge_line = f"  {src} --> {tgt}"

        projected_len = sum(len(l) + 1 for l in lines) + len(edge_line)
        if projected_len > max_chars:
            truncated = True
            warnings.append(f"Mermaid output capped at {max_chars} characters.")
            break
        lines.append(edge_line)
        rendered_edges += 1

    # Hard guard in case node declarations alone nearly reached max_chars
    diagram_text = "\n".join(lines)
    if len(diagram_text) > max_chars:
        truncated = True
        warnings.append(f"Mermaid output omitted edges to stay under {max_chars} characters.")
        bounded_lines: List[str] = ["flowchart LR"]
        acc_len = len(bounded_lines[0])
        for line in lines[1:]:
            if acc_len + 1 + len(line) > max_chars:
                break
            bounded_lines.append(line)
            acc_len += 1 + len(line)
        diagram_text = "\n".join(bounded_lines)

    warning_text = " ".join(dict.fromkeys(warnings)) if warnings else None
    return MermaidDiagramResult(
        diagram=diagram_text,
        truncated=truncated,
        warning=warning_text,
        rendered_nodes_count=len(ordered_nodes),
        rendered_edges_count=rendered_edges,
    )
