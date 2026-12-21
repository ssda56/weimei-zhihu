"""Cross-process batch upload chunks and database leases."""

import sqlalchemy as sa

from alembic import op

revision = "0014_batch_upload_lease"
down_revision = "0013_telemetry_isolation_lacs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("t_rag_import_session", sa.Column("lease_owner", sa.String(64), nullable=True))
    op.add_column(
        "t_rag_import_session", sa.Column("lease_expires_at", sa.DateTime(), nullable=True)
    )
    op.create_index(
        "ix_t_rag_import_session_lease_owner",
        "t_rag_import_session",
        ["lease_owner"],
        unique=False,
    )
    op.create_index(
        "ix_t_rag_import_session_lease_expires_at",
        "t_rag_import_session",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "t_rag_import_chunk",
        sa.Column(
            "session_uid",
            sa.String(32),
            sa.ForeignKey("t_rag_import_session.uid", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("file_index", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("chunk_index", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("t_rag_import_chunk")
    op.drop_index("ix_t_rag_import_session_lease_expires_at", table_name="t_rag_import_session")
    op.drop_index("ix_t_rag_import_session_lease_owner", table_name="t_rag_import_session")
    op.drop_column("t_rag_import_session", "lease_expires_at")
    op.drop_column("t_rag_import_session", "lease_owner")
