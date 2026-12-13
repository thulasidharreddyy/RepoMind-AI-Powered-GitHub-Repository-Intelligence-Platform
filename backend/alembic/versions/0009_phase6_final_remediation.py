"""Reconcile legacy grounding booleans with grounding_status and enforce DB invariant

Revision ID: 0009_phase6_final_remediation
Revises: 0008_phase6_audit_remediation
Create Date: 2026-12-13 01:55:00.000000

Backfill Semantics:
  1. Abstained runs (`abstained = true` OR `status = 'abstained'`) are normalized to:
     `abstained = true`, `evidence_available = false`, `grounding_status = 'abstained'`, `grounded = false`.
  2. Non-completed runs (`status IN ('running', 'failed', 'timed_out', 'cancelled')`) are
     normalized to `grounding_status = 'ungrounded'`, `grounded = false`, preserving `evidence_available`
     from prompt-included references.
  3. Completed non-abstained runs with zero prompt-included references are normalized to:
     `evidence_available = false`, `grounding_status = 'ungrounded'`, `grounded = false`.
  4. Completed runs with prompt-included evidence and zero `cited_in_answer = true` references:
     - Become `'ungrounded'` (`grounded = false`) when non-empty `rejected_citations_json` exists.
     - Otherwise become `'evidence_only'` (`grounded = false`) — eliminating contradictory `(evidence_only, grounded=true)`.
  5. Completed runs with valid `cited_in_answer = true` references:
     - Remain `'grounded'` (`grounded = true`) ONLY when zero rejected citations exist, zero findings have
       `"evidence_verified": false`, and either `used_rag_bypass = true` or `grounding_status = 'grounded' AND grounded = true`.
     - Otherwise conservatively normalize to `'partially_grounded'` (`grounded = false`), preventing legacy `0007`
       runs without claim-level verification from claiming full `grounded = true`.
  6. Adds PostgreSQL `CHECK` constraint `ck_agent_runs_grounding_invariant` guaranteeing
     `grounded = true` can NEVER coexist with `evidence_only`, `partially_grounded`, `ungrounded`, or `abstained`.
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009_phase6_final_remediation"
down_revision: Union[str, None] = "0008_phase6_audit_remediation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        WITH computed AS (
            SELECT
                ar.id AS run_id,
                (COALESCE(ar.abstained, false) = true OR ar.status = 'abstained') AS new_abstained,
                CASE
                    WHEN (COALESCE(ar.abstained, false) = true OR ar.status = 'abstained') THEN false
                    ELSE EXISTS (
                        SELECT 1 FROM agent_source_references r
                        WHERE r.run_id = ar.id AND r.included_in_prompt = true
                    )
                END AS new_evidence_available,
                CASE
                    WHEN (COALESCE(ar.abstained, false) = true OR ar.status = 'abstained') THEN 'abstained'
                    WHEN ar.status IN ('running', 'failed', 'timed_out', 'cancelled') THEN 'ungrounded'
                    WHEN NOT EXISTS (
                        SELECT 1 FROM agent_source_references r
                        WHERE r.run_id = ar.id AND r.included_in_prompt = true
                    ) THEN 'ungrounded'
                    WHEN EXISTS (
                        SELECT 1 FROM agent_source_references r
                        WHERE r.run_id = ar.id AND r.cited_in_answer = true
                    ) AND NOT (
                        CASE
                            WHEN ar.rejected_citations_json IS NOT NULL
                                AND json_typeof(ar.rejected_citations_json) = 'array'
                            THEN json_array_length(ar.rejected_citations_json) > 0
                            ELSE false
                        END
                    ) THEN
                        CASE
                            WHEN (
                                CASE
                                    WHEN ar.findings_json IS NOT NULL
                                        AND json_typeof(ar.findings_json) = 'array'
                                    THEN EXISTS (
                                        SELECT 1
                                        FROM json_array_elements(ar.findings_json) AS f_elem
                                        WHERE COALESCE(CAST(f_elem ->> 'evidence_verified' AS BOOLEAN), false) = false
                                    )
                                    ELSE false
                                END
                            ) THEN 'partially_grounded'
                            WHEN COALESCE(ar.used_rag_bypass, false) = true THEN 'grounded'
                            WHEN ar.grounding_status = 'grounded' AND COALESCE(ar.grounded, false) = true THEN 'grounded'
                            ELSE 'partially_grounded'
                        END
                    WHEN EXISTS (
                        SELECT 1 FROM agent_source_references r
                        WHERE r.run_id = ar.id AND r.cited_in_answer = true
                    ) THEN 'partially_grounded'
                    WHEN (
                        CASE
                            WHEN ar.rejected_citations_json IS NOT NULL
                                AND json_typeof(ar.rejected_citations_json) = 'array'
                            THEN json_array_length(ar.rejected_citations_json) > 0
                            ELSE false
                        END
                    ) THEN 'ungrounded'
                    ELSE 'evidence_only'
                END AS new_grounding_status
            FROM agent_runs ar
        )
        UPDATE agent_runs
        SET
            abstained = computed.new_abstained,
            evidence_available = computed.new_evidence_available,
            grounding_status = computed.new_grounding_status,
            grounded = (computed.new_grounding_status = 'grounded')
        FROM computed
        WHERE agent_runs.id = computed.run_id
        """
    )

    op.create_check_constraint(
        "ck_agent_runs_grounding_invariant",
        "agent_runs",
        "(NOT grounded) OR (grounding_status = 'grounded' AND NOT abstained AND evidence_available)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_agent_runs_grounding_invariant", "agent_runs", type_="check")
