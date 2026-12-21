"""Independent medical RAG knowledge base management & search routes."""

import asyncio
import json
import time
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_db_session, require_doctor
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload
from app.models import KnowledgeChunk, KnowledgeDoc
from app.schemas.rag import (
    BatchDeleteRequest,
    BatchDeleteResponse,
    DocumentLifecycleResponse,
    IngestResult,
    KnowledgeDocumentPageResponse,
    KnowledgeDocumentResponse,
    PubMedImportItem,
    PubMedImportRequest,
    PubMedJob,
    PubMedQueryRequest,
    PubMedResults,
    PubMedSearch,
    PubMedTranslation,
    PubMedVerifyFulltextRequest,
    PubMedVerifyFulltextResponse,
    RagProgress,
    RagSearchRequest,
    RagSearchResponse,
    VectorCleanupResult,
    VectorReindexRequest,
    VectorReindexResult,
)
from app.services.rag import (
    DocumentMetadata,
    batch_soft_delete_documents,
    cleanup_pending_vectors,
    ingest_document,
    permanent_delete_document,
    reindex_missing_vectors,
    restore_document,
    retrieve_evidence_detailed,
    soft_delete_document,
)
from app.services.rag.batch_importer import (
    BatchImportManager,
    ItemPatch,
    Row,
    StartBatch,
    SubmitBatch,
)
from app.services.rag.ingestion import document_progress
from app.services.rag.jobs import RagJobs, Work
from app.services.rag.pubmed_client import PubMedClient, PubMedError
from app.services.rag.pubmed_importer import PubMedBatches, search, verify_fulltext_availability
from app.services.rag.pubmed_query import links, translate_query


def _queue(jobs: RagJobs, response: Response, work: Work, doc_id: int | None = None) -> RagProgress:
    try:
        job = jobs.submit(work, doc_id)
    except asyncio.QueueFull as exc:
        raise HTTPException(429, "文献任务队列已满，请稍后重试") from exc
    response.status_code = 202
    return job


router = APIRouter(prefix="/rag", tags=["rag"])

ALLOWED_EXTENSIONS = (".pdf", ".docx", ".md", ".txt")


Doctor = Annotated[TokenPayload, Depends(require_doctor)]
DB = Annotated[AsyncSession, Depends(get_db_session)]
Config = Annotated[Settings, Depends(get_app_settings)]


async def _documents(
    session: AsyncSession,
    trash: bool,
    q: str | None,
    source_origin: str | None,
    content_scope: str | None,
    import_batch_id: str | None,
    page: int | None,
    page_size: int,
) -> KnowledgeDocumentPageResponse | list[KnowledgeDocumentResponse]:
    d = KnowledgeDoc
    stmt = select(d).where(d.is_deleted.is_(trash))
    for col, value in (
        (d.source_origin, source_origin),
        (d.content_scope, content_scope),
        (d.import_batch_id, import_batch_id),
    ):
        if value:
            stmt = stmt.where(col == value)
    if q and q.strip():
        stmt = stmt.where(
            or_(
                *(
                    c.icontains(q.strip(), autoescape=True)
                    for c in (
                        d.title,
                        d.title_zh,
                        d.collection_name,
                        d.doi_or_ref,
                        d.doi_normalized,
                        d.pmid,
                        d.pmcid,
                        d.wound_tags_json,
                    )
                )
            )
        )
    if page:
        total = await session.scalar(stmt.with_only_columns(func.count(d.id)))
        stmt = stmt.limit(page_size).offset((page - 1) * page_size)
    docs = list(
        await session.scalars(
            stmt.order_by(desc(d.deleted_at if trash else d.created_at), desc(d.id))
        )
    )
    chunk_counts: dict[int, int] = {}
    if docs:
        rows = (
            await session.execute(
                select(KnowledgeChunk.doc_id, func.count(KnowledgeChunk.id))
                .where(KnowledgeChunk.doc_id.in_([d.id for d in docs]))
                .group_by(KnowledgeChunk.doc_id)
            )
        ).all()
        chunk_counts = {int(doc_id): int(cnt) for doc_id, cnt in rows}

    results: list[KnowledgeDocumentResponse] = []
    for doc in docs:
        try:
            tags = json.loads(doc.wound_tags_json)
            if not isinstance(tags, list):
                tags = []
        except (ValueError, TypeError):
            tags = []
        results.append(
            KnowledgeDocumentResponse(
                is_deleted=doc.is_deleted,
                deleted_at=doc.deleted_at,
                deleted_by_name=doc.deleted_by_name,
                vector_cleanup_pending=doc.vector_cleanup_pending,
                source_origin=doc.source_origin,
                authors=json.loads(doc.authors_json or "[]"),
                journal=doc.journal,
                publication_types=json.loads(doc.publication_types_json or "[]"),
                mesh_terms=json.loads(doc.mesh_terms_json or "[]"),
                fulltext_license=doc.fulltext_license,
                fulltext_source_channel=doc.fulltext_source_channel,
                fulltext_source_url=doc.fulltext_source_url,
                **links(doc.pmid, doc.pmcid, doc.doi_normalized),
                external_id=doc.external_id,
                pmid=doc.pmid,
                pmcid=doc.pmcid,
                doi_normalized=doc.doi_normalized,
                content_scope=doc.content_scope,
                import_batch_id=doc.import_batch_id,
                id=doc.id,
                file_sha256=doc.file_sha256,
                title=doc.title,
                title_zh=doc.title_zh,
                collection_name=doc.collection_name,
                source_type=doc.source_type,
                evidence_level=doc.evidence_level,
                wound_tags=[str(t) for t in tags],
                year=doc.year,
                doi_or_ref=doc.doi_or_ref,
                chunk_count=chunk_counts.get(doc.id, 0),
                status=doc.status,
                vector_status=doc.vector_status,
                created_at=doc.created_at,
            )
        )

    if page is None:
        return results
    counts = dict(
        (await session.execute(select(d.is_deleted, func.count()).group_by(d.is_deleted))).all()
    )
    return KnowledgeDocumentPageResponse(
        items=results,
        total=total or 0,
        page=page,
        page_size=page_size,
        active_count=counts.get(False, 0),
        trash_count=counts.get(True, 0),
    )


@router.get("/documents")
async def get_rag_documents(
    session: DB,
    user: Annotated[TokenPayload, Depends(get_current_user)],
    q: str | None = None,
    source_origin: str | None = None,
    content_scope: str | None = None,
    import_batch_id: str | None = None,
    page: int | None = Query(default=None, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> KnowledgeDocumentPageResponse | list[KnowledgeDocumentResponse]:
    result = await _documents(
        session, False, q, source_origin, content_scope, import_batch_id, page, page_size
    )

    return result


@router.get("/documents/trash")
async def get_rag_trash(
    session: DB,
    user: Doctor,
    q: str | None = None,
    source_origin: str | None = None,
    content_scope: str | None = None,
    import_batch_id: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> KnowledgeDocumentPageResponse:
    result = await _documents(
        session, True, q, source_origin, content_scope, import_batch_id, page, page_size
    )
    assert isinstance(result, KnowledgeDocumentPageResponse)
    return result


@router.post("/documents/batch-delete")
async def batch_delete(
    payload: BatchDeleteRequest, session: DB, doctor: Doctor, settings: Config
) -> BatchDeleteResponse:
    return await batch_soft_delete_documents(session, payload.doc_ids, doctor, settings)


@router.post("/vectors/cleanup")
async def cleanup_vectors(session: DB, doctor: Doctor, settings: Config) -> VectorCleanupResult:
    return await cleanup_pending_vectors(session, settings)


@router.delete("/documents/{doc_id}")
async def handle_soft_delete_document(
    doc_id: int, session: DB, doctor: Doctor, settings: Config
) -> DocumentLifecycleResponse:
    return await soft_delete_document(session, doc_id, doctor, settings)


@router.post("/documents/{doc_id}/restore")
async def handle_restore_document(
    doc_id: int, session: DB, doctor: Doctor, settings: Config
) -> DocumentLifecycleResponse:
    return await restore_document(session, doc_id, doctor, settings)


@router.delete("/documents/{doc_id}/permanent")
async def handle_permanent_delete_document(
    doc_id: int, session: DB, doctor: Doctor, settings: Config
) -> DocumentLifecycleResponse:
    return await permanent_delete_document(session, doc_id, doctor, settings)


@router.post(
    "/documents",
    response_model=IngestResult | RagProgress,
    responses={202: {"model": RagProgress}},
    status_code=status.HTTP_201_CREATED,
)
async def post_rag_document(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File(...)],
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    title: Annotated[str | None, Form()] = None,
    source_type: Annotated[str, Form()] = "GUIDELINE",
    evidence_level: Annotated[str, Form()] = "LEVEL_2",
    wound_tags: Annotated[str, Form()] = "",
    year: Annotated[int, Form()] = 2025,
    doi_or_ref: Annotated[str, Form()] = "",
    allow_content_upgrade: Annotated[bool, Form()] = False,
    async_mode: Annotated[bool, Form()] = False,
    async_query: Annotated[bool, Query(alias="async_mode")] = False,
) -> IngestResult | RagProgress:
    """Upload PDF/DOCX/MD document -> sha256 dedup -> Parent-Child chunking & indexing (DOCTOR)."""
    filename = file.filename or "uploaded.md"
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported document format; allowed: {', '.join(ALLOWED_EXTENSIONS)}",
        )

    content_bytes = await file.read(settings.rag_max_upload_bytes + 1)
    if len(content_bytes) > settings.rag_max_upload_bytes:
        raise HTTPException(413, "文献文件超过大小限制")
    if not content_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded document is empty",
        )

    parsed_tags = [t.strip() for t in wound_tags.split(",") if t.strip()]
    resolved_title = (title or filename.rsplit(".", 1)[0]).strip()

    metadata = DocumentMetadata(
        title=resolved_title,
        source_type=source_type,
        evidence_level=evidence_level,
        wound_tags=parsed_tags,
        year=year,
        doi_or_ref=doi_or_ref,
    )
    if async_mode or async_query:
        manager: DatabaseManager = request.app.state.db

        async def upload(job: RagProgress) -> None:
            async with manager.sessionmaker() as db:
                result = await ingest_document(
                    db,
                    filename=filename,
                    content_bytes=content_bytes,
                    metadata=metadata,
                    operator=_doctor,
                    settings=settings,
                    progress=job,
                    allow_content_upgrade=allow_content_upgrade,
                )
                job.status = result.status
                job.vector_status = result.vector_status

        return _queue(request.app.state.rag_jobs, response, upload)
    try:
        return await ingest_document(
            session,
            filename=filename,
            content_bytes=content_bytes,
            metadata=metadata,
            operator=_doctor,
            settings=settings,
            allow_content_upgrade=allow_content_upgrade,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.post("/search", response_model=RagSearchResponse)
async def post_rag_search(
    payload: RagSearchRequest,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RagSearchResponse:
    """Run standalone hybrid/offline RAG retrieval for clinician inspection (DOCTOR)."""
    started = time.perf_counter()
    result = await retrieve_evidence_detailed(
        session,
        query=payload.query,
        wound_type=payload.wound_type,
        top_k=payload.top_k,
        settings=settings,
        mode_override=payload.mode,
    )
    elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
    return RagSearchResponse(latency_ms=elapsed_ms, **result.model_dump())


@router.post(
    "/vectors/reindex",
    response_model=VectorReindexResult | RagProgress,
    responses={202: {"model": RagProgress}},
)
async def post_vector_reindex(
    request: Request,
    response: Response,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: VectorReindexRequest | None = None,
    async_mode: bool = False,
) -> VectorReindexResult | RagProgress:
    options = payload or VectorReindexRequest()
    if options.async_mode or async_mode:
        manager: DatabaseManager = request.app.state.db

        async def repair(job: RagProgress) -> None:
            async with manager.sessionmaker() as db:
                await reindex_missing_vectors(
                    db, settings=settings, doc_id=options.doc_id, force=options.force, progress=job
                )

        return _queue(request.app.state.rag_jobs, response, repair, options.doc_id)
    return await reindex_missing_vectors(
        session, settings=settings, doc_id=options.doc_id, force=options.force
    )


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: str, request: Request, _doctor: Annotated[TokenPayload, Depends(require_doctor)]
) -> RagProgress:
    job: RagProgress | None = request.app.state.rag_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "未找到文献任务")
    return job


@router.get("/documents/{doc_id}/progress")
async def get_progress(
    doc_id: int,
    request: Request,
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> RagProgress:
    jobs: RagJobs = request.app.state.rag_jobs
    result = jobs.active(doc_id) or await document_progress(session, doc_id, settings)
    if not result:
        raise HTTPException(404, "未找到文献")
    return result


def _pubmed(request: Request, settings: Settings) -> PubMedClient:
    return PubMedClient(settings, getattr(request.app.state, "pubmed_transport", None))


@router.post("/pubmed/translate-query")
async def pubmed_translate(
    payload: PubMedQueryRequest, request: Request, doctor: Doctor, settings: Config
) -> PubMedTranslation:
    try:
        return await translate_query(
            payload.query,
            settings,
            use_ai=payload.use_ai,
            transport=_pubmed(request, settings).transport,
        )
    except ValueError:
        raise HTTPException(422, "请仅输入医学检索词或文献标识符") from None


@router.post("/pubmed/search")
async def pubmed_search(
    payload: PubMedSearch, request: Request, doctor: Doctor, settings: Config, session: DB
) -> PubMedResults:
    try:
        return await search(session, _pubmed(request, settings), payload)
    except ValueError:
        raise HTTPException(422, "请核对医学检索词、研究类型及年份") from None
    except (PubMedError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, "文献服务暂不可用，请稍后重试") from None


@router.post("/pubmed/verify-fulltext")
async def pubmed_verify_fulltext(
    payload: PubMedVerifyFulltextRequest, request: Request, doctor: Doctor, settings: Config
) -> PubMedVerifyFulltextResponse:
    items = await verify_fulltext_availability(
        _pubmed(request, settings), payload.items, payload.strategy
    )
    return PubMedVerifyFulltextResponse(items=items)


async def _submit_pubmed(
    items: list[PubMedImportItem],
    background: bool,
    request: Request,
    response: Response,
    doctor: TokenPayload,
    settings: Settings,
) -> PubMedJob:
    if len(items) > settings.pubmed_max_batch_import:
        raise HTTPException(422, "超过单批导入上限")
    batches: PubMedBatches = request.app.state.pubmed_batches
    try:
        job = await batches.submit(
            items, request.app.state.db, doctor, _pubmed(request, settings), background
        )
    except asyncio.QueueFull:
        raise HTTPException(429, "文献任务队列已满，请稍后重试") from None
    if background:
        response.status_code = 202
    return job


@router.post("/pubmed/import")
async def pubmed_import(
    payload: PubMedImportRequest,
    request: Request,
    response: Response,
    doctor: Doctor,
    settings: Config,
) -> PubMedJob:
    return await _submit_pubmed(
        [
            i
            if "import_mode" in i.model_fields_set
            else i.model_copy(update={"import_mode": payload.import_mode})
            for i in payload.items
        ],
        payload.async_mode,
        request,
        response,
        doctor,
        settings,
    )


@router.get("/pubmed/import-jobs/{job_id}")
async def pubmed_progress(job_id: str, request: Request, doctor: Doctor) -> PubMedJob:
    batches: PubMedBatches = request.app.state.pubmed_batches
    batch = batches.recent.get(job_id)
    if not batch:
        raise HTTPException(404, "未找到该导入批次")
    return batch


@router.post("/pubmed/import-jobs/{job_id}/retry")
async def pubmed_retry(
    job_id: str, request: Request, response: Response, doctor: Doctor, settings: Config
) -> PubMedJob:
    batch = await pubmed_progress(job_id, request, doctor)
    items: list[PubMedImportItem] = [
        i for i in batch.items if i.status == "FAILED" or (i.status == "SKIPPED" and i.retryable)
    ]
    if batch.status not in {"FAILED", "COMPLETED"} or not items:
        raise HTTPException(409, "当前没有可重试的失败批次")
    return await _submit_pubmed(items, True, request, response, doctor, settings)


def _manager(request: Request, settings: Config) -> BatchImportManager:
    state = request.app.state
    if not hasattr(state, "batch_imports"):
        state.batch_imports = BatchImportManager(state.db, settings)
    manager: BatchImportManager = state.batch_imports
    manager.transport = getattr(state, "pubmed_transport", None)
    return manager


Manager = Annotated[BatchImportManager, Depends(_manager)]
_batches = APIRouter(prefix="/batch-imports/sessions")


@_batches.post("")
async def start_import(payload: StartBatch, doctor: Doctor, manager: Manager) -> Row:
    return await manager.start(doctor, payload)


@_batches.get("")
async def list_imports(
    doctor: Doctor,
    manager: Manager,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> Row:
    return await manager.recent(doctor.user_id, page, page_size)


@_batches.get("/{session_uid}")
async def get_import(session_uid: str, doctor: Doctor, manager: Manager) -> Row:
    b = await manager.get(session_uid, doctor.user_id)
    return await manager.view(b, await manager.items(b.uid))


@_batches.put("/{session_uid}/chunks/{chunk_index}")
async def put_chunk(
    session_uid: str,
    chunk_index: int,
    doctor: Doctor,
    manager: Manager,
    file_index: Annotated[int, Form()],
    chunk: Annotated[UploadFile, File()],
    chunk_sha256: Annotated[str | None, Form()] = None,
) -> Row:
    return await manager.chunk(
        doctor.user_id, session_uid, chunk_index, file_index, chunk, chunk_sha256
    )


@_batches.post("/{session_uid}/finalize")
async def preview_import(session_uid: str, doctor: Doctor, manager: Manager) -> Row:
    return await manager.finalize(doctor.user_id, session_uid)


@_batches.post("/{session_uid}/submit")
async def submit_import(
    session_uid: str, payload: SubmitBatch, doctor: Doctor, manager: Manager
) -> Row:
    return await manager.submit(doctor.user_id, session_uid, payload)


@_batches.patch("/{session_uid}/items/{item_id}")
async def patch_import_item(
    session_uid: str,
    item_id: int,
    payload: ItemPatch,
    doctor: Doctor,
    manager: Manager,
) -> Row:
    return await manager.patch_item(doctor.user_id, session_uid, item_id, payload)


@_batches.post("/{session_uid}/retry")
async def retry_import(session_uid: str, doctor: Doctor, manager: Manager) -> Row:
    return await manager.submit(doctor.user_id, session_uid, None)


@_batches.post("/{session_uid}/cancel")
async def cancel_import(session_uid: str, doctor: Doctor, manager: Manager) -> Row:
    return await manager.cancel(doctor.user_id, session_uid)


router.include_router(_batches)
