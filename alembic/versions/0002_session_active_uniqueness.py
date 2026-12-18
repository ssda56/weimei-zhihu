"""Enforce single ACTIVE monitoring session per wound and per device.

Uses a nullable `active_flag` column (1 when ACTIVE, NULL when CLOSED) paired with
unique indexes `(wound_id, active_flag)` and `(device_id, active_flag)` plus a CHECK
constraint. This works identically across MySQL 8.4 (including tables with
`FOREIGN KEY ... ON DELETE CASCADE` where InnoDB disallows generated columns) and SQLite.

Revision ID: 0002_session_active_uniqueness
Revises: 0001_initial_schema
Create Date: 2026-12-18 19:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_session_active_uniqueness"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.add_column(
        "t_monitoring_session",
        sa.Column("active_flag", sa.SmallInteger(), nullable=True),
    )
    op.execute(
        "UPDATE t_monitoring_session "
        "SET active_flag = CASE WHEN status = 'ACTIVE' THEN 1 ELSE NULL END"
    )
    op.create_index(
        "uq_active_session_wound",
        "t_monitoring_session",
        ["wound_id", "active_flag"],
        unique=True,
    )
    op.create_index(
        "uq_active_session_device",
        "t_monitoring_session",
        ["device_id", "active_flag"],
        unique=True,
    )
    if dialect == "mysql":
        op.execute(
            "ALTER TABLE t_monitoring_session "
            "ADD CONSTRAINT ck_session_active_flag "
            "CHECK ((status = 'ACTIVE' AND active_flag = 1) "
            "OR (status <> 'ACTIVE' AND active_flag IS NULL))"
        )


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "mysql":
        op.execute("ALTER TABLE t_monitoring_session DROP CHECK ck_session_active_flag")
    op.drop_index("uq_active_session_device", table_name="t_monitoring_session")
    op.drop_index("uq_active_session_wound", table_name="t_monitoring_session")
    op.drop_column("t_monitoring_session", "active_flag")
