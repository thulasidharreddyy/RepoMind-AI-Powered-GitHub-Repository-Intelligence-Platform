"""
RepoMind Schemas – Architecture & Dependency Graph (Phase 8)
============================================================
Pydantic v2 contracts for repository dependency graphs and Mermaid architecture
diagrams exposed via `/api/v1/repositories/{repo_id}/dependency-graph`.
"""

from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, Field


class DependencyGraphNodeResponse(BaseModel):
    """Single node (file or imported module) in the dependency graph."""

    id: str
    label: str
    file_path: Optional[str] = None
    node_type: str  # file | external_module | unresolved_module
    language: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DependencyGraphEdgeResponse(BaseModel):
    """Directed edge representing deduplicated import relationships."""

    id: str
    source: str
    target: str
    relationship_type: str  # imports_file | imports_module | unresolved_import
    resolved: bool
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DependencyGraphStatsResponse(BaseModel):
    """Graph-level metrics, language breakdown, cycle counts, and bounds."""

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
    languages: Dict[str, int] = Field(default_factory=dict)
    truncated: bool = False


class RepositoryDependencyGraphResponse(BaseModel):
    """Complete Phase 8 dependency graph & Mermaid payload for one repository."""

    repository_id: UUID
    full_name: str
    status: str
    default_branch: str
    supported_languages: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    nodes: List[DependencyGraphNodeResponse] = Field(default_factory=list)
    edges: List[DependencyGraphEdgeResponse] = Field(default_factory=list)
    stats: DependencyGraphStatsResponse
    mermaid_diagram: Optional[str] = None
    mermaid_truncated: bool = False
    mermaid_warning: Optional[str] = None
    empty_reason: Optional[str] = None
