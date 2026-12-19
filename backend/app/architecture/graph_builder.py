"""
RepoMind Architecture – Directed Dependency Graph Builder (Phase 8)
====================================================================
Builds deduplicated, bounded, cycle-safe directed dependency graphs (`DependencyGraphData`)
from repository files, unit summary counts, and resolved import dependencies.
"""

from collections import defaultdict
from dataclasses import dataclass, field
import posixpath
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from app.architecture.import_extractor import (
    EXTRACTION_LIMITATIONS,
    SUPPORTED_GRAPH_LANGUAGES,
    ExtractedImportDependency,
    ImportUnitSnapshot,
    RepoFileSnapshot,
    extract_repository_dependencies,
    normalize_repo_relative_path,
)

DEFAULT_MAX_GRAPH_NODES = 150
DEFAULT_MAX_GRAPH_EDGES = 400
_MAX_METADATA_SPECIFIERS = 15


@dataclass
class DependencyGraphNode:
    """Directed graph node representing a repository file or imported module."""

    id: str
    label: str
    file_path: Optional[str]
    node_type: str  # file | external_module | unresolved_module
    language: Optional[str]
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DependencyGraphEdge:
    """Directed graph edge representing a deduplicated import dependency."""

    id: str
    source: str
    target: str
    relationship_type: str  # imports_file | imports_module | unresolved_import
    resolved: bool
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DependencyGraphStats:
    """Aggregate graph metrics & truncation status."""

    total_files_considered: int
    total_nodes: int
    total_edges: int
    displayed_nodes: int
    displayed_edges: int
    internal_file_nodes: int
    external_module_nodes: int
    unresolved_module_nodes: int
    internal_edges: int
    external_edges: int
    unresolved_edges: int
    cycle_groups_count: int
    cyclic_nodes_count: int
    cyclic_edges_count: int
    languages: Dict[str, int]
    truncated: bool


@dataclass
class DependencyGraphData:
    """Complete constructed repository dependency graph payload."""

    nodes: List[DependencyGraphNode]
    edges: List[DependencyGraphEdge]
    stats: DependencyGraphStats
    supported_languages: Tuple[str, ...] = SUPPORTED_GRAPH_LANGUAGES
    limitations: Tuple[str, ...] = EXTRACTION_LIMITATIONS


def _iterative_tarjan_cycles(
    node_ids: Sequence[str],
    edges: Sequence[DependencyGraphEdge],
) -> Tuple[Dict[str, int], int]:
    """
    Detect cycles using iterative Tarjan strongly connected components (`O(V + E)`).
    Safe for arbitrary recursion depths cleanly without stack overflow.
    Returns `(node_to_cyclic_scc_id, cycle_groups_count)` so edges can verify
    whether both endpoints belong to the SAME cyclic SCC.
    """
    adj: Dict[str, List[str]] = defaultdict(list)
    self_loops: Set[str] = set()
    for edge in edges:
        adj[edge.source].append(edge.target)
        if edge.source == edge.target:
            self_loops.add(edge.source)

    index_counter = 0
    indices: Dict[str, int] = {}
    lowlink: Dict[str, int] = {}
    on_stack: Set[str] = set()
    scc_stack: List[str] = []
    node_to_cyclic_scc: Dict[str, int] = {}
    cycle_groups = 0

    for start in sorted(node_ids):
        if start in indices:
            continue
        call_stack: List[Tuple[str, int]] = [(start, 0)]
        indices[start] = index_counter
        lowlink[start] = index_counter
        index_counter += 1
        scc_stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, child_idx = call_stack[-1]
            neighbors = adj.get(v, [])
            if child_idx < len(neighbors):
                call_stack[-1] = (v, child_idx + 1)
                w = neighbors[child_idx]
                if w not in indices:
                    indices[w] = index_counter
                    lowlink[w] = index_counter
                    index_counter += 1
                    scc_stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == indices[v]:
                    component: List[str] = []
                    while True:
                        member = scc_stack.pop()
                        on_stack.discard(member)
                        component.append(member)
                        if member == v:
                            break
                    if len(component) > 1 or (len(component) == 1 and component[0] in self_loops):
                        scc_id = cycle_groups
                        cycle_groups += 1
                        for member in component:
                            node_to_cyclic_scc[member] = scc_id

    return node_to_cyclic_scc, cycle_groups


def build_dependency_graph(
    *,
    files: Sequence[RepoFileSnapshot],
    import_units: Sequence[ImportUnitSnapshot],
    unit_counts_by_file: Optional[Dict[str, Dict[str, int]]] = None,
    include_external: bool = True,
    language_filter: Optional[str] = None,
    path_prefix: Optional[str] = None,
    max_nodes: int = DEFAULT_MAX_GRAPH_NODES,
    max_edges: int = DEFAULT_MAX_GRAPH_EDGES,
) -> DependencyGraphData:
    """
    Construct a repository-scoped, deduplicated, bounded directed dependency graph.
    """
    unit_counts = unit_counts_by_file or {}
    norm_prefix: Optional[str] = None
    if path_prefix:
        norm_prefix = normalize_repo_relative_path(path_prefix.rstrip("/"))
        if norm_prefix is None:
            raise ValueError("Invalid repository path_prefix filter.")

    lang_clean = language_filter.strip().lower() if language_filter else None

    resolution_files: List[RepoFileSnapshot] = []
    eligible_files: Dict[str, RepoFileSnapshot] = {}
    for rf in files:
        norm = normalize_repo_relative_path(rf.path)
        if norm is None or rf.is_ignored or rf.is_binary:
            continue
        snap = RepoFileSnapshot(
            path=norm,
            language=rf.language,
            parse_status=rf.parse_status,
            is_ignored=rf.is_ignored,
            is_binary=rf.is_binary,
            size_bytes=rf.size_bytes,
            content=rf.content,
        )
        resolution_files.append(snap)
        if rf.language is None and rf.parse_status not in ("parsed", "parsed_with_errors"):
            continue
        eligible_files[norm] = snap

    matched_source_files: Dict[str, RepoFileSnapshot] = {}
    for path, rf in sorted(eligible_files.items()):
        if lang_clean and (rf.language or "").lower() != lang_clean:
            continue
        if norm_prefix and not (path == norm_prefix or path.startswith(f"{norm_prefix}/")):
            continue
        matched_source_files[path] = rf

    extracted_deps: List[ExtractedImportDependency] = extract_repository_dependencies(
        files=resolution_files,
        import_units=import_units,
    )

    nodes_map: Dict[str, DependencyGraphNode] = {}
    for path, rf in matched_source_files.items():
        node_id = f"file:{path}"
        nodes_map[node_id] = DependencyGraphNode(
            id=node_id,
            label=posixpath.basename(path) or path,
            file_path=path,
            node_type="file",
            language=rf.language,
            metadata={
                "directory": posixpath.dirname(path) or ".",
                "parse_status": rf.parse_status,
                "size_bytes": rf.size_bytes,
                "unit_counts": dict(unit_counts.get(path, {})),
                "in_degree": 0,
                "out_degree": 0,
                "unresolved_imports_count": 0,
                "external_imports_count": 0,
                "in_cycle": False,
            },
        )

    edge_buckets: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    for dep in extracted_deps:
        if dep.source_file not in matched_source_files:
            continue
        if dep.relationship_type == "imports_module" and not include_external:
            continue

        source_id = f"file:{dep.source_file}"
        if dep.resolved and dep.target_file:
            target_rf = eligible_files.get(dep.target_file)
            if target_rf is None:
                continue
            target_id = f"file:{dep.target_file}"
            if target_id not in nodes_map:
                nodes_map[target_id] = DependencyGraphNode(
                    id=target_id,
                    label=posixpath.basename(dep.target_file) or dep.target_file,
                    file_path=dep.target_file,
                    node_type="file",
                    language=target_rf.language,
                    metadata={
                        "directory": posixpath.dirname(dep.target_file) or ".",
                        "parse_status": target_rf.parse_status,
                        "size_bytes": target_rf.size_bytes,
                        "unit_counts": dict(unit_counts.get(dep.target_file, {})),
                        "in_degree": 0,
                        "out_degree": 0,
                        "unresolved_imports_count": 0,
                        "external_imports_count": 0,
                        "in_cycle": False,
                    },
                )
        else:
            mod_label = (dep.target_module or dep.specifier).strip() or "unknown"
            if dep.relationship_type == "unresolved_import":
                target_id = f"unresolved:{dep.language}:{mod_label}"
                target_type = "unresolved_module"
            else:
                target_id = f"module:{dep.language}:{mod_label}"
                target_type = "external_module"

            if target_id not in nodes_map:
                nodes_map[target_id] = DependencyGraphNode(
                    id=target_id,
                    label=mod_label,
                    file_path=None,
                    node_type=target_type,
                    language=dep.language,
                    metadata={
                        "module_name": mod_label,
                        "in_degree": 0,
                        "out_degree": 0,
                        "resolution_note": dep.resolution_note,
                        "in_cycle": False,
                    },
                )

        key = (source_id, target_id, dep.relationship_type)
        bucket = edge_buckets.get(key)
        if bucket is None:
            edge_buckets[key] = {
                "resolved": dep.resolved,
                "specifiers": [dep.specifier],
                "line_numbers": [dep.line_number],
                "symbols": list(dep.symbols),
                "import_count": 1,
                "notes": [dep.resolution_note] if dep.resolution_note else [],
                "is_relative": dep.is_relative,
            }
        else:
            bucket["import_count"] += 1
            if dep.specifier not in bucket["specifiers"] and len(bucket["specifiers"]) < _MAX_METADATA_SPECIFIERS:
                bucket["specifiers"].append(dep.specifier)
            if dep.line_number not in bucket["line_numbers"] and len(bucket["line_numbers"]) < _MAX_METADATA_SPECIFIERS:
                bucket["line_numbers"].append(dep.line_number)
            for sym in dep.symbols:
                if sym not in bucket["symbols"] and len(bucket["symbols"]) < _MAX_METADATA_SPECIFIERS:
                    bucket["symbols"].append(sym)
            if dep.resolution_note and dep.resolution_note not in bucket["notes"]:
                bucket["notes"].append(dep.resolution_note)

    all_edges: List[DependencyGraphEdge] = []
    for (src_id, tgt_id, rel_type), data in sorted(edge_buckets.items()):
        all_edges.append(
            DependencyGraphEdge(
                id=f"edge:{src_id}->{tgt_id}:{rel_type}",
                source=src_id,
                target=tgt_id,
                relationship_type=rel_type,
                resolved=bool(data["resolved"]),
                metadata={
                    "import_count": data["import_count"],
                    "specifiers": sorted(set(data["specifiers"])),
                    "line_numbers": sorted(set(data["line_numbers"])),
                    "symbols": data["symbols"],
                    "is_relative": bool(data["is_relative"]),
                    "resolution_notes": data["notes"],
                    "is_cyclic": False,
                },
            )
        )

    # Full-graph degree & cycle analysis before optional bounded truncation
    in_deg_total: Dict[str, int] = defaultdict(int)
    out_deg_total: Dict[str, int] = defaultdict(int)
    for edge in all_edges:
        out_deg_total[edge.source] += 1
        in_deg_total[edge.target] += 1
        if edge.relationship_type == "unresolved_import":
            nodes_map[edge.source].metadata["unresolved_imports_count"] += 1
        elif edge.relationship_type == "imports_module":
            nodes_map[edge.source].metadata["external_imports_count"] += 1

    node_to_cyclic_scc, cycle_groups = _iterative_tarjan_cycles(list(nodes_map.keys()), all_edges)
    cyclic_nodes = set(node_to_cyclic_scc.keys())
    cyclic_edge_count = 0
    for node_id, node in nodes_map.items():
        node.metadata["in_degree"] = in_deg_total.get(node_id, 0)
        node.metadata["out_degree"] = out_deg_total.get(node_id, 0)
        node.metadata["in_cycle"] = node_id in node_to_cyclic_scc
    for edge in all_edges:
        src_scc = node_to_cyclic_scc.get(edge.source)
        tgt_scc = node_to_cyclic_scc.get(edge.target)
        is_cyc = src_scc is not None and src_scc == tgt_scc and edge.resolved
        edge.metadata["is_cyclic"] = is_cyc
        if is_cyc:
            cyclic_edge_count += 1

    # Language breakdown across file nodes
    lang_counts: Dict[str, int] = defaultdict(int)
    for node in nodes_map.values():
        if node.node_type == "file" and node.language:
            lang_counts[node.language] += 1

    total_nodes = len(nodes_map)
    total_edges = len(all_edges)
    truncated = False

    # Bounded node selection prioritizing connected internal files cleanly
    def _node_rank(n: DependencyGraphNode) -> Tuple[int, int, str]:
        type_prio = 0 if n.node_type == "file" else (1 if n.node_type == "unresolved_module" else 2)
        degree = int(n.metadata.get("in_degree", 0)) + int(n.metadata.get("out_degree", 0))
        return (type_prio, -degree, n.id)

    sorted_nodes = sorted(nodes_map.values(), key=_node_rank)
    if len(sorted_nodes) > max_nodes:
        kept_nodes = sorted_nodes[:max_nodes]
        truncated = True
    else:
        kept_nodes = sorted_nodes
    kept_ids = {n.id for n in kept_nodes}

    filtered_edges = [e for e in all_edges if e.source in kept_ids and e.target in kept_ids]
    # Sort edges prioritizing internal/unresolved links before external edges when capping
    filtered_edges.sort(
        key=lambda e: (
            0 if e.relationship_type == "imports_file" else (1 if e.relationship_type == "unresolved_import" else 2),
            e.source,
            e.target,
        )
    )
    if len(filtered_edges) > max_edges:
        kept_edges = filtered_edges[:max_edges]
        truncated = True
    else:
        kept_edges = filtered_edges

    # Canonical deterministic display order for response stability
    kept_nodes.sort(
        key=lambda n: (
            0 if n.node_type == "file" else (1 if n.node_type == "unresolved_module" else 2),
            n.file_path or n.label,
            n.id,
        )
    )
    kept_edges.sort(key=lambda e: (e.source, e.target, e.relationship_type))

    stats = DependencyGraphStats(
        total_files_considered=len(matched_source_files),
        total_nodes=total_nodes,
        total_edges=total_edges,
        displayed_nodes=len(kept_nodes),
        displayed_edges=len(kept_edges),
        internal_file_nodes=sum(1 for n in nodes_map.values() if n.node_type == "file"),
        external_module_nodes=sum(1 for n in nodes_map.values() if n.node_type == "external_module"),
        unresolved_module_nodes=sum(1 for n in nodes_map.values() if n.node_type == "unresolved_module"),
        internal_edges=sum(1 for e in all_edges if e.relationship_type == "imports_file"),
        external_edges=sum(1 for e in all_edges if e.relationship_type == "imports_module"),
        unresolved_edges=sum(1 for e in all_edges if e.relationship_type == "unresolved_import"),
        cycle_groups_count=cycle_groups,
        cyclic_nodes_count=len(cyclic_nodes),
        cyclic_edges_count=cyclic_edge_count,
        languages=dict(sorted(lang_counts.items())),
        truncated=truncated,
    )

    return DependencyGraphData(
        nodes=kept_nodes,
        edges=kept_edges,
        stats=stats,
    )
