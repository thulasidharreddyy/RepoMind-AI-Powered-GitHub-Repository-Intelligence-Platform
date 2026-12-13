"""
RepoMind Schemas – Repository Data Transfer Objects
===================================================
Pydantic v2 schemas for validating API requests and serializing responses.
"""

from datetime import datetime
from typing import Optional, List
from uuid import UUID
from pydantic import BaseModel, Field, ConfigDict, field_validator


class RepositoryConnectRequest(BaseModel):
    """Payload for connecting a new repository."""
    url: str = Field(
        ...,
        description="Public or private GitHub repository URL (e.g. https://github.com/owner/repo)",
        json_schema_extra={"example": "https://github.com/tiangolo/fastapi"},
    )
    token: Optional[str] = Field(
        None,
        description="Optional personal access token (PAT) for authorized private repositories",
        json_schema_extra={"example": "ghp_xxxxxxxxxxxxxxxxxxxx"},
    )

    @field_validator("url")
    @classmethod
    def clean_url(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("URL cannot be empty")
        return v.strip()


class RepositoryFileResponse(BaseModel):
    """Metadata summary of a single repository file in tree view."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    path: str
    size_bytes: int
    sha: Optional[str] = None
    extension: Optional[str] = None
    is_binary: bool
    is_ignored: bool


class RepositoryFileContentResponse(BaseModel):
    """File content response for source inspection."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    path: str
    size_bytes: int
    is_binary: bool
    content: Optional[str] = None


class RepositoryResponse(BaseModel):
    """Complete summary of a connected repository."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner: str
    name: str
    full_name: str
    url: str
    description: Optional[str] = None
    default_branch: str
    is_private: bool
    language: Optional[str] = None
    stars_count: int
    forks_count: int
    open_issues_count: int
    size_kb: int
    has_token: bool = False
    masked_token: Optional[str] = None
    status: str
    status_message: Optional[str] = None
    embedding_status: str = "pending"
    embedding_status_message: Optional[str] = None
    embedded_units_count: int = 0
    last_embedded_at: Optional[datetime] = None
    deletion_requested_at: Optional[datetime] = None
    last_commit_sha: Optional[str] = None
    last_commit_message: Optional[str] = None
    total_files: int
    processed_files: int
    created_at: datetime
    updated_at: datetime


class RepositoryStatusResponse(BaseModel):
    """Progress and status of repository ingestion."""
    id: UUID
    full_name: str
    status: str
    status_message: Optional[str] = None
    total_files: int
    processed_files: int
    progress_percent: float = 0.0


class RepositoryTreeResponse(BaseModel):
    """Full hierarchical file tree list."""
    repository_id: UUID
    full_name: str
    default_branch: str
    total_files: int
    files: List[RepositoryFileResponse]
