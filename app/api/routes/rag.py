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
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_db_session, require_doctor
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import TokenPayload
from app.models import KnowledgeChunk, KnowledgeDoc
from app.schemas.rag import (
    IngestResult,
    KnowledgeDocumentResponse,
    RagProgress,
    RagSearchRequest,
    RagSearchResponse,
    VectorReindexRequest,
    VectorReindexResult,
)
from app.services.rag import (
    DocumentMetadata,
    ingest_document,
    reindex_missing_vectors,
    retrieve_evidence,
)
from app.services.rag.ingestion import document_progress
from app.services.rag.jobs import RagJobs, Work


def _queue(jobs: RagJobs, response: Response, work: Work, doc_id: int | None = None) -> RagProgress:
    try:
        job = jobs.submit(work, doc_id)
    except asyncio.QueueFull as exc:
        raise HTTPException(429, "文献任务队列已满，请稍后重试") from exc
    response.status_code = 202
    return job


router = APIRouter(prefix="/rag", tags=["rag"])

ALLOWED_EXTENSIONS = (".pdf", ".docx", ".md", ".txt")


@router.get("/documents", response_model=list[KnowledgeDocumentResponse])
async def get_rag_documents(
    _current_user: Annotated[TokenPayload, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[KnowledgeDocumentResponse]:
    """List indexed medical literature & experimental knowledge documents."""
    docs = list(
        (await session.scalars(select(KnowledgeDoc).order_by(desc(KnowledgeDoc.created_at)))).all()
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
    for d in docs:
        try:
            tags = json.loads(d.wound_tags_json)
            if not isinstance(tags, list):
                tags = []
        except (ValueError, TypeError):
            tags = []
        results.append(
            KnowledgeDocumentResponse(
                id=d.id,
                file_sha256=d.file_sha256,
                title=d.title,
                source_type=d.source_type,
                evidence_level=d.evidence_level,
                wound_tags=[str(t) for t in tags],
                year=d.year,
                doi_or_ref=d.doi_or_ref,
                chunk_count=chunk_counts.get(d.id, 0),
                status=d.status,
                vector_status=d.vector_status,
                created_at=d.created_at,
            )
        )
    return results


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
                    settings=settings,
                    progress=job,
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
            settings=settings,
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
    hits = await retrieve_evidence(
        session,
        query=payload.query,
        wound_type=payload.wound_type,
        top_k=payload.top_k,
        settings=settings,
        mode_override=payload.mode,
    )
    elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
    mode = (
        hits[0].retrieval_mode
        if hits
        else ("hybrid_rrf" if settings.rag_hybrid_enabled else "bm25_offline")
    )
    return RagSearchResponse(mode=mode, latency_ms=elapsed_ms, hits=hits)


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
