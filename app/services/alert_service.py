"""Alert listing, clinician acknowledgement/resolution, and patient SOS workflow service."""

from fastapi import HTTPException, status
from sqlalchemy import CursorResult, case, desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import TokenPayload, UserRole
from app.models import Alert, CareEvent, MonitoringSession, Patient, SensorReading, Wound
from app.models.base import now_mysql_naive
from app.schemas.telemetry import AlertResponse, AlertUpdateRequest, SosCreateRequest
from app.services.data_provenance import SIMULATOR_SOURCE
from app.services.telemetry.consumers.broker import TelemetryBroker

logger = get_logger(__name__)

ALERT_METRIC_VALUE_MAX_LEN = 64
ALERT_TITLE_MAX_LEN = 160


def _build_sos_metric_value(clean_tags: list[str]) -> str:
    """Build a compact SOS symptom summary strictly within MySQL String(64)."""
    if not clean_tags:
        return "紧急呼救"
    tags_text = "、".join(clean_tags)
    if len(tags_text) <= ALERT_METRIC_VALUE_MAX_LEN:
        return tags_text
    suffix = f"…(共{len(clean_tags)}项)"
    budget = max(1, ALERT_METRIC_VALUE_MAX_LEN - len(suffix))
    prefix = tags_text[:budget].rstrip("、")
    return f"{prefix}{suffix}"


def _truncate_safe(text: str, max_len: int) -> str:
    """Safely bound a string to `max_len` characters with a trailing ellipsis."""
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 1]}…"


def _derive_alert_provenance(alert: Alert, reading_source: str | None) -> tuple[str, bool]:
    """Derive `(data_source, is_simulated)` from linked reading or alert type."""
    if reading_source:
        normalized = reading_source.upper()
        return normalized, normalized == SIMULATOR_SOURCE
    if alert.alert_type == "SOS":
        return "PATIENT_SOS", False
    return SIMULATOR_SOURCE, True


def build_alert_response(
    alert: Alert,
    *,
    wound: Wound | None,
    patient: Patient | None,
    reading_source: str | None,
) -> AlertResponse:
    """Build the single REST/WebSocket alert contract from loaded clinical context."""
    data_source, is_simulated = _derive_alert_provenance(alert, reading_source)
    return AlertResponse(
        id=alert.id,
        wound_id=wound.id if wound else 0,
        patient_id=patient.id if patient else 0,
        patient_name=patient.name if patient else "",
        patient_code=patient.patient_code if patient else "",
        wound_site=wound.wound_site if wound else "",
        session_id=alert.session_id,
        reading_id=alert.reading_id,
        alert_type=alert.alert_type,
        severity=alert.severity,
        metric_name=alert.metric_name,
        metric_value=alert.metric_value,
        threshold_desc=alert.threshold_desc,
        title=alert.title,
        recommendation=alert.recommendation,
        status=alert.status,
        data_source=data_source,
        is_simulated=is_simulated,
        acknowledged_by_user_id=alert.acknowledged_by_user_id,
        acknowledged_by_name=alert.acknowledged_by_name,
        acknowledged_at=alert.acknowledged_at,
        created_at=alert.created_at,
        resolved_at=alert.resolved_at,
    )


async def _serialize_alert(
    session: AsyncSession,
    alert: Alert,
) -> AlertResponse:
    mon_sess = await session.scalar(
        select(MonitoringSession).where(MonitoringSession.id == alert.session_id)
    )
    wound = (
        await session.scalar(select(Wound).where(Wound.id == mon_sess.wound_id))
        if mon_sess is not None
        else None
    )
    patient = (
        await session.scalar(select(Patient).where(Patient.id == wound.patient_id))
        if wound is not None
        else None
    )
    reading_source: str | None = None
    if alert.reading_id is not None:
        reading_source = await session.scalar(
            select(SensorReading.data_source).where(SensorReading.id == alert.reading_id)
        )
    return build_alert_response(
        alert,
        wound=wound,
        patient=patient,
        reading_source=reading_source,
    )


async def trigger_sos(
    session: AsyncSession,
    wound: Wound,
    current_user: TokenPayload,
    req: SosCreateRequest,
    broker: TelemetryBroker,
) -> AlertResponse:
    """Create a CRITICAL SOS alert + SOS_RESPONSE care event and broadcast via WebSocket."""
    active_sess = await session.scalar(
        select(MonitoringSession)
        .where(MonitoringSession.wound_id == wound.id, MonitoringSession.status == "ACTIVE")
        .order_by(desc(MonitoringSession.started_at))
        .limit(1)
    )
    if active_sess is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot trigger SOS: wound has no ACTIVE monitoring session",
        )

    now = now_mysql_naive()
    clean_tags = [t.strip() for t in req.symptom_tags if t.strip()]
    tags_text = "、".join(clean_tags)
    metric_value = _build_sos_metric_value(clean_tags)
    clean_note = req.note.strip()
    detail_parts = []
    if tags_text:
        detail_parts.append(f"自报症状：{tags_text}")
    if clean_note:
        detail_parts.append(f"补充说明：{clean_note}")
    summary = "；".join(detail_parts) or "患者端一键紧急呼救，请值班医护立即响应。"
    alert_title = _truncate_safe(f"患者紧急 SOS 呼救 ({wound.wound_site})", ALERT_TITLE_MAX_LEN)

    alert = Alert(
        session_id=active_sess.id,
        reading_id=None,
        alert_type="SOS",
        severity="CRITICAL",
        metric_name="sos",
        metric_value=metric_value,
        threshold_desc="患者端一键 SOS 触发",
        title=alert_title,
        recommendation=f"{summary} 请医护尽快确认回执并联系患者。",
        status="OPEN",
        created_at=now,
    )
    session.add(alert)

    care_event = CareEvent(
        wound_id=wound.id,
        session_id=active_sess.id,
        operator_user_id=current_user.user_id,
        event_type="SOS_RESPONSE",
        title="患者发起一键 SOS 呼救",
        detail=summary,
        occurred_at=now,
    )
    session.add(care_event)

    await session.commit()
    await session.refresh(alert)

    resp = await _serialize_alert(session, alert)
    await broker.broadcast_event(
        event_type="sos",
        patient_id=wound.patient_id,
        wound_id=wound.id,
        payload=resp.model_dump(mode="json"),
    )
    logger.warning(
        "patient_sos_triggered",
        alert_id=alert.id,
        wound_id=wound.id,
        user_id=current_user.user_id,
    )
    return resp


async def list_alerts_for_user(
    session: AsyncSession,
    current_user: TokenPayload,
    *,
    status_filter: str | None = None,
    wound_id: int | None = None,
    alert_type: str | None = None,
) -> list[AlertResponse]:
    """List alerts with strict RBAC filtering (PATIENT only sees own wounds)."""
    stmt = (
        select(Alert, MonitoringSession, Wound, Patient, SensorReading.data_source)
        .join(MonitoringSession, Alert.session_id == MonitoringSession.id)
        .join(Wound, MonitoringSession.wound_id == Wound.id)
        .join(Patient, Wound.patient_id == Patient.id)
        .outerjoin(SensorReading, Alert.reading_id == SensorReading.id)
        .order_by(desc(Alert.created_at), desc(Alert.id))
    )

    if current_user.role == UserRole.PATIENT:
        if current_user.linked_patient_id is None:
            return []
        stmt = stmt.where(Wound.patient_id == current_user.linked_patient_id)

    if status_filter:
        stmt = stmt.where(Alert.status == status_filter.upper())
    if wound_id is not None:
        stmt = stmt.where(Wound.id == wound_id)
    if alert_type:
        stmt = stmt.where(Alert.alert_type == alert_type.upper())

    rows = (await session.execute(stmt)).all()
    results: list[AlertResponse] = []
    for alert, _sess, wound, patient, reading_source in rows:
        data_source, is_simulated = _derive_alert_provenance(alert, reading_source)
        results.append(
            AlertResponse(
                id=alert.id,
                wound_id=wound.id,
                patient_id=patient.id,
                patient_name=patient.name,
                patient_code=patient.patient_code,
                wound_site=wound.wound_site,
                session_id=alert.session_id,
                reading_id=alert.reading_id,
                alert_type=alert.alert_type,
                severity=alert.severity,
                metric_name=alert.metric_name,
                metric_value=alert.metric_value,
                threshold_desc=alert.threshold_desc,
                title=alert.title,
                recommendation=alert.recommendation,
                status=alert.status,
                data_source=data_source,
                is_simulated=is_simulated,
                acknowledged_by_user_id=alert.acknowledged_by_user_id,
                acknowledged_by_name=alert.acknowledged_by_name,
                acknowledged_at=alert.acknowledged_at,
                created_at=alert.created_at,
                resolved_at=alert.resolved_at,
            )
        )
    return results


async def update_alert_status(
    session: AsyncSession,
    alert_id: int,
    doctor: TokenPayload,
    req: AlertUpdateRequest,
    broker: TelemetryBroker,
) -> AlertResponse:
    """Enforce monotonic alert transitions (OPEN -> ACKNOWLEDGED -> RESOLVED) safely."""
    bind = session.get_bind()
    use_row_locks = bind.dialect.name != "sqlite"

    stmt = select(Alert).where(Alert.id == alert_id)
    if use_row_locks:
        stmt = stmt.with_for_update()
    alert = await session.scalar(stmt)
    if alert is None:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")

    if alert.status == "RESOLVED" and req.status == "ACKNOWLEDGED":
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="已解除告警不可退回已确认状态（RESOLVED 为终态）",
        )

    if alert.status == req.status:
        # Idempotent no-op: preserve original audit fields and do not broadcast fake updates.
        resp = await _serialize_alert(session, alert)
        await session.rollback()
        return resp

    now = now_mysql_naive()
    if req.status == "ACKNOWLEDGED":
        upd = await session.execute(
            update(Alert)
            .where(Alert.id == alert_id, Alert.status == "OPEN")
            .values(
                status="ACKNOWLEDGED",
                acknowledged_by_user_id=doctor.user_id,
                acknowledged_by_name=doctor.full_name,
                acknowledged_at=now,
            )
        )
    else:
        upd = await session.execute(
            update(Alert)
            .where(Alert.id == alert_id, Alert.status.in_(("OPEN", "ACKNOWLEDGED")))
            .values(
                status="RESOLVED",
                acknowledged_by_user_id=case(
                    (Alert.acknowledged_at.is_(None), doctor.user_id),
                    else_=Alert.acknowledged_by_user_id,
                ),
                acknowledged_by_name=case(
                    (Alert.acknowledged_at.is_(None), doctor.full_name),
                    else_=Alert.acknowledged_by_name,
                ),
                acknowledged_at=case(
                    (Alert.acknowledged_at.is_(None), now),
                    else_=Alert.acknowledged_at,
                ),
                resolved_at=now,
            )
        )

    updated_rows = upd.rowcount if isinstance(upd, CursorResult) else 0
    if updated_rows == 0:
        await session.rollback()
        latest = await session.scalar(select(Alert).where(Alert.id == alert_id))
        if latest is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")
        if latest.status == "RESOLVED" and req.status == "ACKNOWLEDGED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="已解除告警不可退回已确认状态（RESOLVED 为终态）",
            )
        if latest.status == req.status:
            return await _serialize_alert(session, latest)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"告警状态冲突：当前状态为 {latest.status}，无法迁移至 {req.status}",
        )

    await session.commit()
    await session.refresh(alert)

    resp = await _serialize_alert(session, alert)
    await broker.broadcast_event(
        event_type="alert_updated",
        patient_id=resp.patient_id,
        wound_id=resp.wound_id,
        payload=resp.model_dump(mode="json"),
    )
    logger.info(
        "alert_status_updated",
        alert_id=alert.id,
        status=alert.status,
        doctor_id=doctor.user_id,
    )
    return resp
