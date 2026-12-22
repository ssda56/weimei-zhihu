"""Verify-Before-Emit AI clinical decision SSE & report routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    authorize_wound_access,
    get_app_settings,
    get_current_user,
    get_db_session,
    require_doctor,
)
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload
from app.schemas.ai import (
    AiChatStreamRequest,
    AiReportArchiveRequest,
    AiReportDeleteResponse,
    AiReportResponse,
    AiSessionDeleteResponse,
    AiSessionResponse,
    AiStatusResponse,
)
from app.services.ai.orchestrator import (
    AiMessageArchiveUnavailableError,
    AiMessageNotFoundError,
    AiReportNotFoundError,
    AiSessionNotFoundError,
    AiSessionWoundMismatchError,
    archive_report_for_message,
    delete_user_ai_session,
    delete_wound_ai_report,
    generate_and_persist_report,
    list_user_ai_sessions,
    list_wound_reports,
    stream_verified_chat_sse,
    validate_ai_session_binding,
)

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/status", response_model=AiStatusResponse)
async def get_ai_status(
    _current_user: Annotated[TokenPayload, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AiStatusResponse:
    """Return runtime LLM & RAG mode flags (online vs local offline fallback)."""
    return AiStatusResponse(
        ai_llm_enabled=settings.ai_llm_enabled,
        llm_mode="online_llm" if settings.ai_llm_enabled else "local_deterministic",
        ai_model=settings.ai_model if settings.ai_llm_enabled else "local-deterministic-v1",
        rag_hybrid_enabled=settings.rag_hybrid_enabled,
        rag_mode="hybrid_qdrant_bm25" if settings.rag_hybrid_enabled else "bm25_offline",
        verifier_enabled=True,
        max_repair_retries=settings.ai_max_repair_retries,
    )


@router.get("/sessions", response_model=list[AiSessionResponse])
async def get_ai_sessions(
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    wound_id: int | None = Query(default=None, gt=0),
) -> list[AiSessionResponse]:
    """List current user's AI conversation sessions, optionally scoped to one authorized wound."""
    if wound_id is not None:
        wound = await authorize_wound_access(wound_id, current_user, session)
        return await list_user_ai_sessions(session, current_user.user_id, wound_id=wound.id)
    return await list_user_ai_sessions(session, current_user.user_id)


@router.delete("/sessions/{ai_session_id}", response_model=AiSessionDeleteResponse)
async def delete_ai_session(
    ai_session_id: Annotated[int, Path(gt=0)],
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AiSessionDeleteResponse:
    """Permanently delete the current user's AI conversation and its messages."""
    try:
        await delete_user_ai_session(
            session,
            ai_session_id=ai_session_id,
            user_id=current_user.user_id,
        )
    except AiSessionNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="AI conversation session not found",
        ) from None
    return AiSessionDeleteResponse(id=ai_session_id, deleted=True)


@router.post("/chat/stream")
async def post_ai_chat_stream(
    payload: AiChatStreamRequest,
    request: Request,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> StreamingResponse:
    """Verify-Before-Emit SSE chat (stage -> verification -> verified_chunk -> charts -> done)."""
    wound = await authorize_wound_access(payload.wound_id, current_user, session)
    if payload.ai_session_id is not None:
        try:
            await validate_ai_session_binding(
                session,
                ai_session_id=payload.ai_session_id,
                user_id=current_user.user_id,
                wound_id=wound.id,
            )
        except AiSessionNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="AI conversation session not found",
            ) from None
        except AiSessionWoundMismatchError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="AI session does not belong to the specified wound",
            ) from None
    db: DatabaseManager = request.app.state.db
    stream = stream_verified_chat_sse(
        db,
        wound=wound,
        question=payload.question,
        current_user=current_user,
        settings=settings,
        ai_session_id=payload.ai_session_id,
        explicit_hours=payload.time_window_hours,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/reports/{wound_id}",
    response_model=AiReportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_ai_report(
    wound_id: int,
    request: Request,
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AiReportResponse:
    """Generate and persist a 5-layer verified clinical wound assessment report (DOCTOR only)."""
    wound = await authorize_wound_access(wound_id, doctor, session)
    db: DatabaseManager = request.app.state.db
    return await generate_and_persist_report(
        db,
        session,
        wound=wound,
        doctor=doctor,
        settings=settings,
    )


@router.post(
    "/reports/{wound_id}/archive",
    response_model=AiReportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_ai_report_archive(
    wound_id: int,
    request: Request,
    payload: AiReportArchiveRequest,
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AiReportResponse:
    """Fast archive of an owned verified report: prepared snapshot or local complete fallback."""
    wound = await authorize_wound_access(wound_id, doctor, session)
    db: DatabaseManager = request.app.state.db
    try:
        return await archive_report_for_message(
            db,
            session,
            wound=wound,
            doctor=doctor,
            settings=settings,
            message_id=payload.message_id,
        )
    except AiMessageNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Verified AI message not found",
        ) from None
    except AiMessageArchiveUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None


@router.delete("/reports/{wound_id}/{report_id}", response_model=AiReportDeleteResponse)
async def delete_ai_report(
    wound_id: int,
    report_id: Annotated[int, Path(gt=0)],
    doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AiReportDeleteResponse:
    """Permanently delete one archived report under this wound (DOCTOR only)."""
    wound = await authorize_wound_access(wound_id, doctor, session)
    try:
        await delete_wound_ai_report(session, wound_id=wound.id, report_id=report_id)
    except AiReportNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="AI report not found",
        ) from None
    return AiReportDeleteResponse(id=report_id, deleted=True)


@router.get("/reports/{wound_id}", response_model=list[AiReportResponse])
async def get_ai_reports(
    wound_id: int,
    current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[AiReportResponse]:
    """List persisted verified AI reports for an authorized wound."""
    wound = await authorize_wound_access(wound_id, current_user, session)
    return await list_wound_reports(session, wound.id)
