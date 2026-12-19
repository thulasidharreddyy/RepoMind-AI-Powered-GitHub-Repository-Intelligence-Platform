"""
RepoMind Database Models – Phase 7 Multi-Repository Comparisons
===============================================================
Stores side-by-side multi-repository comparison runs, deterministic structural metrics,
structured comparison outputs, and side-scoped PostgreSQL-reconciled source citations.

FK retention policy (Phase 7):
  - `repository_a_id`, `repository_b_id`, and `comparison_source_references.repository_id`
    use `ON DELETE SET NULL` while persisting non-null repository full-name and source
    metadata snapshots so completed historical comparisons survive repository deletion.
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


class Comparison(Base):
    """Represents a persisted Phase 7 two-repository comparison execution."""

    __tablename__ = "comparisons"
    __table_args__ = (
        Index("ix_comparisons_created_at", "created_at"),
        CheckConstraint(
            "repository_a_id IS NULL OR repository_b_id IS NULL OR repository_a_id <> repository_b_id",
            name="ck_comparisons_distinct_repos",
        ),
        CheckConstraint(
            "(NOT grounded) OR (grounding_status = 'grounded' AND NOT abstained AND evidence_available)",
            name="ck_comparisons_grounding_invariant",
        ),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    repository_a_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    repository_b_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    repository_a_full_name = Column(String(200), nullable=False)
    repository_b_full_name = Column(String(200), nullable=False)

    query = Column(Text, nullable=False)
    focus_areas_json = Column(JSON, nullable=True)

    # Lifecycle status: running | completed | abstained | failed | timed_out | cancelled
    status = Column(String(30), nullable=False, default="running", index=True)
    evidence_available = Column(Boolean, nullable=False, default=False, server_default="false")
    grounded = Column(Boolean, nullable=False, default=False, server_default="false")
    # Grounding status: grounded | partially_grounded | evidence_only | ungrounded | abstained
    grounding_status = Column(
        String(30),
        nullable=False,
        default="ungrounded",
        server_default="ungrounded",
    )
    abstained = Column(Boolean, nullable=False, default=False, server_default="false")

    repo_a_metrics_json = Column(JSON, nullable=True)
    repo_b_metrics_json = Column(JSON, nullable=True)
    comparison_result_json = Column(JSON, nullable=True)
    summary_markdown = Column(Text, nullable=True)
    rejected_citations_json = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)

    model_name = Column(String(150), nullable=True)
    embedding_model = Column(String(150), nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    total_latency_ms = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    user = relationship("User", back_populates="comparisons", lazy="noload")
    repository_a = relationship("Repository", foreign_keys=[repository_a_id], lazy="noload")
    repository_b = relationship("Repository", foreign_keys=[repository_b_id], lazy="noload")
    source_references = relationship(
        "ComparisonSourceReference",
        back_populates="comparison",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ComparisonSourceReference.rank",
        lazy="noload",
    )

    def __repr__(self) -> str:
        return (
            f"<Comparison id={self.id} "
            f"{self.repository_a_full_name} vs {self.repository_b_full_name} "
            f"status={self.status}>"
        )


class ComparisonSourceReference(Base):
    """Snapshot-persisted repository-side code citation reconciled against PostgreSQL."""

    __tablename__ = "comparison_source_references"
    __table_args__ = (
        Index("ix_comparison_source_refs_comp_side_rank", "comparison_id", "repository_side", "rank"),
        CheckConstraint(
            "repository_side IN ('A', 'B')",
            name="ck_comparison_source_refs_side",
        ),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    comparison_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("comparisons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repository_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("repositories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    code_unit_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("code_units.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    repository_side = Column(String(1), nullable=False)  # 'A' | 'B'
    rank = Column(Integer, nullable=False)
    file_path = Column(String(1000), nullable=False)
    language = Column(String(50), nullable=True)
    unit_type = Column(String(50), nullable=True)
    symbol_name = Column(String(1000), nullable=True)
    start_line = Column(Integer, nullable=False)
    end_line = Column(Integer, nullable=False)
    similarity_score = Column(Float, nullable=False, default=1.0)
    snippet = Column(Text, nullable=True)
    included_in_prompt = Column(Boolean, nullable=True)
    cited_in_answer = Column(Boolean, nullable=False, default=False, server_default="false")

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    comparison = relationship("Comparison", back_populates="source_references")

    def __repr__(self) -> str:
        return (
            f"<ComparisonSourceReference [{self.repository_side}:{self.file_path}:"
            f"{self.start_line}-{self.end_line}] cited={self.cited_in_answer}>"
        )
