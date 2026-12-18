"""Allow NULL infection_risk_score on t_ai_report when no kinetics assessment exists.

Historical rows with integer scores (including legitimate 15-point assessments) are
strictly preserved untouched during upgrade. Downgrade restores NOT NULL only when no
NULL rows exist (raising a clear error otherwise to avoid fabricating clinical scores).

Revision ID: 0003_nullable_report_risk_score
Revises: 0002_session_active_uniqueness
Create Date: 2026-12-18 21:50:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_nullable_report_risk_score"
down_revision: str | None = "0002_session_active_uniqueness"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("t_ai_report") as batch_op:
        batch_op.alter_column(
            "infection_risk_score",
            existing_type=sa.Integer(),
            nullable=True,
        )


def downgrade() -> None:
    # Guard against silently fabricating scores if NULL rows were written under 0003.
    bind = op.get_bind()
    if bind is not None and not op.get_context().as_sql:
        null_count = bind.execute(
            sa.text("SELECT COUNT(*) FROM t_ai_report WHERE infection_risk_score IS NULL")
        ).scalar()
        if null_count and int(null_count) > 0:
            raise RuntimeError(
                f"Cannot downgrade 0003_nullable_report_risk_score: {null_count} row(s) in "
                "t_ai_report have NULL infection_risk_score. Resolve or archive them before "
                "restoring NOT NULL."
            )
    with op.batch_alter_table("t_ai_report") as batch_op:
        batch_op.alter_column(
            "infection_risk_score",
            existing_type=sa.Integer(),
            nullable=False,
        )
