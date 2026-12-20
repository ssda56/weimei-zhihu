"""Isolate the four seeded patch lifecycles from clinical inventory."""

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from alembic import op

revision = "0010_demo_patch_lifecycle"
down_revision = "0009_pubmed_academic_metadata"
branch_labels = None
depends_on = None
ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
TABLES = ("t_patient", "t_device", "t_patch", "t_monitoring_session")
PRESETS = (
    ("101", "DIABETIC_FOOT", 48, "HYPERGLYCEMIA_STRESS"),
    ("102", "POST_OP_SSI", 66, "PATCH_THERAPY_RESPONSE"),
    ("103", "PRESSURE_ULCER", 14, "NORMAL_HEALING"),
    ("104", "DRUG_RESISTANT", 32, "NORMAL_HEALING"),
)


def upgrade() -> None:
    for name in TABLES:
        op.add_column(
            name,
            sa.Column("is_simulated", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        )
    op.create_table(
        "t_demo_runtime_config",
        sa.Column("config_key", sa.String(64), primary_key=True),
        sa.Column("config_value", sa.String(255), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "t_demo_patch_policy",
        sa.Column("id", ID, primary_key=True),
        sa.Column(
            "patient_id", ID, sa.ForeignKey("t_patient.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "wound_id",
            ID,
            sa.ForeignKey("t_wound.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("preset_key", sa.String(32), nullable=False),
        sa.Column("default_used_hours", sa.Float(), nullable=False),
        sa.Column("default_scenario", sa.String(32), nullable=False),
        sa.Column("auto_rotate_enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "demo_time_offset_seconds", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("hold_expired", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("rotation_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_rotated_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    ignore = "INSERT OR IGNORE" if op.get_bind().dialect.name == "sqlite" else "INSERT IGNORE"
    op.execute(
        sa.text(f"""{ignore} INTO t_demo_runtime_config
        (config_key,config_value,updated_at)
        VALUES ('demo_auto_rotate_enabled','true',:now)""").bindparams(now=now)
    )
    for suffix, kind, hours, scenario in PRESETS:
        source = """ FROM t_monitoring_session s
        JOIN t_wound w ON w.id=s.wound_id JOIN t_patient p ON p.id=w.patient_id
        JOIN t_device d ON d.id=s.device_id JOIN t_patch h ON h.id=s.patch_id
        WHERE p.patient_code=:code AND d.device_uid=:uid
        AND h.patch_sn IN (:sn, 'PATCH-WM-201', 'PATCH-WM-202')
        AND w.wound_type=:kind AND s.status='ACTIVE' AND h.status='IN_USE'"""
        args = dict(
            code="PT-2026-" + suffix, uid="ESP32-WM-" + suffix, sn="PATCH-WM-" + suffix, kind=kind
        )
        op.execute(
            sa.text(f"""{ignore} INTO t_demo_patch_policy
            (patient_id,wound_id,preset_key,default_used_hours,default_scenario,
            demo_time_offset_seconds,updated_at)
            SELECT p.id,w.id,:code,:hours,:scenario,
            CASE WHEN h.patch_sn=:sn THEN :offset ELSE 0 END,:now {source}""").bindparams(
                **args, hours=hours, scenario=scenario, offset=(hours - 48) * 3600, now=now
            )
        )
        for name, col in zip(TABLES, ("p", "d", "h", "s"), strict=True):
            # Derived table keeps the update legal on MySQL.
            op.execute(
                sa.text(f"""UPDATE {name} SET is_simulated=1 WHERE id IN
            (SELECT target_id FROM (SELECT DISTINCT {col}.id AS target_id
            {source}) targets)""").bindparams(**args)
            )


def downgrade() -> None:
    op.drop_table("t_demo_patch_policy")
    op.drop_table("t_demo_runtime_config")
    for name in reversed(TABLES):
        op.execute(f"ALTER TABLE {name} DROP COLUMN is_simulated")
