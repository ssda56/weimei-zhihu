"""Preserve academic provenance and long PubMed titles."""

import sqlalchemy as sa

from alembic import op

revision = "0009_pubmed_academic_metadata"
down_revision = "0008_rag_doc_lifecycle"
branch_labels = None
depends_on = None


def _change(up: bool) -> None:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    if sqlite:
        # Protect both child levels and the high water mark of permanently deleted ids.
        op.execute("DROP TRIGGER trg_chunk_version")
        op.execute("CREATE TEMP TABLE saved_chunks AS SELECT * FROM t_knowledge_chunk")
        op.execute(
            "CREATE TEMP TABLE saved_sequence AS SELECT seq FROM sqlite_sequence"
            " WHERE name='t_knowledge_doc'"
        )
        op.execute("DELETE FROM t_knowledge_chunk")
    with op.batch_alter_table("t_knowledge_doc", table_kwargs={"sqlite_autoincrement": True}) as b:
        b.alter_column(
            "title",
            existing_type=sa.String(200 if up else 512),
            type_=sa.String(512 if up else 200),
            existing_nullable=False,
        )
        for name in ("authors_json", "publication_types_json", "mesh_terms_json"):
            if up:
                b.add_column(sa.Column(name, sa.Text(), nullable=True))
            else:
                b.drop_column(name)
        for name, length in (("journal", 256), ("fulltext_license", 128)):
            if up:
                b.add_column(sa.Column(name, sa.String(length), nullable=False, server_default=""))
            else:
                b.drop_column(name)
    if sqlite:
        op.execute(
            "UPDATE sqlite_sequence SET seq=max(seq,coalesce("
            "(SELECT seq FROM saved_sequence),0))"
            " WHERE name='t_knowledge_doc'"
        )
        op.execute("DROP TABLE saved_sequence")
        op.execute("INSERT INTO t_knowledge_chunk SELECT * FROM saved_chunks")
        op.execute("DROP TABLE saved_chunks")
        op.execute("""CREATE TRIGGER trg_chunk_version AFTER UPDATE ON t_knowledge_chunk
BEGIN
    UPDATE t_knowledge_doc SET content_version = content_version + 1,
        assertions_version = 0, updated_at = datetime('now', '+8 hours')
    WHERE id IN (OLD.doc_id, NEW.doc_id);
END""")


def upgrade() -> None:
    _change(True)


def downgrade() -> None:
    _change(False)
