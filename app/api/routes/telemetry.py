"""Hardware telemetry ingest, history readings, simulator, SOS, and WebSocket routes."""

from datetime import timedelta
from typing import Annotated

import jwt
from fastapi import (
    APIRouter,
    Depends,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    authorize_wound_access,
    get_current_user,
    get_db_session,
    require_doctor,
)
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload, decode_access_token
from app.models import KineticsAssessment, MonitoringSession, SensorReading
from app.models.base import now_mysql_naive
from app.schemas.telemetry import (
    AlertResponse,
    SensorReadingResponse,
    SimulatorInjectRequest,
    SimulatorStreamRequest,
    SimulatorStreamStatusResponse,
    SosCreateRequest,
    TelemetryIngestRequest,
    TelemetryIngestResponse,
)
from app.services.alert_service import trigger_sos
from app.services.data_provenance import resolve_telemetry_context
from app.services.telemetry.adapters.http_adapter import ingest_http_telemetry
from app.services.telemetry.adapters.sim_adapter import SimulatorAdapter
from app.services.telemetry.pipeline import TelemetryPipeline, reading_to_response

router = APIRouter(tags=["telemetry"])


def get_telemetry_pipeline(request: Request) -> TelemetryPipeline:
    """Return app-scoped TelemetryPipeline (lazy-initialized if not created by lifespan)."""
    pipeline: TelemetryPipeline | None = getattr(request.app.state, "telemetry_pipeline", None)
    if pipeline is None:
        pipeline = TelemetryPipeline()
        request.app.state.telemetry_pipeline = pipeline
    return pipeline


def get_simulator_adapter(request: Request) -> SimulatorAdapter:
    """Return app-scoped SimulatorAdapter sharing the app TelemetryPipeline."""
    sim: SimulatorAdapter | None = getattr(request.app.state, "simulator_adapter", None)
    if sim is None:
        sim = SimulatorAdapter(get_telemetry_pipeline(request))
        request.app.state.simulator_adapter = sim
    return sim


@router.post("/telemetry/ingest", response_model=TelemetryIngestResponse)
async def post_telemetry_ingest(
    payload: TelemetryIngestRequest,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    pipeline: Annotated[TelemetryPipeline, Depends(get_telemetry_pipeline)],
) -> TelemetryIngestResponse:
    """Ingest a 20B Hex CRC-16 frame or JSON payload through the decoupled telemetry pipeline."""
    return await ingest_http_telemetry(session, pipeline, payload)


@router.get("/wounds/{wound_id}/readings", response_model=list[SensorReadingResponse])
async def get_wound_readings(
    wound_id: int,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: int | None = None,
    hours: Annotated[int | None, Query(ge=1, le=720)] = None,
    data_source: str | None = None,
    include_invalid: bool = True,
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
    include_isolated_simulator: bool = False,
) -> list[SensorReadingResponse]:
    """Return chronological 6-metric telemetry history joined with LACS/ZFMs kinetics."""
    wound = await authorize_wound_access(wound_id, current_user, session)

    if session_id is not None:
        target_session_ids = [session_id]
        # Verify the requested session actually belongs to this authorized wound
        owned = await session.scalar(
            select(MonitoringSession.id).where(
                MonitoringSession.id == session_id,
                MonitoringSession.wound_id == wound.id,
            )
        )
        if owned is None:
            return []
    else:
        target_session_ids = list(
            (
                await session.scalars(
                    select(MonitoringSession.id).where(MonitoringSession.wound_id == wound.id)
                )
            ).all()
        )
        if not target_session_ids:
            return []

    # Auto provenance isolation is applied independently per requested session.  Explicit
    # data_source (or include_isolated_simulator=True) remains the caller's opt-out.
    if not data_source and not include_isolated_simulator:
        source_rows = (
            await session.execute(
                select(SensorReading.session_id, SensorReading.data_source)
                .where(SensorReading.session_id.in_(target_session_ids))
                .distinct()
            )
        ).all()
        sources_by_session: dict[int, set[str]] = {sid: set() for sid in target_session_ids}
        for sid, reading_source in source_rows:
            sources_by_session.setdefault(int(sid), set()).add(str(reading_source))
        allowed_by_session = {
            sid: resolve_telemetry_context(sources)[1]
            for sid, sources in sources_by_session.items()
        }

    stmt = (
        select(SensorReading)
        .where(SensorReading.session_id.in_(target_session_ids))
        .order_by(desc(SensorReading.recorded_at), desc(SensorReading.id))
        .limit(limit)
    )
    if not data_source and not include_isolated_simulator:
        stmt = stmt.where(
            or_(
                *[
                    and_(
                        SensorReading.session_id == sid,
                        SensorReading.data_source.in_(allowed),
                    )
                    for sid, allowed in allowed_by_session.items()
                ]
            )
        )
    if hours is not None:
        now = now_mysql_naive()
        cutoff = now - timedelta(hours=hours)
        stmt = stmt.where(SensorReading.recorded_at.between(cutoff, now))
    if data_source:
        stmt = stmt.where(SensorReading.data_source == data_source.upper())
    if not include_invalid:
        stmt = stmt.where(SensorReading.quality_status != "INVALID")

    readings = list((await session.scalars(stmt)).all())
    readings.reverse()  # Return ascending chronological order for ECharts

    reading_ids = [r.id for r in readings]
    kinetics_map: dict[int, KineticsAssessment] = {}
    if reading_ids:
        assessments = list(
            (
                await session.scalars(
                    select(KineticsAssessment)
                    .where(KineticsAssessment.reading_id.in_(reading_ids))
                    .order_by(KineticsAssessment.assessed_at.asc(), KineticsAssessment.id.asc())
                )
            ).all()
        )
        for assessment in assessments:
            kinetics_map[assessment.reading_id] = assessment

    return [reading_to_response(r, kinetics_map.get(r.id)) for r in readings]


@router.post("/simulator/inject", response_model=TelemetryIngestResponse)
async def post_simulator_inject(
    payload: SimulatorInjectRequest,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    simulator: Annotated[SimulatorAdapter, Depends(get_simulator_adapter)],
) -> TelemetryIngestResponse:
    """Inject a simulated ESP32-S3 20B Hex frame (4 clinical scenarios + fault injection)."""
    return await simulator.inject_once(session, payload)


@router.post("/simulator/stream", response_model=SimulatorStreamStatusResponse)
async def post_simulator_stream(
    payload: SimulatorStreamRequest,
    request: Request,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    simulator: Annotated[SimulatorAdapter, Depends(get_simulator_adapter)],
) -> SimulatorStreamStatusResponse:
    """Start or stop background 3-second automated telemetry streaming (DOCTOR only)."""
    if payload.action == "stop":
        return await simulator.stop_stream(payload.device_uid)
    db: DatabaseManager = request.app.state.db
    return await simulator.start_stream(
        db,
        session,
        device_uid=payload.device_uid,
        wound_id=payload.wound_id,
        scenario=payload.scenario,
        interval_seconds=payload.interval_seconds,
    )


@router.post(
    "/wounds/{wound_id}/sos",
    response_model=AlertResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_wound_sos(
    wound_id: int,
    payload: SosCreateRequest,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    pipeline: Annotated[TelemetryPipeline, Depends(get_telemetry_pipeline)],
) -> AlertResponse:
    """Trigger emergency patient SOS alert + SOS_RESPONSE event + real-time WS push."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await trigger_sos(session, wound, current_user, payload, pipeline.broker)


@router.websocket("/ws/telemetry")
async def ws_telemetry(websocket: WebSocket, token: str = "") -> None:
    """JWT-authenticated, RBAC-filtered live telemetry, alert & SOS WebSocket stream."""
    settings: Settings = getattr(websocket.app.state, "settings", None) or get_settings()
    if not token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    try:
        user = decode_access_token(token, settings)
    except jwt.PyJWTError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    pipeline: TelemetryPipeline | None = getattr(websocket.app.state, "telemetry_pipeline", None)
    if pipeline is None:
        pipeline = TelemetryPipeline()
        websocket.app.state.telemetry_pipeline = pipeline

    await pipeline.broker.connect(websocket, user)
    try:
        await websocket.send_json(
            {
                "event": "connected",
                "data": {
                    "user_id": user.user_id,
                    "role": user.role.value,
                    "linked_patient_id": user.linked_patient_id,
                },
            }
        )
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"event": "pong"})
    except WebSocketDisconnect:
        await pipeline.broker.disconnect(websocket)
    except Exception:
        await pipeline.broker.disconnect(websocket)
