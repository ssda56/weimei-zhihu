"""Enforce ACTIVE flag consistency even when SQL comparisons evaluate to UNKNOWN."""

import sqlalchemy as sa

from alembic import op

revision = "0006_session_flag_check"
down_revision = "0005_schema_cleanup_rag_metadata"
branch_labels = None
depends_on = None

TABLE = "t_monitoring_session"
NAME = "ck_session_active_flag"
OLD = "(status = 'ACTIVE' AND active_flag = 1) OR (status <> 'ACTIVE' AND active_flag IS NULL)"
STRICT = (
    "(status = 'ACTIVE' AND active_flag IS NOT NULL AND active_flag = 1) "
    "OR (status <> 'ACTIVE' AND active_flag IS NULL)"
)


def upgrade() -> None:
    bind = op.get_bind()
    # Derive the flag from status. Never choose which conflicting session to close.
    for key in ("wound_id", "device_id"):
        if bind.execute(
            sa.text(
                f"SELECT {key} FROM t_monitoring_session WHERE status = 'ACTIVE' "
                f"GROUP BY {key} HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).first():
            raise RuntimeError(f"Resolve duplicate ACTIVE sessions for {key} before upgrading")
    op.execute(
        "UPDATE t_monitoring_session SET active_flag = NULL "
        "WHERE status <> 'ACTIVE' AND active_flag IS NOT NULL"
    )
    op.execute(
        "UPDATE t_monitoring_session SET active_flag = 1 "
        "WHERE status = 'ACTIVE' AND (active_flag IS NULL OR active_flag <> 1)"
    )
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.create_check_constraint(NAME, STRICT)
    else:
        op.execute(f"ALTER TABLE {TABLE} DROP CHECK {NAME}, ADD CONSTRAINT {NAME} CHECK ({STRICT})")


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_constraint(NAME, type_="check")
    else:
        op.execute(f"ALTER TABLE {TABLE} DROP CHECK {NAME}, ADD CONSTRAINT {NAME} CHECK ({OLD})")
