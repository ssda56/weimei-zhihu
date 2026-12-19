"""Per-document coordination and durable cleanup checkpoints."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import TokenPayload
from app.models import KnowledgeAuditLog, KnowledgeChunk, KnowledgeDoc
from app.models.base import now_mysql_naive
from app.services.rag.vector_store import get_vector_store

_inflight: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_running: dict[int, asyncio.Event] = {}


def _lock(key: str) -> asyncio.Lock:
    return _inflight.setdefault(key, asyncio.Lock())


@asynccontextmanager
async def vector_task(doc_id: int) -> AsyncIterator[asyncio.Event]:
    async with _lock(f"doc:{doc_id}"):
        token = asyncio.Event()
        _running[doc_id] = token
        try:
            yield token
        finally:
            _running.pop(doc_id, None)


def cancel(doc_id: int) -> None:
    if event := _running.get(doc_id):
        event.set()


async def child_ids(session: AsyncSession, doc_id: int) -> list[int]:
    return list(
        await session.scalars(
            select(KnowledgeChunk.id).where(
                KnowledgeChunk.doc_id == doc_id, KnowledgeChunk.chunk_role == "CHILD"
            )
        )
    )


def audit(
    doc: KnowledgeDoc,
    action: str,
    operator: TokenPayload | None,
    ids: list[int] | None = None,
    matched_by: str = "",
) -> KnowledgeAuditLog:
    return KnowledgeAuditLog(
        doc_id=doc.id,
        file_sha256=doc.file_sha256,
        doc_title=doc.title[:256],
        action=action,
        operator_user_id=operator.user_id if operator else None,
        operator_name=operator.full_name if operator else "SYSTEM",
        detail=f"source_origin={doc.source_origin} pmid={doc.pmid or ''} matched_by={matched_by}",
        pending_vector_chunk_ids_json=json.dumps(ids) if ids is not None else None,
    )


async def clean_audit(session: AsyncSession, settings: Settings, row: KnowledgeAuditLog) -> bool:
    ids = json.loads(row.pending_vector_chunk_ids_json or "[]")
    # Empty upgrade sets must never fall back to deleting the new document.
    if (ids or row.action == "PERMANENT_DELETE") and not await get_vector_store(
        settings
    ).delete_document_vectors(row.doc_id, ids):
        return False
    row.pending_vector_chunk_ids_json = None
    row.vector_cleaned_at = now_mysql_naive()
    await session.commit()
    return True
