"""Initial weimei_db schema (16 canonical clinical, IoT, AI & RAG tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-18 10:50:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _auto_bigint() -> sa.BigInteger:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "t_patient",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("patient_code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("age", sa.Integer(), nullable=False),
        sa.Column("gender", sa.String(length=16), nullable=False),
        sa.Column("ward", sa.String(length=64), nullable=False),
        sa.Column("baseline_glucose", sa.Float(), nullable=False),
        sa.Column("attending_doctor", sa.String(length=64), nullable=False),
        sa.Column("care_mode", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("patient_code"),
    )
    op.create_index("ix_t_patient_patient_code", "t_patient", ["patient_code"], unique=True)

    op.create_table(
        "t_user",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("linked_patient_id", _auto_bigint(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["linked_patient_id"], ["t_patient.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_index("ix_t_user_username", "t_user", ["username"], unique=True)
    op.create_index("ix_t_user_linked_patient_id", "t_user", ["linked_patient_id"], unique=False)

    op.create_table(
        "t_wound",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("patient_id", _auto_bigint(), nullable=False),
        sa.Column("wound_code", sa.String(length=32), nullable=False),
        sa.Column("wound_type", sa.String(length=32), nullable=False),
        sa.Column("wound_site", sa.String(length=128), nullable=False),
        sa.Column("initial_area_cm2", sa.Float(), nullable=False),
        sa.Column("current_stage", sa.String(length=24), nullable=False),
        sa.Column("next_dressing_due_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("onset_date", sa.DateTime(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["patient_id"], ["t_patient.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("wound_code"),
    )
    op.create_index("ix_t_wound_wound_code", "t_wound", ["wound_code"], unique=True)
    op.create_index("idx_wound_patient_status", "t_wound", ["patient_id", "status"], unique=False)

    op.create_table(
        "t_wound_measurement",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("wound_id", _auto_bigint(), nullable=False),
        sa.Column("measured_at", sa.DateTime(), nullable=False),
        sa.Column("area_cm2", sa.Float(), nullable=False),
        sa.Column("depth_mm", sa.Float(), nullable=False),
        sa.Column("exudate_level", sa.String(length=16), nullable=False),
        sa.Column("granulation_pct", sa.Float(), nullable=False),
        sa.Column("stage_label", sa.String(length=24), nullable=False),
        sa.Column("data_source", sa.String(length=24), nullable=False),
        sa.Column("recorded_by_user_id", _auto_bigint(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["t_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["wound_id"], ["t_wound.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_measurement_wound_time",
        "t_wound_measurement",
        ["wound_id", "measured_at"],
        unique=False,
    )

    op.create_table(
        "t_device",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("device_uid", sa.String(length=64), nullable=False),
        sa.Column("firmware_version", sa.String(length=32), nullable=False),
        sa.Column("comm_mode", sa.String(length=24), nullable=False),
        sa.Column("battery_pct", sa.Integer(), nullable=False),
        sa.Column("battery_mv", sa.Integer(), nullable=False),
        sa.Column("charging_state", sa.String(length=16), nullable=False),
        sa.Column("mux_channel_health_json", sa.Text(), nullable=False),
        sa.Column("sleep_duty_cycle", sa.String(length=32), nullable=False),
        sa.Column("parylene_status", sa.String(length=32), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("is_online", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_uid"),
    )
    op.create_index("ix_t_device_device_uid", "t_device", ["device_uid"], unique=True)

    op.create_table(
        "t_patch",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("patch_sn", sa.String(length=64), nullable=False),
        sa.Column("batch_no", sa.String(length=32), nullable=False),
        sa.Column("patch_model", sa.String(length=32), nullable=False),
        sa.Column("lacs_grafting_pct", sa.Float(), nullable=False),
        sa.Column("zfms_loading_ug_ml", sa.Float(), nullable=False),
        sa.Column("shelf_life_hours", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("manufactured_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("patch_sn"),
    )
    op.create_index("ix_t_patch_patch_sn", "t_patch", ["patch_sn"], unique=True)
    op.create_index("ix_t_patch_batch_no", "t_patch", ["batch_no"], unique=False)

    op.create_table(
        "t_monitoring_session",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("wound_id", _auto_bigint(), nullable=False),
        sa.Column("device_id", _auto_bigint(), nullable=False),
        sa.Column("patch_id", _auto_bigint(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.Column("cumulative_lacs_release_pct", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["t_device.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["patch_id"], ["t_patch.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["wound_id"], ["t_wound.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_session_wound_status", "t_monitoring_session", ["wound_id", "status"], unique=False
    )
    op.create_index(
        "idx_session_device_status", "t_monitoring_session", ["device_id", "status"], unique=False
    )

    op.create_table(
        "t_care_event",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("wound_id", _auto_bigint(), nullable=False),
        sa.Column("session_id", _auto_bigint(), nullable=True),
        sa.Column("operator_user_id", _auto_bigint(), nullable=True),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["operator_user_id"], ["t_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["t_monitoring_session.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["wound_id"], ["t_wound.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_care_event_wound_time", "t_care_event", ["wound_id", "occurred_at"], unique=False
    )

    op.create_table(
        "t_sensor_reading",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("session_id", _auto_bigint(), nullable=False),
        sa.Column("seq_no", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("ph_value", sa.Float(), nullable=False),
        sa.Column("ros_umol", sa.Float(), nullable=False),
        sa.Column("glucose_mmol", sa.Float(), nullable=False),
        sa.Column("temp_c", sa.Float(), nullable=False),
        sa.Column("humidity_pct", sa.Float(), nullable=False),
        sa.Column("conductivity_ms", sa.Float(), nullable=False),
        sa.Column("raw_ph_ocp_mv", sa.Float(), nullable=False),
        sa.Column("raw_glucose_na", sa.Float(), nullable=False),
        sa.Column("raw_ros_dpv_na", sa.Float(), nullable=False),
        sa.Column("raw_ide_impedance_ohm", sa.Float(), nullable=False),
        sa.Column("raw_hex_frame", sa.String(length=128), nullable=False),
        sa.Column("data_source", sa.String(length=24), nullable=False),
        sa.Column("calibration_version", sa.String(length=32), nullable=False),
        sa.Column("quality_status", sa.String(length=16), nullable=False),
        sa.Column("metric_quality_json", sa.Text(), nullable=False),
        sa.Column("quality_flags_json", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["t_monitoring_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "seq_no", name="uk_session_seq"),
    )
    op.create_index(
        "idx_reading_session_time",
        "t_sensor_reading",
        ["session_id", "recorded_at"],
        unique=False,
    )
    op.create_index(
        "idx_reading_quality_source",
        "t_sensor_reading",
        ["quality_status", "data_source"],
        unique=False,
    )

    op.create_table(
        "t_kinetics_assessment",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("reading_id", _auto_bigint(), nullable=False),
        sa.Column("session_id", _auto_bigint(), nullable=False),
        sa.Column("model_version", sa.String(length=32), nullable=False),
        sa.Column("lacs_release_rate_pct", sa.Float(), nullable=False),
        sa.Column("zfms_pod_activity", sa.Float(), nullable=False),
        sa.Column("zfms_sod_activity", sa.Float(), nullable=False),
        sa.Column("wound_stage", sa.String(length=24), nullable=False),
        sa.Column("risk_score", sa.Integer(), nullable=False),
        sa.Column("assessed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["reading_id"], ["t_sensor_reading.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["t_monitoring_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_kinetics_session_time",
        "t_kinetics_assessment",
        ["session_id", "assessed_at"],
        unique=False,
    )
    op.create_index(
        "idx_kinetics_reading_ver",
        "t_kinetics_assessment",
        ["reading_id", "model_version"],
        unique=False,
    )

    op.create_table(
        "t_alert",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("session_id", _auto_bigint(), nullable=False),
        sa.Column("reading_id", _auto_bigint(), nullable=True),
        sa.Column("alert_type", sa.String(length=24), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("metric_name", sa.String(length=32), nullable=False),
        sa.Column("metric_value", sa.String(length=64), nullable=False),
        sa.Column("threshold_desc", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("recommendation", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("acknowledged_by_user_id", _auto_bigint(), nullable=True),
        sa.Column("acknowledged_by_name", sa.String(length=64), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["acknowledged_by_user_id"], ["t_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reading_id"], ["t_sensor_reading.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["t_monitoring_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_alert_session_status", "t_alert", ["session_id", "status"], unique=False)

    op.create_table(
        "t_ai_report",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("wound_id", _auto_bigint(), nullable=False),
        sa.Column("session_id", _auto_bigint(), nullable=True),
        sa.Column("wound_stage", sa.String(length=24), nullable=False),
        sa.Column("infection_risk_score", sa.Integer(), nullable=False),
        sa.Column("predicted_healing_days", sa.Float(), nullable=True),
        sa.Column("lacs_release_advice", sa.String(length=255), nullable=False),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("summary_md", sa.Text(), nullable=False),
        sa.Column("charts_json", sa.Text(), nullable=False),
        sa.Column("verification_json", sa.Text(), nullable=False),
        sa.Column("citations_json", sa.Text(), nullable=False),
        sa.Column("model_used", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["t_monitoring_session.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["wound_id"], ["t_wound.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_report_wound_time", "t_ai_report", ["wound_id", "created_at"], unique=False
    )

    op.create_table(
        "t_ai_session",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("user_id", _auto_bigint(), nullable=False),
        sa.Column("wound_id", _auto_bigint(), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["t_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["wound_id"], ["t_wound.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_ai_session_user_time", "t_ai_session", ["user_id", "updated_at"], unique=False
    )

    op.create_table(
        "t_ai_message",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("ai_session_id", _auto_bigint(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("pipeline_trace_json", sa.Text(), nullable=False),
        sa.Column("charts_json", sa.Text(), nullable=False),
        sa.Column("verification_json", sa.Text(), nullable=False),
        sa.Column("citations_json", sa.Text(), nullable=False),
        sa.Column("model_used", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["ai_session_id"], ["t_ai_session.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_ai_msg_session_time", "t_ai_message", ["ai_session_id", "created_at"], unique=False
    )

    op.create_table(
        "t_knowledge_doc",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("evidence_level", sa.String(length=24), nullable=False),
        sa.Column("wound_tags_json", sa.Text(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("doi_or_ref", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("file_sha256"),
    )
    op.create_index(
        "ix_t_knowledge_doc_file_sha256", "t_knowledge_doc", ["file_sha256"], unique=True
    )

    op.create_table(
        "t_knowledge_chunk",
        sa.Column("id", _auto_bigint(), autoincrement=True, nullable=False),
        sa.Column("doc_id", _auto_bigint(), nullable=False),
        sa.Column("parent_chunk_id", _auto_bigint(), nullable=True),
        sa.Column("chunk_role", sa.String(length=16), nullable=False),
        sa.Column("section_title", sa.String(length=160), nullable=False),
        sa.Column("page_ref", sa.String(length=32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("supported_assertions_json", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["doc_id"], ["t_knowledge_doc.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["parent_chunk_id"], ["t_knowledge_chunk.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_chunk_doc_role", "t_knowledge_chunk", ["doc_id", "chunk_role"], unique=False
    )


def downgrade() -> None:
    op.drop_index("idx_chunk_doc_role", table_name="t_knowledge_chunk")
    op.drop_table("t_knowledge_chunk")
    op.drop_index("ix_t_knowledge_doc_file_sha256", table_name="t_knowledge_doc")
    op.drop_table("t_knowledge_doc")
    op.drop_index("idx_ai_msg_session_time", table_name="t_ai_message")
    op.drop_table("t_ai_message")
    op.drop_index("idx_ai_session_user_time", table_name="t_ai_session")
    op.drop_table("t_ai_session")
    op.drop_index("idx_report_wound_time", table_name="t_ai_report")
    op.drop_table("t_ai_report")
    op.drop_index("idx_alert_session_status", table_name="t_alert")
    op.drop_table("t_alert")
    op.drop_index("idx_kinetics_reading_ver", table_name="t_kinetics_assessment")
    op.drop_index("idx_kinetics_session_time", table_name="t_kinetics_assessment")
    op.drop_table("t_kinetics_assessment")
    op.drop_index("idx_reading_quality_source", table_name="t_sensor_reading")
    op.drop_index("idx_reading_session_time", table_name="t_sensor_reading")
    op.drop_table("t_sensor_reading")
    op.drop_index("idx_care_event_wound_time", table_name="t_care_event")
    op.drop_table("t_care_event")
    op.drop_index("idx_session_device_status", table_name="t_monitoring_session")
    op.drop_index("idx_session_wound_status", table_name="t_monitoring_session")
    op.drop_table("t_monitoring_session")
    op.drop_index("ix_t_patch_batch_no", table_name="t_patch")
    op.drop_index("ix_t_patch_patch_sn", table_name="t_patch")
    op.drop_table("t_patch")
    op.drop_index("ix_t_device_device_uid", table_name="t_device")
    op.drop_table("t_device")
    op.drop_index("idx_measurement_wound_time", table_name="t_wound_measurement")
    op.drop_table("t_wound_measurement")
    op.drop_index("idx_wound_patient_status", table_name="t_wound")
    op.drop_index("ix_t_wound_wound_code", table_name="t_wound")
    op.drop_table("t_wound")
    op.drop_index("ix_t_user_linked_patient_id", table_name="t_user")
    op.drop_index("ix_t_user_username", table_name="t_user")
    op.drop_table("t_user")
    op.drop_index("ix_t_patient_patient_code", table_name="t_patient")
    op.drop_table("t_patient")
