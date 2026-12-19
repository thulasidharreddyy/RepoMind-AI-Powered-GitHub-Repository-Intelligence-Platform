"""
RepoMind Database Models – Users & Ownership Identity (Phase 9)
=================================================================
Stores authenticated platform users, bcrypt password hashes, account status,
and ownership relationships to repositories, RAG conversations, agent runs, and
multi-repository comparisons.
"""

import uuid
from sqlalchemy import Boolean, Column, DateTime, String, Uuid, func
from sqlalchemy.orm import relationship

from app.database.session import Base


class User(Base):
    """Authenticated RepoMind user owning repositories and analysis artifacts."""

    __tablename__ = "users"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(320), nullable=False, unique=True, index=True)
    full_name = Column(String(120), nullable=True)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # All relationships default to lazy="noload" so authenticating a user
    # never triggers eager loading of owned repositories or their files.
    repositories = relationship("Repository", back_populates="user", lazy="noload")
    conversations = relationship("Conversation", back_populates="user", lazy="noload")
    agent_runs = relationship("AgentRun", back_populates="user", lazy="noload")
    comparisons = relationship("Comparison", back_populates="user", lazy="noload")

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email} active={self.is_active}>"
