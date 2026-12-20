"""Transactional document lifecycle with post-commit index maintenance."""

from contextlib import AsyncExitStack

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import Settings
from app.core.security import TokenPayload
from app.models import KnowledgeAuditLog as Log
from app.models import KnowledgeDoc as Doc
from app.models.base import now_mysql_naive
from app.services.rag.bm25_index import get_bm25_index
from app.services.rag.ingestion import reindex_document_vectors
from app.services.rag.operations import _lock, audit, cancel, child_ids, clean_audit
from app.services.rag.schemas import (
    BatchDeleteFailure,
    BatchDeleteRequest,
    BatchDeleteResponse,
    DocumentLifecycleResponse,
    VectorCleanupResult,
)
from app.services.rag.vector_store import get_vector_store


def _response(doc: Doc) -> DocumentLifecycleResponse:
    return DocumentLifecycleResponse(
        doc_id=doc.id,
        is_deleted=doc.is_deleted,
        deleted_at=doc.deleted_at,
        deleted_by_user_id=doc.deleted_by_user_id,
        deleted_by_name=doc.deleted_by_name,
        vector_cleanup_pending=doc.vector_cleanup_pending,
        fulltext_source_channel=doc.fulltext_source_channel,
        fulltext_source_url=doc.fulltext_source_url,
    )


async def _get(session: AsyncSession, doc_id: int) -> Doc:
    doc = await session.get(Doc, doc_id, with_for_update=True, populate_existing=True)
    if doc is None:
        await session.rollback()
        raise HTTPException(404, "未找到文献")
    return doc


async def _remove(
    session: AsyncSession, ids: list[int], operator: TokenPayload, settings: Settings, action: str
) -> tuple[BatchDeleteResponse, dict[int, Doc]]:
    result = BatchDeleteResponse()
    async with AsyncExitStack() as stack:
        for key in sorted(set(ids)):
            cancel(key)
            await stack.enter_async_context(_lock(f"doc:{key}"))
        docs = {
            d.id: d
            for d in await session.scalars(
                select(Doc)
                .options(defer(Doc.wound_tags_json))
                .where(Doc.id.in_(ids))
                .order_by(Doc.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        now = now_mysql_naive()
        for key in dict.fromkeys(ids):
            doc = docs.get(key)
            if not doc:
                result.failed.append(BatchDeleteFailure(doc_id=key, reason="未找到文献"))
            elif doc.is_deleted:
                result.already_deleted_ids.append(key)
            else:
                doc.is_deleted = True
                doc.deleted_at = now
                doc.deleted_by_user_id = operator.user_id
                doc.deleted_by_name = operator.full_name
                doc.vector_cleanup_pending = settings.rag_hybrid_enabled
                session.add(audit(doc, action, operator))
                result.deleted_ids.append(key)
        await session.commit()
        if result.deleted_ids:
            await get_bm25_index(settings).sync_from_db(session, release_reads=True)
            if settings.rag_hybrid_enabled:
                store = get_vector_store(settings)
                for key in result.deleted_ids:
                    docs[key].vector_cleanup_pending = not await store.delete_document_vectors(key)
                await session.commit()
        result.vector_cleanup_pending_ids = [
            key for key, d in docs.items() if d.vector_cleanup_pending
        ]
        return result, docs


async def soft_delete_document(
    session: AsyncSession,
    doc_id: int,
    operator: TokenPayload,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> DocumentLifecycleResponse:
    _, docs = await _remove(session, [doc_id], operator, settings, "SOFT_DELETE")
    if not docs:
        raise HTTPException(404, "未找到文献")
    return _response(docs[doc_id])


async def batch_soft_delete_documents(
    session: AsyncSession,
    doc_ids: list[int],
    operator: TokenPayload,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> BatchDeleteResponse:
    ids = BatchDeleteRequest(doc_ids=doc_ids).doc_ids
    result, _ = await _remove(session, ids, operator, settings, "BATCH_DELETE")
    return result


async def restore_document(
    session: AsyncSession,
    doc_id: int,
    operator: TokenPayload,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> DocumentLifecycleResponse:
    async with _lock(f"doc:{doc_id}"):
        doc = await _get(session, doc_id)
        if not doc.is_deleted:
            await session.commit()
            return _response(doc)
        doc.is_deleted = False
        doc.deleted_at = None
        doc.deleted_by_user_id = None
        doc.deleted_by_name = ""
        doc.vector_cleanup_pending = False
        repair = settings.rag_hybrid_enabled and doc.status == "INDEXED"
        doc.vector_status = "PENDING" if repair else "NOT_CONFIGURED"
        doc.vector_error = ""
        doc.vector_indexed_at = None
        session.add(audit(doc, "RESTORE", operator))
        await session.commit()
        await get_bm25_index(settings).sync_from_db(session, release_reads=True)
    if repair:
        await reindex_document_vectors(session, doc_id, settings=settings, transport=transport)
    return _response(doc)


async def permanent_delete_document(
    session: AsyncSession,
    doc_id: int,
    operator: TokenPayload,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> DocumentLifecycleResponse:
    # A rejected request must leave an active vector repair undisturbed.
    deleted = await session.scalar(select(Doc.is_deleted).where(Doc.id == doc_id))
    if deleted is None:
        raise HTTPException(404, "未找到文献")
    if not deleted:
        raise HTTPException(409, "仅允许永久删除回收站文献")
    await session.commit()
    cancel(doc_id)
    async with _lock(f"doc:{doc_id}"):
        try:
            doc = await _get(session, doc_id)
            if not doc.is_deleted:
                raise HTTPException(409, "仅允许永久删除回收站文献")
            row = audit(doc, "PERMANENT_DELETE", operator, await child_ids(session, doc_id))
            session.add(row)
            doc.content_version += 1
            await session.flush()
            await session.execute(delete(Doc).where(Doc.id == doc_id))
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        await get_bm25_index(settings).sync_from_db(session, release_reads=True)
        done = await clean_audit(session, settings, row)
        message = (
            "文献、分块及文本索引已清理，"
            + ("向量已清理" if done else "向量待补偿清理")
            + "。底层存储空间由存储引擎按策略回收或复用。"
        )
        return DocumentLifecycleResponse(
            doc_id=doc_id, is_deleted=True, vector_cleanup_pending=not done, message=message
        )


async def cleanup_pending_vectors(
    session: AsyncSession, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> VectorCleanupResult:
    ids = list(
        await session.scalars(
            select(Doc.id).where(Doc.is_deleted.is_(True), Doc.vector_cleanup_pending.is_(True))
        )
    )
    logs = list(
        await session.scalars(
            select(Log).where(
                Log.vector_cleaned_at.is_(None), Log.pending_vector_chunk_ids_json.is_not(None)
            )
        )
    )
    await session.commit()
    result = VectorCleanupResult(total=len(ids) + len(logs))
    if not settings.rag_hybrid_enabled:
        result.failed = result.total
        return result
    for key in ids:
        async with _lock(f"doc:{key}"):
            doc = await session.get(Doc, key, populate_existing=True, with_for_update=True)
            if doc and doc.is_deleted and doc.vector_cleanup_pending:
                doc.vector_cleanup_pending = not await get_vector_store(
                    settings
                ).delete_document_vectors(key)
                result.failed += int(doc.vector_cleanup_pending)
            await session.commit()
    for row in logs:
        if not await clean_audit(session, settings, row):
            result.failed += 1
    result.cleaned = result.total - result.failed
    return result
