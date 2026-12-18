"""Clinical alerts & SOS acknowledgement routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db_session, require_doctor
from app.api.routes.telemetry import get_telemetry_pipeline
from app.core.security import TokenPayload
from app.schemas.telemetry import AlertResponse, AlertUpdateRequest
from app.services.alert_service import list_alerts_for_user, update_alert_status
from app.services.telemetry.pipeline import TelemetryPipeline

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertResponse])
async def get_alerts(
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    wound_id: int | None = None,
    alert_type: str | None = None,
) -> list[AlertResponse]:
    """List RBAC-scoped alerts (DOCTOR: all, PATIENT: own wounds only)."""
    return await list_alerts_for_user(
        session,
        current_user,
        status_filter=status_filter,
        wound_id=wound_id,
        alert_type=alert_type,
    )


@router.patch("/{alert_id}", response_model=AlertResponse)
async def patch_alert(
    alert_id: int,
    payload: AlertUpdateRequest,
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    pipeline: Annotated[TelemetryPipeline, Depends(get_telemetry_pipeline)],
) -> AlertResponse:
    """Acknowledge or resolve an alert/SOS (DOCTOR only) and broadcast via WebSocket."""
    return await update_alert_status(session, alert_id, doctor, payload, pipeline.broker)
