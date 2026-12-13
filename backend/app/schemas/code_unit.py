"""
RepoMind Schemas – Code Intelligence Data Transfer Objects (Phase 3)
====================================================================
Pydantic v2 schemas for AST-extracted code units and repository analysis summaries.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict


class CodeUnitResponse(BaseModel):
    """Single extracted AST code unit."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    repository_id: UUID
    file_id: UUID
    file_path: str
    language: str
    unit_type: str
    name: Optional[str] = None
    qualified_name: Optional[str] = None
    start_line: int
    end_line: int
    source_text: str
    docstring: Optional[str] = None
    file_hash: str
    metadata_json: Optional[Dict[str, Any]] = None
    embedding_status: str = "pending"
    embedded_hash: Optional[str] = None
    embedded_model: Optional[str] = None
    embedded_at: Optional[datetime] = None
    created_at: datetime


class CodeUnitListResponse(BaseModel):
    """Filtered code unit listing for a repository."""
    repository_id: UUID
    full_name: str
    total: int
    items: List[CodeUnitResponse]


class RepositoryAnalysisSummaryResponse(BaseModel):
    """Summary of Code Intelligence parsing & hash tracking for a repository."""
    repository_id: UUID
    full_name: str
    status: str
    total_files: int
    parsed_files: int
    skipped_files: int
    error_files: int
    total_code_units: int
    languages: Dict[str, int]
    unit_types: Dict[str, int]
