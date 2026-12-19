"""
RepoMind Database Models – Phase 5 RAG Conversations, Messages & Source Citations
================================================================================
SQLAlchemy ORM models persisting RAG chat sessions, multi-turn Q&A history, and
verified code-unit source citations without Phase 9 user authentication fields.
"""

import uuid
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import relationship
from app.database.session import Base


class Conversation(Base):
    """
    Represents a multi-turn Q&A conversation scoped to a connected repository.
    """
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_repo_updated", "repository_id", "updated_at"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    repository_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    title = Column(String(255), nullable=False)
    model_name = Column(String(150), nullable=False)
    embedding_model = Column(String(150), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user = relationship("User", back_populates="conversations", lazy="noload")
    repository = relationship("Repository", back_populates="conversations")
    messages = relationship(
        "Message",
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.created_at",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return f"<Conversation id={self.id} repo_id={self.repository_id} model={self.model_name}>"


class Message(Base):
    """
    Represents a single user question or assistant answer within a Conversation.
    """
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role = Column(String(20), nullable=False)  # "user" | "assistant"
    content = Column(Text, nullable=False)
    model_name = Column(String(150), nullable=True)
    retrieved_chunks_count = Column(Integer, nullable=False, default=0, server_default="0")
    latency_ms = Column(Integer, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    conversation = relationship("Conversation", back_populates="messages")
    source_references = relationship(
        "SourceReference",
        back_populates="message",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="SourceReference.rank",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return f"<Message id={self.id} role={self.role} conversation_id={self.conversation_id}>"


class SourceReference(Base):
    """
    Represents a verified code citation linked to an assistant Message.
    Metadata is snapshot-persisted so citations remain readable even if source files re-parse.
    """
    __tablename__ = "source_references"
    __table_args__ = (
        Index("ix_source_references_message_rank", "message_id", "rank"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repository_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_unit_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("code_units.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rank = Column(Integer, nullable=False)
    file_path = Column(String(1000), nullable=False)
    language = Column(String(50), nullable=True)
    unit_type = Column(String(50), nullable=True)
    symbol_name = Column(String(1000), nullable=True)
    start_line = Column(Integer, nullable=False)
    end_line = Column(Integer, nullable=False)
    similarity_score = Column(Float, nullable=False)
    snippet = Column(Text, nullable=True)
    cited_in_answer = Column(Boolean, nullable=False, default=False)
    # True=included in LLM prompt, False=retrieved but excluded by budget, None=legacy pre-0006 unknown
    included_in_prompt = Column(Boolean, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    message = relationship("Message", back_populates="source_references")

    def __repr__(self) -> str:
        return (
            f"<SourceReference {self.file_path}:{self.start_line}-{self.end_line} "
            f"score={self.similarity_score}>"
        )
