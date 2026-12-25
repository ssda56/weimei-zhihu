"""Simulated-only patch clock and recovery. Clinical observation times never move."""

import asyncio
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import HTTPException
from sqlalchemy import delete, false, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.logging import get_logger
from app.core.security import TokenPayload
from app.models import (
    CareEvent,
    Device,
    Patch,
    Patient,
    SensorReading,
    Wound,
    WoundMeasurement,
)
from app.models import DemoPatchPolicy as Policy
from app.models import DemoRuntimeConfig as Config
from app.models import MonitoringSession as MS
from app.models.base import now_mysql_naive
from app.schemas.clinical import MonitoringSessionCreateRequest, MonitoringSessionResponse
from app.schemas.demo import DemoAIReadiness, DemoItem, DemoLifecycleOverviewResponse
from app.schemas.telemetry import SimulatorInjectRequest
from app.services.ai.healing_service import analyze_wound_healing
from app.services.ai.sufficiency import (
    DEMO_INIT_NOTES_PREFIX,
    evaluate_wound_readiness,
    reconcile_forecast_eligibility,
)
from app.services.ai.trend_service import analyze_wound_trends
from app.services.clinical_service import (
    DEMO_SWITCH,
    RotationSkipped,
    compute_patch_lifecycle,
    create_monitoring_session,
)
from app.services.data_provenance import REAL_TELEMETRY_SOURCES, SourcePolicy
from app.services.demo_readiness import readiness_for_wound_fast
from app.services.rag import retrieve_evidence
from app.services.rag.schemas import LiteratureEvidence
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
from app.services.telemetry.pipeline import TelemetryPipeline

logger = get_logger(__name__)
AUTO_TELEMETRY_SWITCH = "demo_auto_telemetry_enabled"
TELEMETRY_INTERVAL_KEY = "demo_telemetry_interval_minutes"
INIT_NOTES_PREFIX = DEMO_INIT_NOTES_PREFIX
_monitors: WeakValueDictionary[int, "DemoLifecycleMonitor"] = WeakValueDictionary()

PRESETS = {
    "PT-2026-101": ("DIABETIC_FOOT", 48, "HYPERGLYCEMIA_STRESS"),
    "PT-2026-102": ("POST_OP_SSI", 66, "PATCH_THERAPY_RESPONSE"),
    "PT-2026-103": ("PRESSURE_ULCER", 14, "NORMAL_HEALING"),
    "PT-2026-104": ("DRUG_RESISTANT", 32, "NORMAL_HEALING"),
}
# SQLite in-memory sessions share a connection. SQL locks and expected ids
# remain authoritative across workers.
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def _lock(key: int) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


_context = (
    select(Wound, Device, MS, Patch, Patient)
    .select_from(Wound)
    .join(MS, MS.wound_id == Wound.id)
    .join(Device, Device.id == MS.device_id)
    .join(Patch, Patch.id == MS.patch_id)
    .join(Patient, Patient.id == Wound.patient_id)
    .where(
        MS.status == "ACTIVE",
        MS.is_simulated.is_(True),
        Patient.is_simulated.is_(True),
        Device.is_simulated.is_(True),
        Patch.is_simulated.is_(True),
        Patch.status == "IN_USE",
    )
)
_managed = (
    _context.add_columns(Policy)
    .join(Policy, Policy.wound_id == Wound.id)
    .where(Policy.patient_id == Patient.id)
)


async def ensure_demo_policies_initialized(
    session: AsyncSession, settings: Settings | None = None
) -> None:
    pending: list[Config | Policy] = []
    if not await session.get(Config, DEMO_SWITCH):
        pending.append(Config(config_key=DEMO_SWITCH, config_value="true"))
    if not await session.get(Config, AUTO_TELEMETRY_SWITCH):
        pending.append(Config(config_key=AUTO_TELEMETRY_SWITCH, config_value="true"))
    if not await session.get(Config, TELEMETRY_INTERVAL_KEY):
        interval = (settings or get_settings()).demo_telemetry_interval_minutes
        pending.append(Config(config_key=TELEMETRY_INTERVAL_KEY, config_value=str(interval)))
    rows = await session.execute(
        _context.where(
            Patient.patient_code.in_(PRESETS),
            ~select(Policy.id).where(Policy.wound_id == Wound.id).exists(),
        )
    )
    for wound, device, _ms, _patch, patient in rows:
        kind, hours, scenario = PRESETS[patient.patient_code]
        if (
            wound.wound_type == kind
            and device.device_uid == "ESP32-WM-" + patient.patient_code[-3:]
        ):
            pending.append(
                Policy(
                    patient_id=patient.id,
                    wound_id=wound.id,
                    preset_key=patient.patient_code,
                    default_used_hours=hours,
                    default_scenario=scenario,
                    demo_time_offset_seconds=(hours - 48) * 3600,
                )
            )
    for row in pending:
        try:
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError:
            # Only a concurrent insert of this key is benign.
            key = (
                select(Policy.id).where(Policy.wound_id == row.wound_id)
                if isinstance(row, Policy)
                else select(Config.config_key).where(Config.config_key == row.config_key)
            )
            if await session.scalar(key.with_for_update()) is None:
                raise


_READINESS_QUERY = {
    "DIABETIC_FOOT": "糖尿病足 创面 pH ROS 感染 愈合 ZFMs LACS 面积",
    "POST_OP_SSI": "术后切口 感染 微环境 愈合 面积 ZFMs LACS",
    "PRESSURE_ULCER": "压疮 压力性损伤 创面 微环境 愈合 ZFMs LACS",
    "DRUG_RESISTANT": "耐药菌 MRSA 创面 ZFMs LACS 纳米酶 愈合",
}


async def _global_telemetry_settings(session: AsyncSession, settings: Settings) -> tuple[bool, int]:
    switch = await session.get(Config, AUTO_TELEMETRY_SWITCH)
    enabled = switch is None or switch.config_value.lower() == "true"
    interval_row = await session.get(Config, TELEMETRY_INTERVAL_KEY)
    interval = settings.demo_telemetry_interval_minutes
    if interval_row is not None:
        try:
            interval = int(interval_row.config_value)
        except (TypeError, ValueError):
            interval = settings.demo_telemetry_interval_minutes
    return enabled, max(5, min(180, interval))


async def _readiness_for_wound(
    db: DatabaseManager, wound_id: int, wound_type: str, settings: Settings
) -> DemoAIReadiness:
    """Full-reference analyzer retained for parity checks.

    The public overview uses `readiness_for_wound_fast`; this version remains the
    oracle in differential tests so lightweight SQL projections cannot drift.
    """
    policy: SourcePolicy = "auto"
    async with db.sessionmaker() as session:
        patient_is_simulated = await session.scalar(
            select(Patient.is_simulated)
            .join(Wound, Wound.patient_id == Patient.id)
            .where(Wound.id == wound_id)
        )
        if patient_is_simulated:
            has_real_telemetry = await session.scalar(
                select(SensorReading.id)
                .join(MS, MS.id == SensorReading.session_id)
                .where(
                    MS.wound_id == wound_id,
                    SensorReading.data_source.in_(REAL_TELEMETRY_SOURCES),
                )
                .limit(1)
            )
            has_initialized_followup = await session.scalar(
                select(WoundMeasurement.id)
                .where(
                    WoundMeasurement.wound_id == wound_id,
                    WoundMeasurement.data_source == "SIMULATOR",
                    WoundMeasurement.notes.like(f"{DEMO_INIT_NOTES_PREFIX}%"),
                )
                .limit(1)
            )
            # Only the full three-condition demo provenance conjunction may switch
            # the default policy. Real patients and real hardware telemetry always
            # stay on data_provenance.py's CLINICAL auto-isolation path.
            if has_real_telemetry is None and has_initialized_followup is not None:
                policy = "demo_sim_only"
    async with db.sessionmaker() as session:
        trend = await analyze_wound_trends(
            session,
            wound_id=wound_id,
            time_window_hours=48,
            source_policy=policy,
        )
        healing = await analyze_wound_healing(
            session,
            wound_id=wound_id,
            recent_24h_valid_readings=trend.recent_24h_valid_count,
            source_policy=policy,
        )
        reconcile_forecast_eligibility(trend, healing)
        local_settings = settings.model_copy(
            update={"ai_api_key": None, "embedding_api_key": None, "rerank_api_key": None}
        )
        evidences: list[LiteratureEvidence] = await retrieve_evidence(
            session,
            query=_READINESS_QUERY.get(wound_type, "创面 微环境 ZFMs LACS 愈合"),
            wound_type=wound_type,
            top_k=4,
            settings=local_settings,
            mode_override="BM25_ONLY",
        )
        if not evidences:
            evidences = await retrieve_evidence(
                session,
                query="创面 微环境 愈合 ZFMs LACS",
                wound_type=None,
                top_k=4,
                settings=local_settings,
                mode_override="BM25_ONLY",
            )
        readiness = evaluate_wound_readiness(trend, healing, evidences)
    return DemoAIReadiness.model_validate(readiness.as_ai_readiness())


async def overview(
    db: DatabaseManager,
    now: datetime | None = None,
    *,
    settings: Settings | None = None,
    simulator: SimulatorAdapter | None = None,
    include_readiness: bool = True,
) -> DemoLifecycleOverviewResponse:
    now = now or now_mysql_naive()
    monitor = _monitors.get(id(db))
    active_settings = settings or (monitor.settings if monitor else None) or get_settings()
    active_simulator = simulator or (monitor.simulator if monitor else None)
    async with db.sessionmaker() as session:
        config = await session.get(Config, DEMO_SWITCH)
        enabled = bool(config and config.config_value == "true")
        telemetry_enabled, interval = await _global_telemetry_settings(session, active_settings)
        rows = list(await session.execute(_managed.order_by(Patient.patient_code)))
    items = []
    for w, d, m, h, p, policy in rows:
        life = compute_patch_lifecycle(
            m.started_at,
            h.shelf_life_hours,
            now,
            is_simulated=True,
            demo_time_offset_seconds=policy.demo_time_offset_seconds,
        )
        running = enabled and policy.auto_rotate_enabled and not policy.hold_expired
        high_freq = bool(active_simulator and active_simulator.is_streaming(d.device_uid))
        next_sample: datetime | None = None
        if telemetry_enabled and policy.auto_telemetry_enabled and not high_freq:
            next_sample = now
            if policy.last_sampled_at is not None:
                next_sample = max(now, policy.last_sampled_at + timedelta(minutes=interval))
        readiness = (
            await readiness_for_wound_fast(db, w.id, w.wound_type, active_settings)
            if include_readiness
            else None
        )
        items.append(
            DemoItem(
                patient_id=p.id,
                patient_code=p.patient_code,
                patient_name=p.name,
                wound_id=w.id,
                wound_code=w.wound_code,
                wound_type=w.wound_type,
                device_id=d.id,
                device_uid=d.device_uid,
                session_id=m.id,
                started_at=m.started_at,
                patch_id=h.id,
                patch_sn=h.patch_sn,
                shelf_life_hours=h.shelf_life_hours,
                effective_used_seconds=life.effective_used_seconds,
                remaining_seconds=life.remaining_seconds,
                lifecycle_status=life.patch_lifecycle_status,
                auto_rotate_enabled=policy.auto_rotate_enabled,
                hold_expired=policy.hold_expired,
                next_auto_rotate_at=now + timedelta(seconds=life.remaining_seconds)
                if running
                else None,
                rotation_count=policy.rotation_count,
                last_rotated_at=policy.last_rotated_at,
                default_used_hours=policy.default_used_hours,
                default_scenario=policy.default_scenario,
                auto_telemetry_enabled=policy.auto_telemetry_enabled,
                high_freq_streaming=high_freq,
                last_sampled_at=policy.last_sampled_at,
                next_sample_at=next_sample,
                last_sample_error=policy.last_sample_error,
                demo_scenario_mode=policy.demo_scenario_mode
                if policy.demo_scenario_mode in {"STANDARD", "INSUFFICIENT_DEMO"}
                else "STANDARD",
                ai_readiness=readiness,
            )
        )
    monitor_running = bool(monitor and monitor.task and not monitor.task.done())
    return DemoLifecycleOverviewResponse(
        global_auto_rotate_enabled=enabled,
        global_auto_telemetry_enabled=telemetry_enabled,
        telemetry_interval_minutes=interval,
        monitor_running=monitor_running,
        monitor_last_error=monitor.monitor_last_error if monitor else None,
        server_time=now,
        items=items,
    )


async def notify_session(
    session: AsyncSession, pipeline: TelemetryPipeline, resp: MonitoringSessionResponse
) -> None:
    if resp.closed_session_ids:
        pipeline.reset_closed_sessions(resp.closed_session_ids)
    try:
        patient_id = await session.scalar(select(Wound.patient_id).where(Wound.id == resp.wound_id))
        event = (
            await session.get(CareEvent, resp.patch_change_event_id)
            if resp.patch_change_event_id
            else None
        )
        payload = {
            "session": resp.model_dump(mode="json"),
            "patch": {"id": resp.patch_id, "patch_sn": resp.patch_sn, "status": "IN_USE"},
            "care_event": {
                "id": event.id,
                "title": event.title,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at.isoformat(),
                "detail": event.detail,
            }
            if event
            else None,
        }
        await session.commit()
        if patient_id:
            await pipeline.broker.broadcast_event(
                event_type="session_updated",
                patient_id=patient_id,
                wound_id=resp.wound_id,
                payload=payload,
            )
    except Exception as exc:
        logger.warning("session_notification_failed", exc_type=type(exc).__name__)


async def _rotate(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    item: DemoItem,
    *,
    doctor: TokenPayload | None = None,
    now: datetime | None = None,
    simulator: SimulatorAdapter | None = None,
) -> bool:
    title = "演示重置换片" if simulator else "演示手动模拟换片" if doctor else "模拟自动换片"
    async with _lock(item.wound_id), db.sessionmaker() as session:
        try:
            response = await create_monitoring_session(
                session,
                doctor,
                MonitoringSessionCreateRequest(
                    wound_id=item.wound_id, device_id=item.device_id, patch_id=item.patch_id
                ),
                expected_active_session_id=item.session_id,
                auto_create_sim_patch=True,
                event_title=title,
                check_expiry=doctor is None,
                reset_preset=simulator is not None,
                now=now,
            )
        except RotationSkipped:
            return False
        await notify_session(session, pipeline, response)
        if simulator:
            request = SimulatorInjectRequest.model_validate(
                {"wound_id": item.wound_id, "scenario": item.default_scenario}
            )
            await simulator.inject_once(
                session, request, add_jitter=False, expected_session_id=response.id
            )
        return True


async def check_and_rotate_expired_demo_sessions(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    *,
    now: datetime | None = None,
    wound_id: int | None = None,
) -> list[int]:
    rotated: list[int] = []
    async with db.sessionmaker() as session:
        switch = await session.get(Config, DEMO_SWITCH)
        if not switch or switch.config_value != "true":
            return rotated
    # Rotation only needs lifecycle fields. Never recompute AI readiness on this
    # background path, which runs every 30 seconds and would compete with the UI.
    for item in (await overview(db, now, include_readiness=False)).items:
        if wound_id is not None and item.wound_id != wound_id:
            continue
        if item.auto_rotate_enabled and not item.hold_expired and item.remaining_seconds == 0:
            try:
                changed = await _rotate(db, pipeline, item, now=now)
                if changed:
                    rotated.append(item.wound_id)
            except Exception as exc:
                logger.warning(
                    "demo_rotation_failed", wound_id=item.wound_id, exc_type=type(exc).__name__
                )
    return rotated


async def _targets(db: DatabaseManager, wound_id: int | None) -> list[DemoItem]:
    items = (await overview(db, include_readiness=False)).items
    if wound_id is None:
        return [i for i in items if i.patient_code in PRESETS]
    for item in items:
        if item.wound_id == wound_id:
            return [item]
    raise HTTPException(404, "未找到模拟监测会话")


async def rotate_demo_patch_now(
    db: DatabaseManager, pipeline: TelemetryPipeline, wound_id: int, doctor: TokenPayload
) -> None:
    await _rotate(db, pipeline, (await _targets(db, wound_id))[0], doctor=doctor)


async def reset_demo_scenario(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    doctor: TokenPayload,
    *,
    wound_id: int | None = None,
) -> None:
    for item in await _targets(db, wound_id):
        await _rotate(db, pipeline, item, doctor=doctor, simulator=simulator)


async def _set_policy(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    wound_id: int,
    *,
    used_hours: float | None = None,
    hold_expired: bool | None = None,
    enabled: bool | None = None,
    telemetry_enabled: bool | None = None,
) -> None:
    async with _lock(wound_id), db.sessionmaker() as session:
        if session.get_bind().dialect.name == "sqlite":
            await session.execute(update(Wound).where(false()).values(id=Wound.id))
        else:
            await session.scalar(select(Wound.id).where(Wound.id == wound_id).with_for_update())
        row = (
            await session.execute(_managed.where(Wound.id == wound_id).with_for_update())
        ).one_or_none()
        if not row:
            raise HTTPException(404, "未找到模拟监测会话")
        w, d, m, h, p, policy = row
        now = now_mysql_naive()
        if enabled is not None:
            policy.auto_rotate_enabled = enabled
        if telemetry_enabled is not None:
            policy.auto_telemetry_enabled = telemetry_enabled
        if used_hours is not None:
            elapsed = max(0, (now - m.started_at).total_seconds())
            policy.demo_time_offset_seconds = round(used_hours * 3600 - elapsed)
            policy.hold_expired = used_hours >= 72 if hold_expired is None else hold_expired
        life = compute_patch_lifecycle(
            m.started_at,
            h.shelf_life_hours,
            now,
            is_simulated=True,
            demo_time_offset_seconds=policy.demo_time_offset_seconds,
        )
        resp = MonitoringSessionResponse(
            id=m.id,
            wound_id=w.id,
            device_id=d.id,
            device_uid=d.device_uid,
            patch_id=h.id,
            patch_sn=h.patch_sn,
            status=m.status,
            started_at=m.started_at,
            cumulative_lacs_release_pct=m.cumulative_lacs_release_pct,
            is_simulated=True,
            shelf_life_hours=h.shelf_life_hours,
            server_time=now,
            **life.model_dump(),
        )
        await session.commit()
        await notify_session(session, pipeline, resp)


async def set_demo_patch_progress(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    wound_id: int,
    used_hours: float,
    *,
    hold_expired: bool | None = None,
) -> None:
    if not 0 <= used_hours <= 72:
        raise HTTPException(422, "使用时间应在 0 至 72 小时之间")
    await _set_policy(db, pipeline, wound_id, used_hours=used_hours, hold_expired=hold_expired)


async def set_rotation(
    db: DatabaseManager, pipeline: TelemetryPipeline, enabled: bool, wound_id: int | None = None
) -> None:
    if wound_id is None:
        async with db.sessionmaker() as session:
            await session.execute(
                update(Config)
                .where(Config.config_key == DEMO_SWITCH)
                .values(config_value=str(enabled).lower())
            )
            await session.commit()
    else:
        await _set_policy(db, pipeline, wound_id, enabled=enabled)
    if enabled:
        await check_and_rotate_expired_demo_sessions(db, pipeline, wound_id=wound_id)


async def _write_config(session: AsyncSession, key: str, value: str) -> None:
    row = await session.get(Config, key)
    if row is None:
        session.add(Config(config_key=key, config_value=value))
    else:
        row.config_value = value


async def update_demo_settings(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    *,
    global_auto_rotate_enabled: bool | None = None,
    global_auto_telemetry_enabled: bool | None = None,
    telemetry_interval_minutes: int | None = None,
) -> None:
    if telemetry_interval_minutes is not None and not 5 <= telemetry_interval_minutes <= 180:
        raise HTTPException(422, "遥测采样间隔应在 5 至 180 分钟之间")
    if global_auto_rotate_enabled is not None:
        await set_rotation(db, pipeline, global_auto_rotate_enabled)
    if global_auto_telemetry_enabled is not None or telemetry_interval_minutes is not None:
        async with db.sessionmaker() as session:
            if global_auto_telemetry_enabled is not None:
                await _write_config(
                    session,
                    AUTO_TELEMETRY_SWITCH,
                    str(global_auto_telemetry_enabled).lower(),
                )
            if telemetry_interval_minutes is not None:
                await _write_config(
                    session, TELEMETRY_INTERVAL_KEY, str(telemetry_interval_minutes)
                )
            await session.commit()


async def update_patient_demo_settings(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    wound_id: int,
    *,
    auto_rotate_enabled: bool | None = None,
    auto_telemetry_enabled: bool | None = None,
) -> None:
    if auto_rotate_enabled is not None:
        await set_rotation(db, pipeline, auto_rotate_enabled, wound_id)
    if auto_telemetry_enabled is not None:
        await _set_policy(db, pipeline, wound_id, telemetry_enabled=auto_telemetry_enabled)


def _reading_metrics(row: SensorReading | None) -> dict[str, float] | None:
    if row is None:
        return None
    return {
        "ph": float(row.ph_value),
        "ros": float(row.ros_umol),
        "glucose": float(row.glucose_mmol),
        "temp": float(row.temp_c),
        "humidity": float(row.humidity_pct),
        "conductivity": float(row.conductivity_ms),
    }


async def _latest_valid_simulator_reading(
    session: AsyncSession, wound_id: int, now: datetime
) -> SensorReading | None:
    return await session.scalar(
        select(SensorReading)
        .join(MS, MS.id == SensorReading.session_id)
        .where(
            MS.wound_id == wound_id,
            SensorReading.data_source == "SIMULATOR",
            SensorReading.source_stream == "SIMULATOR",
            SensorReading.quality_status == "VALID",
            SensorReading.recorded_at <= now,
        )
        .order_by(SensorReading.recorded_at.desc(), SensorReading.id.desc())
        .limit(1)
    )


_sampling_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


async def sample_due_demo_telemetry(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    settings: Settings,
    *,
    worker_id: str,
    now: datetime | None = None,
    force_wound_ids: set[int] | None = None,
) -> list[int]:
    """Lease-protected demo sampler (SQLite's shared connection is serialized in-process)."""
    if settings.db_backend == "sqlite":
        hold = _sampling_locks.setdefault(id(db), asyncio.Lock())
        async with hold:
            return await _sample_due_demo_telemetry_impl(
                db,
                pipeline,
                simulator,
                settings,
                worker_id=worker_id,
                now=now,
                force_wound_ids=force_wound_ids,
            )
    return await _sample_due_demo_telemetry_impl(
        db,
        pipeline,
        simulator,
        settings,
        worker_id=worker_id,
        now=now,
        force_wound_ids=force_wound_ids,
    )


async def _sample_due_demo_telemetry_impl(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    settings: Settings,
    *,
    worker_id: str,
    now: datetime | None = None,
    force_wound_ids: set[int] | None = None,
) -> list[int]:
    """Sample one smooth SIMULATOR point for each due, leased simulated demo wound."""
    now = now or now_mysql_naive()
    async with db.sessionmaker() as session:
        global_enabled, interval = await _global_telemetry_settings(session, settings)
    if not global_enabled:
        return []
    cutoff = now - timedelta(minutes=interval)
    async with db.sessionmaker() as session:
        rows = list(await session.execute(_managed.order_by(Patient.patient_code)))
    claimed_ids = list(force_wound_ids or ())
    sampled: list[int] = []
    for w, d, _m, _h, _p, policy in rows:
        if not policy.auto_telemetry_enabled or simulator.is_streaming(d.device_uid):
            continue
        forced = w.id in claimed_ids
        if not forced and policy.last_sampled_at is not None and policy.last_sampled_at > cutoff:
            continue
        lease_until = now + timedelta(seconds=settings.demo_telemetry_lease_seconds)
        async with db.sessionmaker() as session:
            conditions = [
                Policy.id == policy.id,
                Policy.auto_telemetry_enabled.is_(True),
                or_(
                    Policy.sample_lease_owner.is_(None),
                    Policy.sample_lease_owner == worker_id,
                    Policy.sample_lease_expires_at <= now,
                ),
            ]
            if not forced:
                conditions.append(
                    or_(
                        Policy.last_sampled_at.is_(None),
                        Policy.last_sampled_at <= cutoff,
                    )
                )
            claimed = await session.execute(
                update(Policy)
                .where(*conditions)
                .values(sample_lease_owner=worker_id, sample_lease_expires_at=lease_until)
            )
            await session.commit()
            got_claim = bool(getattr(claimed, "rowcount", 0))
        if not got_claim:
            continue
        try:
            async with db.sessionmaker() as session:
                context = (
                    await session.execute(_managed.where(Wound.id == w.id).with_for_update())
                ).one_or_none()
                if context is None:
                    continue
                ww, dd, mm, _hh, _pp, pol = context
                previous = await _latest_valid_simulator_reading(session, ww.id, now)
                metrics = simulator.evolved_metrics(
                    _reading_metrics(previous),
                    scenario=pol.default_scenario,
                    stage=ww.current_stage,
                    now=now,
                    wound_id=ww.id,
                )
                request = SimulatorInjectRequest.model_validate(
                    {
                        "wound_id": ww.id,
                        "scenario": pol.default_scenario,
                        "custom_metrics": metrics,
                    }
                )
                await simulator.inject_once(
                    session,
                    request,
                    add_jitter=False,
                    expected_session_id=mm.id,
                    captured_at=now,
                )
            async with db.sessionmaker() as session:
                refreshed = await session.get(Policy, policy.id)
                if refreshed is not None:
                    refreshed.last_sampled_at = now
                    refreshed.last_sample_error = None
                    await session.commit()
            sampled.append(w.id)
        except Exception as exc:
            logger.warning(
                "demo_telemetry_sample_failed", wound_id=w.id, exc_type=type(exc).__name__
            )
            async with db.sessionmaker() as session:
                refreshed = await session.get(Policy, policy.id)
                if refreshed is not None:
                    refreshed.last_sample_error = (f"{type(exc).__name__}: {exc}")[:255]
                    await session.commit()
        finally:
            async with db.sessionmaker() as session:
                await session.execute(
                    update(Policy)
                    .where(
                        Policy.id == policy.id,
                        Policy.sample_lease_owner == worker_id,
                    )
                    .values(sample_lease_owner=None, sample_lease_expires_at=None)
                )
                await session.commit()
    return sampled


async def _initialization_targets(db: DatabaseManager, wound_id: int | None) -> list[Any]:
    async with db.sessionmaker() as session:
        rows = list(
            await session.execute(
                _managed.where(Patient.patient_code.in_(PRESETS)).order_by(Patient.patient_code)
            )
        )
    if wound_id is not None:
        rows = [row for row in rows if row[0].id == wound_id]
        if not rows:
            raise HTTPException(404, "未找到可初始化的预置模拟创面")
    if not rows:
        raise HTTPException(404, "未找到可初始化的预置模拟创面")
    ids = [row[0].id for row in rows]
    async with db.sessionmaker() as session:
        real = await session.scalar(
            select(SensorReading.id)
            .join(MS, MS.id == SensorReading.session_id)
            .where(
                MS.wound_id.in_(ids),
                or_(
                    SensorReading.data_source != "SIMULATOR",
                    SensorReading.source_stream != "SIMULATOR",
                ),
            )
            .limit(1)
        )
    if real is not None:
        raise HTTPException(409, "仅允许无真实硬件遥测的预置模拟创面初始化演示场景")
    return rows


async def _initialize_one(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    doctor: TokenPayload | None,
    wound_id: int,
    mode: str,
    now: datetime,
) -> None:
    async with _lock(wound_id), db.sessionmaker() as session:
        context = (await session.execute(_managed.where(Wound.id == wound_id))).one_or_none()
        if context is None:
            raise HTTPException(404, "未找到可初始化的预置模拟创面")
        w, _d, m, _h, _p, policy = context
        policy_id = policy.id
        m_id = m.id
        base_area = float(w.initial_area_cm2)
        stage = w.current_stage
        scenario = policy.default_scenario
        notes_prefix = INIT_NOTES_PREFIX
        initialized_measurements = list(
            await session.scalars(
                select(WoundMeasurement).where(
                    WoundMeasurement.wound_id == wound_id,
                    WoundMeasurement.data_source == "SIMULATOR",
                    WoundMeasurement.notes.like(notes_prefix + "%"),
                )
            )
        )
        initialized_events = await session.scalar(
            select(func.count(CareEvent.id)).where(
                CareEvent.wound_id == wound_id,
                CareEvent.detail.like(notes_prefix + "%"),
            )
        )
        recent_valid = await session.scalar(
            select(func.count(SensorReading.id))
            .join(MS, MS.id == SensorReading.session_id)
            .where(
                MS.wound_id == wound_id,
                SensorReading.data_source == "SIMULATOR",
                SensorReading.source_stream == "SIMULATOR",
                SensorReading.quality_status == "VALID",
                SensorReading.recorded_at >= now - timedelta(hours=24),
                SensorReading.recorded_at <= now,
            )
        )
        recent_valid = int(recent_valid or 0)
        if mode == "STANDARD":
            already = (
                policy.demo_scenario_mode == "STANDARD"
                and policy.auto_telemetry_enabled
                and len(initialized_measurements) >= 4
                and recent_valid >= 6
                and int(initialized_events or 0) >= 1
            )
        else:
            already = (
                policy.demo_scenario_mode == "INSUFFICIENT_DEMO"
                and not policy.auto_telemetry_enabled
                and len(initialized_measurements) == 1
                and recent_valid == 0
            )
        if already:
            return

        await session.execute(
            delete(WoundMeasurement).where(
                WoundMeasurement.wound_id == wound_id,
                WoundMeasurement.data_source == "SIMULATOR",
                WoundMeasurement.notes.like(notes_prefix + "%"),
            )
        )
        await session.execute(
            delete(CareEvent).where(
                CareEvent.wound_id == wound_id,
                CareEvent.detail.like(notes_prefix + "%"),
            )
        )
        # Both demo scenarios rebuild the isolated SIMULATOR telemetry for this wound.
        # This removes mixed legacy SUSPECT/INVALID seed samples and stale LACS cursors,
        # never touching real sources (validated above) or CLINICIAN_ENTRY follow-ups.
        session_ids = select(MS.id).where(MS.wound_id == wound_id)
        await session.execute(
            delete(SensorReading).where(SensorReading.session_id.in_(session_ids))
        )
        await session.execute(
            update(MS)
            .where(MS.wound_id == wound_id)
            .values(
                cumulative_lacs_release_pct=0.0,
                lacs_integral_source_mode="",
                lacs_last_assessed_at=None,
                lacs_last_assessment_id=None,
                lacs_last_release_rate_pct=None,
            )
        )
        if mode == "INSUFFICIENT_DEMO":
            # Also remove legacy seeded SIMULATOR follow-ups for this demo wound so the
            # insufficiency scenario truly leaves only one follow-up (CLINICIAN_ENTRY
            # manual records remain untouched by this source-filtered delete).
            await session.execute(
                delete(WoundMeasurement).where(
                    WoundMeasurement.wound_id == wound_id,
                    WoundMeasurement.data_source == "SIMULATOR",
                )
            )
            session.add(
                WoundMeasurement(
                    wound_id=wound_id,
                    measured_at=now - timedelta(hours=1),
                    area_cm2=round(base_area * 0.9, 2),
                    depth_mm=2.0,
                    exudate_level="MODERATE",
                    granulation_pct=40.0,
                    stage_label=stage,
                    data_source="SIMULATOR",
                    recorded_by_user_id=doctor.user_id if doctor else None,
                    notes=f"{notes_prefix} 数据不足演示随访（唯一一条）",
                )
            )
            policy.demo_scenario_mode = "INSUFFICIENT_DEMO"
            policy.auto_telemetry_enabled = False
            policy.last_sampled_at = None
            policy.last_sample_error = None
            policy.sample_lease_owner = None
            policy.sample_lease_expires_at = None
            await session.commit()
            return

        # STANDARD: rebuild deterministic, fully marked simulated follow-up series.
        components = (1.0, 0.91, 0.83, 0.76)
        for index, (offset_hours, ratio) in enumerate(
            zip((74, 48, 24, 1), components, strict=True), 1
        ):
            session.add(
                WoundMeasurement(
                    wound_id=wound_id,
                    measured_at=now - timedelta(hours=offset_hours),
                    area_cm2=round(base_area * ratio, 2),
                    depth_mm=round(3.2 - index * 0.45, 1),
                    exudate_level="MODERATE" if index < 3 else "LOW",
                    granulation_pct=min(88.0, 24.0 + index * 16.0),
                    stage_label=stage,
                    data_source="SIMULATOR",
                    recorded_by_user_id=doctor.user_id if doctor else None,
                    notes=f"{notes_prefix} 标准演示场景随访 {index}/4",
                )
            )
        session.add(
            CareEvent(
                wound_id=wound_id,
                session_id=m_id,
                operator_user_id=doctor.user_id if doctor else None,
                event_type="DOCTOR_ORDER",
                title=f"{notes_prefix} 模拟标准护理干预节点",
                detail=f"{notes_prefix} 用于演示护理事件与微环境的时间关联（非因果）。",
                occurred_at=now - timedelta(hours=12),
            )
        )
        await session.commit()

        previous = await _latest_valid_simulator_reading(session, wound_id, now)
        previous_metrics = _reading_metrics(previous)
        for offset_hours in (23, 19, 15, 11, 7, 3):
            ts = now - timedelta(hours=offset_hours)
            metrics = simulator.evolved_metrics(
                previous_metrics,
                scenario=scenario,
                stage=stage,
                now=ts,
                wound_id=wound_id,
            )
            request = SimulatorInjectRequest.model_validate(
                {
                    "wound_id": wound_id,
                    "scenario": scenario,
                    "custom_metrics": metrics,
                }
            )
            await simulator.inject_once(
                session,
                request,
                add_jitter=False,
                expected_session_id=m_id,
                captured_at=ts,
            )
            previous_metrics = metrics

        refreshed = await session.get(Policy, policy_id)
        if refreshed is not None:
            refreshed.demo_scenario_mode = "STANDARD"
            refreshed.auto_telemetry_enabled = True
            refreshed.last_sampled_at = now
            refreshed.last_sample_error = None
            refreshed.sample_lease_owner = None
            refreshed.sample_lease_expires_at = None
            await session.commit()


async def initialize_demo_scenario(
    db: DatabaseManager,
    pipeline: TelemetryPipeline,
    simulator: SimulatorAdapter,
    doctor: TokenPayload | None = None,
    *,
    wound_id: int | None = None,
    mode: str = "STANDARD",
    settings: Settings | None = None,
) -> DemoLifecycleOverviewResponse:
    if mode not in {"STANDARD", "INSUFFICIENT_DEMO"}:
        raise HTTPException(422, "未知的演示场景模式")
    now = now_mysql_naive()
    targets = await _initialization_targets(db, wound_id)
    for w, _d, _m, _h, _p, _policy in targets:
        await _initialize_one(db, pipeline, simulator, doctor, w.id, mode, now)
    active_settings = settings or get_settings()
    return await overview(db, now, settings=active_settings, simulator=simulator)


_monitor_check_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


class DemoLifecycleMonitor:
    def __init__(
        self,
        db: DatabaseManager,
        pipeline: TelemetryPipeline,
        interval: float,
        simulator_adapter: SimulatorAdapter | None = None,
        settings: Settings | None = None,
        *,
        simulator: SimulatorAdapter | None = None,
    ):
        self.db = db
        self.pipeline = pipeline
        self.interval = interval
        self.simulator = simulator_adapter or simulator
        self.settings = settings or get_settings()
        self.worker_id = f"demo-telemetry-{uuid4().hex}"
        self.task: asyncio.Task[None] | None = None
        self.monitor_last_error: str | None = None
        self._check_lock = asyncio.Lock()
        _monitors[id(db)] = self

    async def check(self, now: datetime | None = None) -> None:
        async with self._check_lock:
            if self.settings.db_backend == "sqlite":
                hold = _monitor_check_locks.setdefault(id(self.db), asyncio.Lock())
                async with hold:
                    await self._check_once(now)
            else:
                await self._check_once(now)

    async def _check_once(self, now: datetime | None = None) -> None:
        try:
            rotated = await check_and_rotate_expired_demo_sessions(self.db, self.pipeline, now=now)
            if self.simulator is not None:
                await sample_due_demo_telemetry(
                    self.db,
                    self.pipeline,
                    self.simulator,
                    self.settings,
                    worker_id=self.worker_id,
                    now=now,
                    force_wound_ids=set(rotated),
                )
            self.monitor_last_error = None
        except Exception as exc:
            self.monitor_last_error = f"{type(exc).__name__}: {exc}"[:255]
            logger.warning(
                "demo_scan_failed",
                exc_type=type(exc).__name__,
                error=self.monitor_last_error,
            )

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            await self.check()

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
