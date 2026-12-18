"""Track independent generations of the 16-bit sensor counter."""

import sqlalchemy as sa

from alembic import op

revision = "0004_sensor_reading_seq_epoch"
down_revision = "0003_nullable_report_risk_score"
branch_labels = None
depends_on = None

TABLE = "t_sensor_reading"
OLD = "uk_session_seq"
NEW = "uk_session_epoch_seq"


def upgrade() -> None:
    column = sa.Column("seq_epoch", sa.Integer(), nullable=False, server_default="0")
    keys = ["session_id", "seq_epoch", "seq_no"]
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(column)
            batch.create_unique_constraint(NEW, keys)
            batch.drop_constraint(OLD, type_="unique")
    else:
        op.add_column(TABLE, column)
        # InnoDB must retain an index starting with the session foreign key.
        op.create_unique_constraint(NEW, TABLE, keys)
        op.drop_constraint(OLD, TABLE, type_="unique")


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Downgrade requires a live connection to check sequence generations")
    bind = op.get_bind()
    if bind.scalar(
        sa.text("SELECT 1 FROM t_sensor_reading WHERE seq_epoch > 0 LIMIT 1")
    ) or bind.scalar(
        sa.text(
            "SELECT 1 FROM t_sensor_reading GROUP BY session_id, seq_no HAVING COUNT(*) > 1 LIMIT 1"
        )
    ):
        raise RuntimeError("Cannot downgrade 0004: nonzero seq_epoch or duplicate session sequence")
    keys = ["session_id", "seq_no"]
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.create_unique_constraint(OLD, keys)
            batch.drop_constraint(NEW, type_="unique")
            batch.drop_column("seq_epoch")
    else:
        op.create_unique_constraint(OLD, TABLE, keys)
        op.drop_constraint(NEW, TABLE, type_="unique")
        op.drop_column(TABLE, "seq_epoch")
