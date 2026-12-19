"""
RepoMind Database Models – Phase 6 LangGraph Agent Execution History
=====================================================================
Stores multi-agent orchestration runs, bounded step/tool execution logs,
and verified code/file source references without Phase 9 user fields.
"""

import uuid
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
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


class AgentRun(Base):
    """Represents a single orchestrated Phase 6 agent (or direct RAG bypass) execution."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_runs_repo_created", "repository_id", "created_at"),
        CheckConstraint(
            "(NOT grounded) OR (grounding_status = 'grounded' AND NOT abstained AND evidence_available)",
            name="ck_agent_runs_grounding_invariant",
        ),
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
        nullable=False,
        index=True,
    )
    conversation_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    query = Column(Text, nullable=False)
    requested_agent = Column(String(50), nullable=True)
    routed_agent = Column(String(50), nullable=False, index=True)
    routing_reason = Column(Text, nullable=True)
    used_rag_bypass = Column(Boolean, nullable=False, default=False, server_default="false")
    evidence_available = Column(Boolean, nullable=False, default=False, server_default="false")
    grounded = Column(Boolean, nullable=False, default=False, server_default="false")
    grounding_status = Column(String(30), nullable=False, default="ungrounded", server_default="ungrounded")
    abstained = Column(Boolean, nullable=False, default=False, server_default="false")
    status = Column(String(30), nullable=False, default="running", index=True)
    final_answer = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    steps_executed = Column(Integer, nullable=False, default=0, server_default="0")
    tool_calls_count = Column(Integer, nullable=False, default=0, server_default="0")
    model_name = Column(String(150), nullable=True)
    total_latency_ms = Column(Integer, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    rejected_citations_json = Column(JSON, nullable=True)
    findings_json = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User", back_populates="agent_runs", lazy="noload")
    repository = relationship("Repository", back_populates="agent_runs")
    steps = relationship(
        "AgentStepLog",
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentStepLog.step_index",
        lazy="noload",
    )
    source_references = relationship(
        "AgentSourceReference",
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentSourceReference.rank",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return f"<AgentRun id={self.id} route={self.routed_agent} status={self.status}>"


class AgentStepLog(Base):
    """Audit trail entry for a single router, tool, specialist, or aggregator transition."""

    __tablename__ = "agent_step_logs"
    __table_args__ = (
        Index("ix_agent_step_logs_run_idx", "run_id", "step_index"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_index = Column(Integer, nullable=False)
    node_name = Column(String(80), nullable=False)
    agent_name = Column(String(50), nullable=True)
    tool_name = Column(String(80), nullable=True)
    tool_args_json = Column(JSON, nullable=True)
    summary = Column(Text, nullable=True)
    latency_ms = Column(Integer, nullable=False, default=0, server_default="0")
    status = Column(String(30), nullable=False, default="completed")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    run = relationship("AgentRun", back_populates="steps")


class AgentSourceReference(Base):
    """Snapshot-persisted code citation reconciled against PostgreSQL for an AgentRun."""

    __tablename__ = "agent_source_references"
    __table_args__ = (
        Index("ix_agent_source_refs_run_rank", "run_id", "rank"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="CASCADE"),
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
    similarity_score = Column(Float, nullable=False, default=1.0)
    snippet = Column(Text, nullable=True)
    cited_in_answer = Column(Boolean, nullable=False, default=False)
    included_in_prompt = Column(Boolean, nullable=True)
    agent_name = Column(String(50), nullable=True)
    source_tool = Column(String(50), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    run = relationship("AgentRun", back_populates="source_references")
