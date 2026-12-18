"""Enforce single ACTIVE monitoring session per wound and per device.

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
    if dialect == "mysql":
        op.execute(
            "ALTER TABLE t_monitoring_session "
            "ADD COLUMN active_wound_id BIGINT "
            "GENERATED ALWAYS AS (IF(status = 'ACTIVE', wound_id, NULL)) STORED, "
            "ADD COLUMN active_device_id BIGINT "
            "GENERATED ALWAYS AS (IF(status = 'ACTIVE', device_id, NULL)) STORED"
        )
        op.create_index(
            "uq_active_session_wound",
            "t_monitoring_session",
            ["active_wound_id"],
            unique=True,
        )
        op.create_index(
            "uq_active_session_device",
            "t_monitoring_session",
            ["active_device_id"],
            unique=True,
        )
    elif dialect == "sqlite":
        op.create_index(
            "uq_active_session_wound",
            "t_monitoring_session",
            ["wound_id"],
            unique=True,
            sqlite_where=sa.text("status = 'ACTIVE'"),
        )
        op.create_index(
            "uq_active_session_device",
            "t_monitoring_session",
            ["device_id"],
            unique=True,
            sqlite_where=sa.text("status = 'ACTIVE'"),
        )
    else:
        raise NotImplementedError(f"Unsupported database dialect for migration 0002: {dialect}")


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "mysql":
        op.drop_index("uq_active_session_device", table_name="t_monitoring_session")
        op.drop_index("uq_active_session_wound", table_name="t_monitoring_session")
        op.execute(
            "ALTER TABLE t_monitoring_session "
            "DROP COLUMN active_device_id, "
            "DROP COLUMN active_wound_id"
        )
    elif dialect == "sqlite":
        op.drop_index("uq_active_session_device", table_name="t_monitoring_session")
        op.drop_index("uq_active_session_wound", table_name="t_monitoring_session")
    else:
        raise NotImplementedError(f"Unsupported database dialect for downgrade 0002: {dialect}")
