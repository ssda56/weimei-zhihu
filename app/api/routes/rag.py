"""Independent medical RAG knowledge base management & search routes."""

import json
import time
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_app_settings, get_current_user, get_db_session, require_doctor
from app.core.config import Settings
from app.core.security import TokenPayload
from app.models import KnowledgeChunk, KnowledgeDoc
from app.schemas.rag import (
    IngestResult,
    KnowledgeDocumentResponse,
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
    response_model=IngestResult,
    status_code=status.HTTP_201_CREATED,
)
async def post_rag_document(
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
) -> IngestResult:
    """Upload PDF/DOCX/MD document -> sha256 dedup -> Parent-Child chunking & indexing (DOCTOR)."""
    filename = file.filename or "uploaded.md"
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported document format; allowed: {', '.join(ALLOWED_EXTENSIONS)}",
        )

    content_bytes = await file.read()
    if not content_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded document is empty",
        )

    parsed_tags = [t.strip() for t in wound_tags.split(",") if t.strip()]
    resolved_title = (title or filename.rsplit(".", 1)[0]).strip()

    try:
        return await ingest_document(
            session,
            filename=filename,
            content_bytes=content_bytes,
            metadata=DocumentMetadata(
                title=resolved_title,
                source_type=source_type,
                evidence_level=evidence_level,
                wound_tags=parsed_tags,
                year=year,
                doi_or_ref=doi_or_ref,
            ),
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


@router.post("/vectors/reindex", response_model=VectorReindexResult)
async def post_vector_reindex(
    _doctor: Annotated[TokenPayload, Depends(require_doctor)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    payload: VectorReindexRequest | None = None,
) -> VectorReindexResult:
    options = payload or VectorReindexRequest()
    return await reindex_missing_vectors(
        session, settings=settings, doc_id=options.doc_id, force=options.force
    )
