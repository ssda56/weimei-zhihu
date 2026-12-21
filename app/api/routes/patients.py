"""Patients, wounds, measurements, care events, devices, patches & monitoring sessions routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    authorize_wound_access,
    get_current_user,
    get_db_session,
    require_doctor,
)
from app.core.security import TokenPayload
from app.schemas.clinical import (
    CareEventCreateRequest,
    CareEventResponse,
    DeviceResponse,
    MonitoringSessionCreateRequest,
    MonitoringSessionResponse,
    PatchResponse,
    PatientCreateRequest,
    PatientWithWoundsResponse,
    WoundCreateRequest,
    WoundMeasurementCreateRequest,
    WoundMeasurementResponse,
    WoundSummaryResponse,
)
from app.services.clinical_service import (
    create_care_event,
    create_monitoring_session,
    create_patient,
    create_wound,
    create_wound_measurement,
    list_care_events,
    list_devices,
    list_patches,
    list_patients_for_user,
    list_wound_measurements,
    list_wound_sessions,
)
from app.services.demo_lifecycle_service import notify_session

router = APIRouter(tags=["patients-wounds"])


@router.get("/patients", response_model=list[PatientWithWoundsResponse])
async def get_patients(
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[PatientWithWoundsResponse]:
    """List authorized patients (DOCTOR: all, PATIENT: self only) with wound summaries."""
    return await list_patients_for_user(session, current_user)


@router.post(
    "/patients",
    response_model=PatientWithWoundsResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_patient(
    payload: PatientCreateRequest,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> PatientWithWoundsResponse:
    """Create a new patient profile (DOCTOR only)."""
    return await create_patient(session, payload)


@router.post(
    "/patients/{patient_id}/wounds",
    response_model=WoundSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_patient_wound(
    patient_id: int,
    payload: WoundCreateRequest,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> WoundSummaryResponse:
    """Add a wound under a patient (DOCTOR only)."""
    return await create_wound(session, patient_id, payload)


@router.get(
    "/wounds/{wound_id}/measurements",
    response_model=list[WoundMeasurementResponse],
)
async def get_wound_measurements(
    wound_id: int,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[WoundMeasurementResponse]:
    """List macroscopic follow-up measurements for an authorized wound."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await list_wound_measurements(session, wound.id)


@router.post(
    "/wounds/{wound_id}/measurements",
    response_model=WoundMeasurementResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_wound_measurement(
    wound_id: int,
    payload: WoundMeasurementCreateRequest,
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> WoundMeasurementResponse:
    """Record a clinician wound measurement (DOCTOR only)."""
    wound = await authorize_wound_access(wound_id, doctor, session)
    return await create_wound_measurement(session, wound, doctor, payload)


@router.get(
    "/wounds/{wound_id}/care-events",
    response_model=list[CareEventResponse],
)
async def get_wound_care_events(
    wound_id: int,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[CareEventResponse]:
    """List care interventions and symptom reports for an authorized wound."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await list_care_events(session, wound.id)


@router.post(
    "/wounds/{wound_id}/care-events",
    response_model=CareEventResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_wound_care_event(
    wound_id: int,
    payload: CareEventCreateRequest,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> CareEventResponse:
    """Record a care event (DOCTOR: all types; PATIENT: PATIENT_SYMPTOM on own wound only)."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await create_care_event(session, wound, current_user, payload)


@router.get("/wounds/{wound_id}/sessions", response_model=list[MonitoringSessionResponse])
async def get_wound_sessions(
    wound_id: int,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[MonitoringSessionResponse]:
    """List all ACTIVE + CLOSED monitoring sessions for an authorized wound (RBAC inherited)."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await list_wound_sessions(session, wound)


@router.get("/devices", response_model=list[DeviceResponse])
async def get_devices(
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[DeviceResponse]:
    """List all ESP32-S3 mainboard devices (DOCTOR only)."""
    return await list_devices(session)


@router.get("/patches", response_model=list[PatchResponse])
async def get_patches(
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
) -> list[PatchResponse]:
    """List disposable smart patch inventory (DOCTOR only)."""
    return await list_patches(session, status_filter=status_filter)


@router.post(
    "/monitoring-sessions",
    response_model=MonitoringSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_monitoring_session(
    payload: MonitoringSessionCreateRequest,
    request: Request,
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> MonitoringSessionResponse:
    """Atomically start a new ternary monitoring session (closes previous & logs PATCH_CHANGE)."""
    resp = await create_monitoring_session(session, doctor, payload)
    await notify_session(session, request.app.state.telemetry_pipeline, resp)
    return resp
