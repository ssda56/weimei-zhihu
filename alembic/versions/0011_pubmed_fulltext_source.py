"""Persist verified article provenance without rebuilding SQLite tables."""

import sqlalchemy as sa

from alembic import op

revision = "0011_pubmed_fulltext_source"
down_revision = "0010_demo_patch_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, length in (("fulltext_source_channel", 32), ("fulltext_source_url", 512)):
        op.add_column(
            "t_knowledge_doc", sa.Column(name, sa.String(length), nullable=False, server_default="")
        )


def downgrade() -> None:
    op.drop_column("t_knowledge_doc", "fulltext_source_url")
    op.drop_column("t_knowledge_doc", "fulltext_source_channel")
