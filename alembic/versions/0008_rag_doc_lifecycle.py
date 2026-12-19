"""Protect document identity, provenance and vector cleanup history."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)

from alembic import op

revision = "0008_rag_doc_lifecycle"
down_revision = "0007_rag_index_scalability"
branch_labels = None
depends_on = None
AutoBigInt = BigInteger().with_variant(Integer(), "sqlite")
DOC = "t_knowledge_doc"
CHUNK = "t_knowledge_chunk"
AUDIT = "t_knowledge_audit_log"
INDEXES = {
    "lifecycle": "is_deleted status deleted_at created_at",
    "pmcid": "pmcid",
    "doi_norm": "doi_normalized",
    "import_batch": "import_batch_id",
}


def _change(up: bool) -> None:
    sqlite = op.get_bind().dialect.name == "sqlite"
    if sqlite:
        # Rebuilding the parent cascades even with deferred checks. Stage all
        # chunks in SQL and restore both levels in one self-referencing INSERT.
        op.execute("DROP TRIGGER trg_chunk_version")
        op.execute("CREATE TEMP TABLE saved_chunks AS SELECT * FROM t_knowledge_chunk")
        op.execute("DELETE FROM t_knowledge_chunk")
        with op.batch_alter_table(
            CHUNK, recreate="always", table_kwargs={"sqlite_autoincrement": up}
        ):
            pass
    columns = [
        Column("is_deleted", Boolean, nullable=False, server_default=text("0")),
        Column("deleted_at", DateTime, nullable=True),
        Column("deleted_by_user_id", AutoBigInt, nullable=True),
        Column("deleted_by_name", String(64), nullable=False, server_default=""),
        Column("vector_cleanup_pending", Boolean, nullable=False, server_default=text("0")),
        Column("source_origin", String(32), nullable=False, server_default="LOCAL_UPLOAD"),
        Column("external_id", String(128), nullable=True),
        Column("pmid", String(32), nullable=True),
        Column("pmcid", String(32), nullable=True),
        Column("doi_normalized", String(128), nullable=True),
        Column("content_scope", String(24), nullable=False, server_default="FULL_TEXT"),
        Column("import_batch_id", String(64), nullable=True),
    ]
    with op.batch_alter_table(DOC, table_kwargs={"sqlite_autoincrement": up}) as b:
        if up:
            for col in columns:
                # Add the named FK separately for a reversible batch operation.
                b.add_column(col)
            b.create_foreign_key(
                "fk_doc_deleted_by", "t_user", ["deleted_by_user_id"], ["id"], ondelete="SET NULL"
            )
            b.create_unique_constraint("uq_knowledge_doc_pmid", ["pmid"])
            b.create_unique_constraint(
                "uq_knowledge_doc_origin_ext", ["source_origin", "external_id"]
            )
            for name, cols in INDEXES.items():
                b.create_index("idx_knowledge_doc_" + name, cols.split())
        else:
            for name in INDEXES:
                b.drop_index("idx_knowledge_doc_" + name)
            b.drop_constraint("uq_knowledge_doc_origin_ext", type_="unique")
            b.drop_constraint("uq_knowledge_doc_pmid", type_="unique")
            b.drop_constraint("fk_doc_deleted_by", type_="foreignkey")
            for col in reversed(columns):
                b.drop_column(col.name)
    if sqlite:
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
    op.create_table(
        AUDIT,
        Column("id", AutoBigInt, nullable=False, primary_key=True, autoincrement=True),
        Column("doc_id", AutoBigInt, nullable=False),
        Column("file_sha256", String(64), nullable=False, server_default=""),
        Column("doc_title", String(256), nullable=False, server_default=""),
        Column("action", String(32), nullable=False),
        Column(
            "operator_user_id",
            AutoBigInt,
            ForeignKey("t_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        Column("operator_name", String(64), nullable=False, server_default=""),
        Column("detail", String(512), nullable=False, server_default=""),
        Column("pending_vector_chunk_ids_json", Text, nullable=True),
        Column("vector_cleaned_at", DateTime, nullable=True),
        Column("created_at", DateTime, nullable=False),
        Index("idx_knowledge_audit_doc_created", "doc_id", "created_at"),
        Index("idx_knowledge_audit_action_created", "action", "created_at"),
    )


def downgrade() -> None:
    op.drop_table(AUDIT)
    _change(False)
