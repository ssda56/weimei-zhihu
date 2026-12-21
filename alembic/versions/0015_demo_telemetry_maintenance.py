"""Demo telemetry maintenance leases and AI scenario state."""

import sqlalchemy as sa

from alembic import op

revision = "0015_demo_telemetry_maintenance"
down_revision = "0014_batch_upload_lease"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "t_demo_patch_policy",
        sa.Column(
            "auto_telemetry_enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")
        ),
    )
    op.add_column("t_demo_patch_policy", sa.Column("last_sampled_at", sa.DateTime(), nullable=True))
    op.add_column(
        "t_demo_patch_policy",
        sa.Column("last_sample_error", sa.String(255), nullable=True),
    )
    op.add_column(
        "t_demo_patch_policy",
        sa.Column("sample_lease_owner", sa.String(64), nullable=True),
    )
    op.add_column(
        "t_demo_patch_policy",
        sa.Column("sample_lease_expires_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_t_demo_patch_policy_sample_lease_expires_at",
        "t_demo_patch_policy",
        ["sample_lease_expires_at"],
        unique=False,
    )
    op.add_column(
        "t_demo_patch_policy",
        sa.Column(
            "demo_scenario_mode",
            sa.String(24),
            nullable=False,
            server_default="STANDARD",
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_t_demo_patch_policy_sample_lease_expires_at",
        table_name="t_demo_patch_policy",
    )
    op.drop_column("t_demo_patch_policy", "demo_scenario_mode")
    op.drop_column("t_demo_patch_policy", "sample_lease_expires_at")
    op.drop_column("t_demo_patch_policy", "sample_lease_owner")
    op.drop_column("t_demo_patch_policy", "last_sample_error")
    op.drop_column("t_demo_patch_policy", "last_sampled_at")
    op.drop_column("t_demo_patch_policy", "auto_telemetry_enabled")
