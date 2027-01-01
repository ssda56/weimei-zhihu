"""AI conversation session ownership validation, persistence, listing, and deletion."""

import json
from typing import Any

from sqlalchemy import delete, desc, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import DatabaseManager
from app.models import AiMessage, AiSession, KnowledgeDoc
from app.models.base import now_mysql_naive
from app.schemas.ai import AiMessageResponse, AiSessionResponse
from app.schemas.common import VerificationStatus
from app.services.ai.errors import AiSessionNotFoundError, AiSessionWoundMismatchError
from app.services.ai.schemas import ReportArchiveSnapshot, VerificationResult


def load_json_object(raw: str | None) -> dict[str, Any]:
    """Safely parse a JSON object string, returning `{}` on invalid or non-dict values."""
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def message_verification_for_read(raw: str | None) -> dict[str, Any]:
    """Never expose internal archival snapshots in chat-history API payloads."""
    payload = load_json_object(raw)
    payload.pop("report_archive", None)
    return payload


async def annotate_citation_availability(session: AsyncSession, citation_lists: list[Any]) -> None:
    """Mark citations whose underlying `KnowledgeDoc` has been removed from the KB."""
    refs = [ref for group in citation_lists for ref in group]

    def _doc_id(ref: Any) -> int | None:
        value = ref.get("doc_id") if isinstance(ref, dict) else ref.doc_id
        return value if isinstance(value, int) else None

    ids = {_doc_id(ref) for ref in refs if _doc_id(ref) is not None}
    if not ids:
        return
    active = set(
        await session.scalars(
            select(KnowledgeDoc.id).where(
                KnowledgeDoc.id.in_(ids), KnowledgeDoc.is_deleted.is_(False)
            )
        )
    )
    for ref in refs:
        doc_id = _doc_id(ref)
        if doc_id is None:
            continue
        removed = doc_id not in active
        label = "原文献已移出知识库" if removed else None
        if isinstance(ref, dict):
            ref.update(source_removed=removed, source_status_label=label)
        else:
            ref.source_removed, ref.source_status_label = removed, label


async def validate_ai_session_binding(
    session: AsyncSession,
    *,
    ai_session_id: int,
    user_id: int,
    wound_id: int,
) -> AiSession:
    """Enforce the `(user_id, wound_id, ai_session_id)` triple ownership contract."""
    ai_sess = await session.scalar(
        select(AiSession).where(
            AiSession.id == ai_session_id,
            AiSession.user_id == user_id,
        )
    )
    if ai_sess is None:
        raise AiSessionNotFoundError("AI conversation session not found")
    if ai_sess.wound_id != wound_id:
        raise AiSessionWoundMismatchError("AI session does not belong to the specified wound")
    return ai_sess


async def persist_chat_turn(
    db: DatabaseManager,
    *,
    user_id: int,
    wound_id: int,
    ai_session_id: int | None,
    question: str,
    verification: VerificationResult,
    pipeline_trace: list[dict[str, Any]],
    charts: list[dict[str, Any]],
    citations: list[dict[str, Any]],
    model_used: str,
    archive_snapshot: ReportArchiveSnapshot | None = None,
) -> tuple[int, int]:
    """Persist one verified user/assistant conversation turn and return `(session_id, msg_id)`."""
    async with db.sessionmaker() as session:
        ai_sess: AiSession | None = None
        if ai_session_id is not None:
            # Persistence-time triple check: never fall back to creating a fresh session when
            # an explicit id is missing, belongs to another user, or points at another wound.
            ai_sess = await validate_ai_session_binding(
                session,
                ai_session_id=ai_session_id,
                user_id=user_id,
                wound_id=wound_id,
            )
        else:
            ai_sess = AiSession(
                user_id=user_id,
                wound_id=wound_id,
                title=question.strip()[:60] or "临床辅助分析",
            )
            session.add(ai_sess)
            await session.flush()
        ai_sess.updated_at = now_mysql_naive()

        user_msg = AiMessage(
            ai_session_id=ai_sess.id,
            role="user",
            content=question,
            verification_status=VerificationStatus.PASSED.value,
            model_used="user",
        )
        session.add(user_msg)

        verification_payload = verification.model_dump(mode="json")
        if archive_snapshot is not None:
            # Same-run report fields; internal archival metadata is stripped before a report row.
            verification_payload["report_archive"] = archive_snapshot.model_dump(mode="json")
        assistant_msg = AiMessage(
            ai_session_id=ai_sess.id,
            role="assistant",
            content=verification.verified_markdown,
            verification_status=verification.status.value,
            pipeline_trace_json=json.dumps(pipeline_trace, ensure_ascii=False),
            charts_json=json.dumps(charts, ensure_ascii=False),
            verification_json=json.dumps(verification_payload, ensure_ascii=False),
            citations_json=json.dumps(citations, ensure_ascii=False),
            model_used=model_used,
        )
        session.add(assistant_msg)
        # Read generated IDs before commit. A post-commit refresh can fail after a durable write.
        await session.flush()
        ids = (ai_sess.id, assistant_msg.id)
        await session.commit()
        return ids


async def delete_user_ai_session(
    session: AsyncSession,
    *,
    ai_session_id: int,
    user_id: int,
) -> None:
    """Permanently delete one AI conversation owned by `user_id` and all of its turns."""
    try:
        owned_id = await session.scalar(
            select(AiSession.id)
            .where(AiSession.id == ai_session_id, AiSession.user_id == user_id)
            .with_for_update()
        )
        if owned_id is None:
            raise AiSessionNotFoundError("AI conversation session not found")
        await session.execute(
            delete(AiMessage)
            .where(AiMessage.ai_session_id == ai_session_id)
            .execution_options(synchronize_session=False)
        )
        result = await session.execute(
            delete(AiSession)
            .where(AiSession.id == ai_session_id, AiSession.user_id == user_id)
            .execution_options(synchronize_session=False)
        )
        if not isinstance(result, CursorResult) or result.rowcount != 1:
            raise AiSessionNotFoundError("AI conversation session not found")
        await session.commit()
    except Exception:
        await session.rollback()
        raise


async def list_user_ai_sessions(
    session: AsyncSession,
    user_id: int,
    *,
    wound_id: int | None = None,
) -> list[AiSessionResponse]:
    """List historical AI conversation sessions and turns owned by `user_id`."""
    stmt = select(AiSession).where(AiSession.user_id == user_id)
    if wound_id is not None:
        stmt = stmt.where(AiSession.wound_id == wound_id)
    sessions = list(
        (await session.scalars(stmt.order_by(desc(AiSession.updated_at), desc(AiSession.id)))).all()
    )
    results: list[AiSessionResponse] = []
    for s in sessions:
        msgs = list(
            (
                await session.scalars(
                    select(AiMessage)
                    .where(AiMessage.ai_session_id == s.id)
                    .order_by(AiMessage.created_at.asc(), AiMessage.id.asc())
                )
            ).all()
        )
        results.append(
            AiSessionResponse(
                id=s.id,
                user_id=s.user_id,
                wound_id=s.wound_id,
                title=s.title,
                created_at=s.created_at,
                updated_at=s.updated_at,
                messages=[
                    AiMessageResponse(
                        id=m.id,
                        ai_session_id=m.ai_session_id,
                        role=m.role,
                        content=m.content,
                        verification_status=VerificationStatus(m.verification_status),
                        pipeline_trace=(
                            json.loads(m.pipeline_trace_json) if m.pipeline_trace_json else []
                        ),
                        charts=json.loads(m.charts_json) if m.charts_json else [],
                        verification=message_verification_for_read(m.verification_json),
                        citations=json.loads(m.citations_json) if m.citations_json else [],
                        model_used=m.model_used,
                        created_at=m.created_at,
                    )
                    for m in msgs
                ],
            )
        )
    await annotate_citation_availability(
        session, [msg.citations for row in results for msg in row.messages]
    )
    return results
