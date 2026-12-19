"""Remove redundant unique indexes and track knowledge content and vector state."""

import sqlalchemy as sa

from alembic import op

revision = "0005_schema_cleanup_rag_metadata"
down_revision = "0004_sensor_reading_seq_epoch"
branch_labels = None
depends_on = None

DOC = "t_knowledge_doc"
UNIQUE_COLUMNS = {
    "t_patient": "patient_code",
    "t_user": "username",
    "t_wound": "wound_code",
    "t_device": "device_uid",
    "t_patch": "patch_sn",
    DOC: "file_sha256",
}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, column in UNIQUE_COLUMNS.items():
        name = f"ix_{table}_{column}"
        indexes = inspector.get_indexes(table)
        if not any(
            idx["name"] == name and idx["unique"] and idx["column_names"] == [column]
            for idx in indexes
        ):
            continue
        # MySQL reflects UNIQUE constraints as indexes too. Never drop the sole key.
        if any(
            key["column_names"] == [column] and key["name"] != name
            for key in inspector.get_unique_constraints(table)
        ):
            op.drop_index(name, table_name=table)

    # Backfill before applying NOT NULL, preserving the original publication timestamp.
    op.add_column(DOC, sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE t_knowledge_doc SET updated_at = created_at WHERE updated_at IS NULL")
    with op.batch_alter_table(DOC) as batch:
        batch.alter_column(
            "updated_at",
            existing_type=sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        )
        batch.add_column(
            sa.Column("content_version", sa.Integer(), nullable=False, server_default="1")
        )
        batch.add_column(
            sa.Column(
                "vector_status", sa.String(24), nullable=False, server_default="NOT_CONFIGURED"
            )
        )
        batch.add_column(
            sa.Column("vector_error", sa.String(512), nullable=False, server_default="")
        )
        batch.add_column(sa.Column("vector_indexed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table(DOC) as batch:
        for column in (
            "vector_indexed_at",
            "vector_error",
            "vector_status",
            "content_version",
            "updated_at",
        ):
            batch.drop_column(column)
    inspector = sa.inspect(op.get_bind())
    for table, column in UNIQUE_COLUMNS.items():
        name = f"ix_{table}_{column}"
        if not any(idx["name"] == name for idx in inspector.get_indexes(table)):
            op.create_index(name, table, [column], unique=True)
