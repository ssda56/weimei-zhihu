"""Isolate simulator/clinical telemetry streams and persist the incremental LACS cursor."""

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa

from alembic import op

revision = "0013_telemetry_isolation_lacs"
down_revision = "0012_batch_import_and_title_zh"
branch_labels = None
depends_on = None

READING = "t_sensor_reading"
SESSION = "t_monitoring_session"
OLD_UQ = "uk_session_epoch_seq"
NEW_UQ = "uk_session_stream_epoch_seq"
STREAM_INDEX = "idx_reading_session_stream_time"
OLD_KEYS = ["session_id", "seq_epoch", "seq_no"]
NEW_KEYS = ["session_id", "source_stream", "seq_epoch", "seq_no"]
LACS_COLUMNS = (
    "lacs_integral_source_mode",
    "lacs_last_assessed_at",
    "lacs_last_assessment_id",
    "lacs_last_release_rate_pct",
)


def _ensure_fk_support_index() -> None:
    """MySQL needs a session_id-leading index before the old unique key is dropped."""
    ctx = op.get_context()
    if ctx.as_sql or ctx.dialect.name == "sqlite":
        return
    insp = sa.inspect(op.get_bind())
    indexes = insp.get_indexes(READING)
    if any(idx["name"] == "idx_reading_session_time" for idx in indexes):
        return
    if any(idx["column_names"] and idx["column_names"][0] == "session_id" for idx in indexes):
        return
    op.create_index("idx_reading_session_time", READING, ["session_id", "recorded_at"])


@contextmanager
def _sqlite_fk_guard() -> Iterator[None]:
    """Disable SQLite FK enforcement while the sensor-reading parent table is rebuilt.

    SQLite refuses to toggle `PRAGMA foreign_keys` inside a transaction and a parent-table
    recreate with enforcement ON cascades-deletes t_kinetics_assessment / nulls t_alert.
    Alembic's autocommit block commits the pending DDL, switches to AUTOCOMMIT just for this
    connection-local PRAGMA + batch rebuild, then restores the transaction for versioning.
    """
    ctx = op.get_context()
    if ctx.as_sql or ctx.dialect.name != "sqlite":
        yield
        return
    with ctx.autocommit_block():
        conn = op.get_bind()
        fk_enabled = bool(conn.exec_driver_sql("PRAGMA foreign_keys").scalar())
        if fk_enabled:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            yield
        finally:
            if fk_enabled:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    op.add_column(
        READING,
        sa.Column("source_stream", sa.String(16), nullable=False, server_default="CLINICAL"),
    )
    op.execute(
        "UPDATE t_sensor_reading SET source_stream = 'SIMULATOR' WHERE data_source = 'SIMULATOR'"
    )
    # The new unique key is a strict superset and also leads with session_id.  Create it
    # first so InnoDB always has a session_id index backing the foreign key while the old
    # unique key is removed (idx_reading_session_time is checked as an extra safety net).
    _ensure_fk_support_index()
    if dialect == "sqlite":
        with _sqlite_fk_guard(), op.batch_alter_table(READING) as batch:
            batch.create_unique_constraint(NEW_UQ, NEW_KEYS)
            batch.drop_constraint(OLD_UQ, type_="unique")
    else:
        op.create_unique_constraint(NEW_UQ, READING, NEW_KEYS)
        op.drop_constraint(OLD_UQ, READING, type_="unique")
    op.create_index(STREAM_INDEX, READING, ["session_id", "source_stream", "recorded_at"])

    op.add_column(
        SESSION,
        sa.Column(
            "lacs_integral_source_mode",
            sa.String(16),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(SESSION, sa.Column("lacs_last_assessed_at", sa.DateTime(), nullable=True))
    op.add_column(SESSION, sa.Column("lacs_last_assessment_id", sa.BigInteger(), nullable=True))
    op.add_column(SESSION, sa.Column("lacs_last_release_rate_pct", sa.Float(), nullable=True))


def downgrade() -> None:
    ctx = op.get_context()
    if not ctx.as_sql:
        duplicate = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT session_id, seq_epoch, seq_no FROM t_sensor_reading "
                    "GROUP BY session_id, seq_epoch, seq_no HAVING COUNT(*) > 1 LIMIT 1"
                )
            )
            .first()
        )
        if duplicate is not None:
            raise RuntimeError(
                "Cannot downgrade 0013: the same (session_id, seq_epoch, seq_no) exists "
                "in both source streams; resolve duplicates before restoring the old unique key"
            )

    op.drop_index(STREAM_INDEX, table_name=READING)
    dialect = ctx.dialect.name
    if dialect == "sqlite":
        with _sqlite_fk_guard(), op.batch_alter_table(READING) as batch:
            batch.create_unique_constraint(OLD_UQ, OLD_KEYS)
            batch.drop_constraint(NEW_UQ, type_="unique")
            batch.drop_column("source_stream")
        with op.batch_alter_table(SESSION) as batch:
            for column in reversed(LACS_COLUMNS):
                batch.drop_column(column)
    else:
        op.create_unique_constraint(OLD_UQ, READING, OLD_KEYS)
        op.drop_constraint(NEW_UQ, READING, type_="unique")
        op.drop_column(READING, "source_stream")
        for column in reversed(LACS_COLUMNS):
            op.drop_column(SESSION, column)
