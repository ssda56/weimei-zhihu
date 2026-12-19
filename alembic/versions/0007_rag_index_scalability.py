"""Version assertion repairs and track chunk changes without scanning text."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "0007_rag_index_scalability"
down_revision = "0006_session_flag_check"
branch_labels = None
depends_on = None

DOC = "t_knowledge_doc"
CHUNK = "t_knowledge_chunk"


def upgrade() -> None:
    op.add_column(
        DOC, sa.Column("assertions_version", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_index(
        "idx_knowledge_doc_status_ver", DOC, ["status", "content_version", "updated_at"]
    )
    op.create_index("idx_doc_assertions_version", DOC, ["assertions_version", "id"])
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(CHUNK, recreate="always") as batch:
            batch.add_column(
                sa.Column(
                    "updated_at",
                    sa.DateTime(),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                )
            )
        op.execute("""CREATE TRIGGER trg_chunk_version AFTER UPDATE ON t_knowledge_chunk
BEGIN
    UPDATE t_knowledge_doc SET content_version = content_version + 1,
        assertions_version = 0, updated_at = datetime('now', '+8 hours')
    WHERE id IN (OLD.doc_id, NEW.doc_id);
END""")
    else:
        op.add_column(
            CHUNK,
            sa.Column(
                "updated_at",
                mysql.DATETIME(fsp=6),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
            ),
        )
    op.create_index("idx_knowledge_chunk_role_updated", CHUNK, ["chunk_role", "updated_at"])


def downgrade() -> None:
    op.drop_index("idx_knowledge_chunk_role_updated", table_name=CHUNK)
    if op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TRIGGER trg_chunk_version")
    with op.batch_alter_table(CHUNK) as batch:
        batch.drop_column("updated_at")
    op.drop_index("idx_doc_assertions_version", table_name=DOC)
    op.drop_index("idx_knowledge_doc_status_ver", table_name=DOC)
    op.drop_column(DOC, "assertions_version")
