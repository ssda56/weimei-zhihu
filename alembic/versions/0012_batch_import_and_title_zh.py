"""Durable local literature imports and auxiliary titles."""

import sqlalchemy as sa

from alembic import op

revision = "0012_batch_import_and_title_zh"
down_revision = "0011_pubmed_fulltext_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for key, size in (("title_zh", 512), ("collection_name", 128)):
        op.add_column(
            "t_knowledge_doc", sa.Column(key, sa.String(size), nullable=False, server_default="")
        )
    op.create_table(
        "t_rag_import_session",
        sa.Column("uid", sa.String(32), primary_key=True),
        sa.Column("owner", sa.BigInteger(), nullable=False),
        sa.Column("request_key", sa.String(128)),
        sa.Column("status", sa.String(24), nullable=False, index=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False, index=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.UniqueConstraint("owner", "request_key", name="uq_batch_request"),
    )
    op.create_table(
        "t_rag_import_item",
        sa.Column(
            "session_uid",
            sa.String(32),
            sa.ForeignKey("t_rag_import_session.uid", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("item_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("status", sa.String(24), nullable=False, index=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("t_rag_import_item")
    op.drop_table("t_rag_import_session")
    for key in ("collection_name", "title_zh"):
        op.drop_column("t_knowledge_doc", key)
