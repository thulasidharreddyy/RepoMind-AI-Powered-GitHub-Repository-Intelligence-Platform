"""
RepoMind Architecture & Dependency Visualization (Phase 8)
=========================================================
Read-only extraction, resolution, directed graph construction, and Mermaid
diagram generation derived from Phase 3 Tree-sitter `CodeUnit` records and
`RepositoryFile` metadata scoped to a single repository.
"""

from app.architecture.graph_builder import (
    DependencyGraphData,
    DependencyGraphEdge,
    DependencyGraphNode,
    DependencyGraphStats,
    build_dependency_graph,
)
from app.architecture.import_extractor import (
    EXTRACTION_LIMITATIONS,
    SUPPORTED_GRAPH_LANGUAGES,
    ExtractedImportDependency,
    extract_repository_dependencies,
    normalize_repo_relative_path,
)
from app.architecture.mermaid_generator import (
    MermaidDiagramResult,
    generate_mermaid_diagram,
)

__all__ = [
    "DependencyGraphData",
    "DependencyGraphEdge",
    "DependencyGraphNode",
    "DependencyGraphStats",
    "EXTRACTION_LIMITATIONS",
    "ExtractedImportDependency",
    "MermaidDiagramResult",
    "SUPPORTED_GRAPH_LANGUAGES",
    "build_dependency_graph",
    "extract_repository_dependencies",
    "generate_mermaid_diagram",
    "normalize_repo_relative_path",
]
