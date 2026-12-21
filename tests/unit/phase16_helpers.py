"""Shared builder helpers for Phase 16 telemetry/LACS/backend API regression tests."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from httpx import AsyncClient

from app.core.database import DatabaseManager
from app.core.security import TokenPayload, UserRole, hash_password
from app.models import Device, Patch, Patient, User, Wound
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest
from app.schemas.common import DataSource
from app.services.clinical_service import create_monitoring_session
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals
from app.services.telemetry.pipeline import TelemetryPipeline
from app.services.telemetry.schemas import RawTelemetryEnvelope

DOCTOR_PASSWORD = "WeimeiDoctor#2026"
DOCTOR = TokenPayload(
    user_id=1,
    username="dr.lin",
    full_name="林舒言 副主任医师",
    role=UserRole.DOCTOR,
    linked_patient_id=None,
)


@dataclass(slots=True)
class CleanWoundContext:
    """IDs of a freshly-created, fully isolated clinical wound/session triplet."""

    patient_id: int
    wound_id: int
    device_id: int
    device_uid: str
    patch_id: int
    patch_sn: str
    session_id: int
    started_at: datetime


async def create_clean_clinical_wound(
    db_manager: DatabaseManager,
    *,
    suffix: str,
    started_at: datetime | None = None,
) -> CleanWoundContext:
    """Create a real (non-simulated) patient/wound/device/patch/ACTIVE session."""
    started = started_at or (now_mysql_naive().replace(microsecond=0) - timedelta(hours=2))
    async with db_manager.sessionmaker() as session:
        if await session.get(User, DOCTOR.user_id) is None:
            session.add(
                User(
                    id=DOCTOR.user_id,
                    username=DOCTOR.username,
                    full_name=DOCTOR.full_name,
                    role=UserRole.DOCTOR.value,
                    password_hash=hash_password(DOCTOR_PASSWORD),
                    linked_patient_id=None,
                    is_active=True,
                )
            )
            await session.flush()
        patient = Patient(
            patient_code=f"PH16-P-{suffix}",
            name=f"阶段16测试患者-{suffix}",
            age=58,
            gender="男",
            ward="内分泌科",
            baseline_glucose=7.2,
            attending_doctor="林舒言",
            care_mode="CLINICAL",
            status="ACTIVE",
            notes="",
            is_simulated=False,
        )
        session.add(patient)
        await session.flush()
        wound = Wound(
            patient_id=patient.id,
            wound_code=f"PH16-W-{suffix}",
            wound_type="DIABETIC_FOOT",
            wound_site="右足底",
            initial_area_cm2=6.0,
            current_stage="REMODELING",
            status="ACTIVE",
            onset_date=started - timedelta(days=3),
            notes="",
        )
        device = Device(
            device_uid=f"ESP32-PH16-{suffix}",
            firmware_version="v2.4.1-MXene",
            comm_mode="WIFI_MQTT",
            battery_pct=90,
            battery_mv=4060,
            charging_state="DISCHARGING",
            last_seen_at=started,
            is_online=True,
            is_simulated=False,
        )
        patch = Patch(
            patch_sn=f"PATCH-PH16-{suffix}",
            batch_no="B2026-PH16",
            patch_model="CHRONIC",
            status="UNUSED",
            is_simulated=False,
        )
        session.add_all([wound, device, patch])
        await session.flush()
        response = await create_monitoring_session(
            session,
            DOCTOR,
            MonitoringSessionCreateRequest(
                wound_id=wound.id,
                device_id=device.id,
                patch_id=patch.id,
                end_reason="PATCH_CHANGE",
            ),
            now=started,
        )
        return CleanWoundContext(
            patient_id=patient.id,
            wound_id=wound.id,
            device_id=device.id,
            device_uid=device.device_uid,
            patch_id=patch.id,
            patch_sn=patch.patch_sn,
            session_id=response.id,
            started_at=started,
        )


def make_envelope(
    *,
    device_uid: str,
    seq_no: int,
    captured_at: datetime,
    data_source: DataSource = DataSource.HARDWARE_WIFI,
    session_id: int | None = None,
    ph: float = 6.75,
    ros: float = 30.0,
    glucose: float = 5.5,
    temp: float = 36.5,
    conductivity: float = 5.8,
    humidity: float | None = None,
    battery_pct: int = 86,
    battery_mv: int = 4010,
    mux_channel_health: dict[str, str] | None = None,
    raw_ide_impedance_ohm: float | None = None,
    boot_epoch: int | None = None,
    corrupt_crc: bool = False,
) -> RawTelemetryEnvelope:
    """Build a valid 20B Hex CRC-16 envelope from physical values."""
    raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
        ph_value=ph,
        ros_umol=ros,
        glucose_mmol=glucose,
        conductivity_ms=conductivity,
        humidity_pct=humidity,
    )
    if raw_ide_impedance_ohm is not None:
        raw_ide = raw_ide_impedance_ohm
    raw_hex = encode_hex20_frame(
        seq_no=seq_no,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glu,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=temp,
        battery_pct=battery_pct,
        battery_mv=battery_mv,
        charging_state="DISCHARGING",
        mux_channel_health=mux_channel_health,
        corrupt_crc=corrupt_crc,
    )
    return RawTelemetryEnvelope(
        device_uid=device_uid,
        data_source=data_source,
        payload_format="hex20",
        raw_hex=raw_hex,
        boot_epoch=boot_epoch,
        session_id=session_id,
        captured_at=captured_at,
        received_at=captured_at,
    )


async def ingest_once(
    db_manager: DatabaseManager,
    pipeline: TelemetryPipeline,
    envelope: RawTelemetryEnvelope,
) -> Any:
    async with db_manager.sessionmaker() as session:
        return await pipeline.ingest(session, envelope)


async def login_headers(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
