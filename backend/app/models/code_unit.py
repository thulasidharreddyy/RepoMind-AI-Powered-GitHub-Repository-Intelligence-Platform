"""
RepoMind Database Models – Code Units (Phase 3)
================================================
Stores structured AST-extracted code units (functions, classes, methods,
imports, docstrings) linked to repository files and tracked by SHA-256 hash.
"""

import uuid
from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import relationship
from app.database.session import Base


class CodeUnit(Base):
    """
    Represents a structural code element extracted via Tree-sitter from a source file.
    """
    __tablename__ = "code_units"
    __table_args__ = (
        Index("ix_code_units_repo_file", "repository_id", "file_path"),
        Index("ix_code_units_file_type", "file_id", "unit_type"),
        Index("ix_code_units_repo_embed_status", "repository_id", "embedding_status"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repository_files.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file_path = Column(String(1000), nullable=False, index=True)
    language = Column(String(50), nullable=False, index=True)
    # Valid values: function | class | method | import | docstring
    unit_type = Column(String(50), nullable=False, index=True)
    name = Column(String(500), nullable=True, index=True)
    qualified_name = Column(String(1000), nullable=True)
    start_line = Column(Integer, nullable=False)
    end_line = Column(Integer, nullable=False)
    source_text = Column(Text, nullable=False)
    docstring = Column(Text, nullable=True)
    file_hash = Column(String(64), nullable=False, index=True)
    metadata_json = Column(JSON, nullable=True)

    # Phase 4: Embeddings & Vector Database tracking
    # Status: pending | embedded | skipped | error
    embedding_status = Column(
        String(30),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )
    embedded_hash = Column(String(64), nullable=True, index=True)
    embedded_model = Column(String(150), nullable=True)
    embedded_at = Column(DateTime(timezone=True), nullable=True)
    embedding_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    repository = relationship("Repository", back_populates="code_units")
    file = relationship("RepositoryFile", back_populates="code_units")

    def __repr__(self) -> str:
        return f"<CodeUnit {self.unit_type}:{self.name} {self.file_path}:{self.start_line}-{self.end_line}>"
