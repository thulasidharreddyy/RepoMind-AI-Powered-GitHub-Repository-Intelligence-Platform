"""
RepoMind Database Models – Repository & Repository Files
=========================================================
SQLAlchemy ORM models representing GitHub repositories and their ingested source files.
"""

import uuid
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import relationship
from app.database.session import Base


class Repository(Base):
    """
    Represents a connected GitHub repository in RepoMind.
    """
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("user_id", "full_name", name="uq_repositories_user_full_name"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    owner = Column(String(100), nullable=False)
    name = Column(String(100), nullable=False)
    full_name = Column(String(200), nullable=False, index=True)
    url = Column(String(500), nullable=False)
    description = Column(Text, nullable=True)
    default_branch = Column(String(100), nullable=False, default="main")
    is_private = Column(Boolean, nullable=False, default=False)
    language = Column(String(50), nullable=True)
    stars_count = Column(Integer, nullable=False, default=0)
    forks_count = Column(Integer, nullable=False, default=0)
    open_issues_count = Column(Integer, nullable=False, default=0)
    size_kb = Column(Integer, nullable=False, default=0)

    # Encrypted personal access token (at rest) for private repos
    encrypted_token = Column(Text, nullable=True)

    # Ingestion status: connected, fetching_tree, fetching_files, parsing, ready, error
    status = Column(String(50), nullable=False, default="connected")
    status_message = Column(Text, nullable=True)

    # Phase 4: Embeddings & Vector Database status tracking + durable deletion recovery
    embedding_status = Column(String(50), nullable=False, default="pending", server_default="pending")
    embedding_status_message = Column(Text, nullable=True)
    embedded_units_count = Column(Integer, nullable=False, default=0, server_default="0")
    last_embedded_at = Column(DateTime(timezone=True), nullable=True)
    deletion_requested_at = Column(DateTime(timezone=True), nullable=True, index=True)

    last_commit_sha = Column(String(100), nullable=True)
    last_commit_message = Column(Text, nullable=True)
    total_files = Column(Integer, nullable=False, default=0)
    processed_files = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user = relationship("User", back_populates="repositories", lazy="noload")
    files = relationship(
        "RepositoryFile",
        back_populates="repository",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    code_units = relationship(
        "CodeUnit",
        back_populates="repository",
        cascade="all, delete-orphan",
        lazy="noload",
    )
    conversations = relationship(
        "Conversation",
        back_populates="repository",
        cascade="all, delete-orphan",
        lazy="noload",
    )
    agent_runs = relationship(
        "AgentRun",
        back_populates="repository",
        cascade="all, delete-orphan",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return f"<Repository {self.full_name} status={self.status}>"


class RepositoryFile(Base):
    """
    Represents an individual file in a connected repository, including hash & parse state.
    """
    __tablename__ = "repository_files"
    __table_args__ = (
        UniqueConstraint("repository_id", "path", name="uq_repository_files_repo_path"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    path = Column(String(1000), nullable=False, index=True)
    size_bytes = Column(Integer, nullable=False, default=0)
    sha = Column(String(100), nullable=True)
    extension = Column(String(50), nullable=True)
    is_binary = Column(Boolean, nullable=False, default=False)
    is_ignored = Column(Boolean, nullable=False, default=False)
    content = Column(Text, nullable=True)

    # Phase 3: Code Intelligence metadata & incremental hash tracking
    content_hash = Column(String(64), nullable=True, index=True)
    language = Column(String(50), nullable=True, index=True)
    parse_status = Column(String(50), nullable=False, default="pending", server_default="pending")
    parse_error = Column(Text, nullable=True)
    parsed_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    repository = relationship("Repository", back_populates="files")
    code_units = relationship(
        "CodeUnit",
        back_populates="file",
        cascade="all, delete-orphan",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return f"<RepositoryFile {self.path} repo={self.repository_id}>"
