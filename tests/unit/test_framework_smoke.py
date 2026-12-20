"""Framework smoke tests verifying 19-table schema, security, metrics, and FastAPI app."""

from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.metrics import METRIC_REGISTRY
from app.core.security import (
    TokenPayload,
    UserRole,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.main import create_app
from app.schemas import VerificationStatus

EXPECTED_TABLES = {
    "t_user",
    "t_demo_runtime_config",
    "t_demo_patch_policy",
    "t_patient",
    "t_wound",
    "t_wound_measurement",
    "t_care_event",
    "t_device",
    "t_patch",
    "t_monitoring_session",
    "t_sensor_reading",
    "t_kinetics_assessment",
    "t_alert",
    "t_ai_report",
    "t_ai_session",
    "t_ai_message",
    "t_knowledge_audit_log",
    "t_knowledge_doc",
    "t_knowledge_chunk",
}


async def test_all_19_tables_created(sqlite_engine: AsyncEngine) -> None:
    async with sqlite_engine.connect() as conn:
        tables = await conn.run_sync(lambda sync_conn: set(inspect(sync_conn).get_table_names()))
    assert EXPECTED_TABLES.issubset(tables)
    assert len(EXPECTED_TABLES) == 19


def test_argon2_and_jwt_roundtrip(test_settings: Settings) -> None:
    hashed = hash_password("Weimei@2026")
    assert verify_password("Weimei@2026", hashed) is True
    assert verify_password("wrong", hashed) is False

    payload = TokenPayload(
        user_id=7,
        username="dr_li",
        full_name="李医生",
        role=UserRole.DOCTOR,
        linked_patient_id=None,
    )
    token = create_access_token(payload, test_settings)
    decoded = decode_access_token(token, test_settings)
    assert decoded == payload


def test_verification_status_has_all_6_states() -> None:
    assert {s.value for s in VerificationStatus} == {
        "passed",
        "partial",
        "corrected",
        "failed",
        "insufficient_evidence",
        "unverified",
    }


async def test_health_and_metrics_endpoints(
    test_settings: Settings, db_manager: DatabaseManager
) -> None:
    app = create_app(settings=test_settings, db=db_manager)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        body = health_resp.json()
        assert body["status"] == "ok"
        assert body["db_backend"] == "sqlite"

        metrics_resp = await client.get("/api/v1/meta/metrics")
        assert metrics_resp.status_code == 200
        keys = {item["key"] for item in metrics_resp.json()}
        assert keys == set(METRIC_REGISTRY.keys())
