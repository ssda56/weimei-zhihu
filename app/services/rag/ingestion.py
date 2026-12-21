"""Medical document ingestion: PDF/DOCX/MD parsing, sha256 deduplication & Parent-Child chunking."""

import asyncio
import hashlib
import io
import json
import re
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx
from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import TokenPayload
from app.models import KnowledgeChunk, KnowledgeDoc
from app.models.base import now_mysql_naive
from app.services.rag.bm25_index import get_bm25_index
from app.services.rag.operations import _lock, audit, cancel, child_ids, clean_audit, vector_task
from app.services.rag.pdf_extractor import extract_pdf_text
from app.services.rag.schemas import IngestResult, RagProgress, VectorReindexResult
from app.services.rag.vector_store import get_vector_store
from app.services.rag.workers import run_blocking

logger = get_logger(__name__)

CONTENT_SCOPE_RANK: dict[str, int] = {
    "METADATA_ONLY": 0,
    "ABSTRACT_ONLY": 1,
    "FULL_TEXT": 2,
}


def content_scope_rank(scope: str | None) -> int:
    """Return the strict METADATA_ONLY < ABSTRACT_ONLY < FULL_TEXT level, or -1."""
    return CONTENT_SCOPE_RANK.get(scope or "", -1)


def can_upgrade_content(existing_scope: str | None, target_scope: str | None) -> bool:
    """A content upgrade is allowed only when the target level is strictly higher."""
    if target_scope not in CONTENT_SCOPE_RANK:
        return False
    return content_scope_rank(target_scope) > content_scope_rank(existing_scope)


_HEADING_RE = re.compile(r"^#{1,4}\s+(.+)$")
_SENTENCE_BREAK_CANDIDATE_RE = re.compile(r"[。！？!?]|\.")
_ABBREV_BEFORE_DOT_RE = re.compile(
    r"(?:^|[\s(\[（【,;:，、；：])"
    r"(?:e\.g|i\.e|et\s+al|fig|tab|eq|ref|dr|prof|mr|mrs|ms|vs|no|vol|ch|sec|st|etc|approx|ca|p)$",
    re.IGNORECASE,
)
_ORDERED_LIST_NUM_ONLY_RE = re.compile(r"^\s*\d+$")
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+\s+|\d+[.)]\s+|\d+、\s*|\(\d+\)\s+|（\d+）\s*)")
_CLOSING_PUNCT_CHARS = frozenset({'"', "'", "”", "’", "）", ")", "]", "】", "》"})


def normalize_doi(raw: str | None) -> str | None:
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", (raw or "").strip().lower())
    return value if len(value) <= 128 and re.fullmatch(r"10\.[0-9]{4,9}/\S+", value) else None


@dataclass(slots=True)
class DocumentMetadata:
    """Metadata attached to an ingested medical guideline, paper, or project experiment doc."""

    title: str
    source_type: str = "GUIDELINE"  # GUIDELINE | SCI_PAPER | PROJECT_EXP | SOP
    evidence_level: str = "LEVEL_2"  # LEVEL_1A | LEVEL_2 | PRECLINICAL
    wound_tags: list[str] | None = None
    year: int = 2025
    doi_or_ref: str = ""
    source_origin: str = "LOCAL_UPLOAD"
    external_id: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    doi_normalized: str | None = None
    content_scope: str = "FULL_TEXT"
    import_batch_id: str | None = None
    authors: list[str] | None = None
    journal: str = ""
    publication_types: list[str] | None = None
    mesh_terms: list[str] | None = None
    fulltext_license: str = ""
    title_zh: str = ""
    collection_name: str = ""

    fulltext_source_channel: str = ""
    fulltext_source_url: str = ""

    def card(self) -> bytes:
        fields = [
            "仅元数据",
            self.title,
            ", ".join(self.authors or []),
            self.journal,
            str(self.year),
            self.pmid,
            self.pmcid,
            self.doi_normalized or self.doi_or_ref,
            ", ".join(self.mesh_terms or []),
        ]
        return " | ".join(x for x in fields if x).encode()

    def __post_init__(self) -> None:
        self.doi_normalized = normalize_doi(self.doi_normalized or self.doi_or_ref)
        self.pmid = (self.pmid or "").strip() or None
        self.pmcid = (self.pmcid or "").strip().upper() or None
        self.external_id = (self.external_id or "").strip() or None


_EXTRACT_SETTINGS: ContextVar[Settings | None] = ContextVar(
    "rag_pdf_extraction_settings", default=None
)


def extract_text_from_bytes(filename: str, content_bytes: bytes) -> str:
    """Parse PDF via the shared isolated worker, or DOCX/Markdown/TXT into UTF-8 text."""
    lower = filename.lower()
    if lower.endswith(".pdf"):
        settings = _EXTRACT_SETTINGS.get() or get_settings()
        return extract_pdf_text(
            content_bytes,
            max_pages=settings.fulltext_max_pdf_pages,
            max_chars=settings.rag_pdf_max_chars,
            timeout=settings.rag_pdf_parse_timeout_seconds,
            paged=True,
        )

    if lower.endswith(".docx"):
        from docx import Document

        doc = Document(io.BytesIO(content_bytes))
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paragraphs)

    return content_bytes.decode("utf-8", errors="replace").strip()


def split_medical_sentences(text: str) -> list[str]:
    """Split medical/bilingual text into sentences while protecting decimals, units & abbrevs."""
    if not text or not text.strip():
        return []

    sentences: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        seg_start = 0
        line_len = len(line)
        for match in _SENTENCE_BREAK_CANDIDATE_RE.finditer(line):
            idx = match.start()
            if idx < seg_start:
                continue
            ch = match.group(0)
            if ch == ".":
                prev_ch = line[idx - 1] if idx > 0 else ""
                next_ch = line[idx + 1] if idx + 1 < line_len else ""
                # Protect decimal points (86.3%, 22.2 mmol/L), version/page numbers (v1.0, P.1)
                if next_ch.isdigit():
                    continue
                if prev_ch.isdigit() and next_ch.isdigit():
                    continue
                # Protect dots inside tokens/abbreviations not followed by whitespace/closing/EOF
                if next_ch and not next_ch.isspace() and next_ch not in _CLOSING_PUNCT_CHARS:
                    continue
                prefix = line[seg_start:idx]
                # Protect ordered list markers at segment start (e.g., "1. 4% LACS ...")
                if _ORDERED_LIST_NUM_ONLY_RE.fullmatch(prefix):
                    continue
                # Protect standard medical/academic abbreviations (Fig., Dr., et al., vs., e.g., P.)
                if _ABBREV_BEFORE_DOT_RE.search(prefix):
                    continue

            end_idx = idx + 1
            while end_idx < line_len and line[end_idx] in _CLOSING_PUNCT_CHARS:
                end_idx += 1

            piece = line[seg_start:end_idx].strip()
            if piece:
                sentences.append(piece)
            seg_start = end_idx
            while seg_start < line_len and line[seg_start].isspace():
                seg_start += 1

        if seg_start < line_len:
            tail = line[seg_start:].strip()
            if tail:
                sentences.append(tail)

    return sentences


def _strip_list_prefix(sentence: str) -> str:
    """Strip genuine Markdown/numbered list prefixes without eating leading medical figures."""
    return _LIST_PREFIX_RE.sub("", sentence).strip()


def _extract_assertions(chunk_text: str) -> list[str]:
    """Extract concise verifiable factual assertions from a chunk for Layer-3 entailment checks."""
    sentences = [s for s in split_medical_sentences(chunk_text) if len(s) >= 8]
    assertions: list[str] = []
    for sent in sentences:
        cleaned = _strip_list_prefix(sent)
        if len(cleaned) >= 8:
            assertions.append(cleaned[:180])
        if len(assertions) >= 5:
            break
    return assertions or ([_strip_list_prefix(chunk_text)[:180]] if chunk_text.strip() else [])


CURRENT_ASSERTIONS_VERSION = 2


async def rebuild_knowledge_assertions(
    session: AsyncSession, *, only_outdated: bool = False
) -> int:
    """Checkpoint completed documents and bound chunk memory even for large papers."""
    last_doc = updated = 0
    while True:
        # A repaired batch leaves the version range, so the next range scan
        # starts at the first remaining stale id without OFFSET or skipped rows.
        stmt = select(KnowledgeDoc.id).where(KnowledgeDoc.content_scope != "METADATA_ONLY")
        if only_outdated:
            stmt = stmt.where(
                KnowledgeDoc.assertions_version < CURRENT_ASSERTIONS_VERSION
            ).order_by(KnowledgeDoc.assertions_version, KnowledgeDoc.id)
        else:
            stmt = stmt.where(KnowledgeDoc.id > last_doc).order_by(KnowledgeDoc.id)
        ids = list(await session.scalars(stmt.limit(25)))
        if not ids:
            break
        last_doc = ids[-1]
        last_chunk = 0
        while True:
            chunks = (
                await session.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.doc_id.in_(ids), KnowledgeChunk.id > last_chunk)
                    .order_by(KnowledgeChunk.id)
                    .limit(256)
                )
            ).all()
            if not chunks:
                break
            for chunk in chunks:
                rebuilt = json.dumps(_extract_assertions(chunk.content), ensure_ascii=False)
                if chunk.supported_assertions_json != rebuilt:
                    chunk.supported_assertions_json = rebuilt
                    updated += 1
            last_chunk = chunks[-1].id
            await session.flush()
        await session.execute(
            update(KnowledgeDoc)
            .where(
                KnowledgeDoc.id.in_(ids),
                KnowledgeDoc.assertions_version < CURRENT_ASSERTIONS_VERSION,
            )
            .values(assertions_version=CURRENT_ASSERTIONS_VERSION)
        )
        await session.commit()
    if updated:
        await get_bm25_index().sync_from_db(session)
        logger.info("rag_assertions_rebuilt", updated_chunks=updated)
    return updated


def _split_into_parent_child(
    text: str,
    *,
    parent_max_chars: int = 900,
    child_max_chars: int = 300,
    child_overlap: int = 40,
) -> list[tuple[str, str, str, list[str]]]:
    """Split text into `(section_title, page_ref, parent_content, child_contents[])` blocks."""
    lines = text.splitlines()
    sections: list[tuple[str, str, list[str]]] = []
    current_title = "正文"
    current_page = "P.1"
    current_buf: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            if current_buf:
                sections.append((current_title, current_page, current_buf))
                current_buf = []
            title_text = heading_match.group(1).strip()
            if title_text.lower().startswith("page "):
                current_page = f"P.{title_text.split()[-1]}"
            else:
                current_title = title_text[:140]
        else:
            current_buf.append(stripped)

    if current_buf:
        sections.append((current_title, current_page, current_buf))

    if not sections and text.strip():
        sections = [("正文", "P.1", [text.strip()])]

    blocks: list[tuple[str, str, str, list[str]]] = []
    for sec_title, page_ref, paras in sections:
        joined = "\n".join(paras)
        # Split into parent windows
        parents: list[str] = []
        start = 0
        while start < len(joined):
            end = min(len(joined), start + parent_max_chars)
            parents.append(joined[start:end].strip())
            if end >= len(joined):
                break
            start = end

        for p_text in parents:
            if not p_text:
                continue
            children: list[str] = []
            c_start = 0
            while c_start < len(p_text):
                c_end = min(len(p_text), c_start + child_max_chars)
                segment = p_text[c_start:c_end].strip()
                if segment:
                    children.append(segment)
                if c_end >= len(p_text):
                    break
                c_start = max(c_start + 1, c_end - child_overlap)
            blocks.append((sec_title, page_ref, p_text, children or [p_text]))

    return blocks


def _prepare(text: str, card: bool = False) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    def row(section: str, page: str, body: str, role: str) -> dict[str, Any]:
        return dict(
            section_title=section,
            page_ref=page,
            content=body,
            chunk_role=role,
            supported_assertions_json=json.dumps(
                [] if card else _extract_assertions(body), ensure_ascii=False
            ),
            token_count=len(body),
        )

    if card:
        return [(row("仅元数据", "", text, "PARENT"), [row("仅元数据", "", text, "CHILD")])]
    return [
        (
            row(section, page, parent, "PARENT"),
            [row(section, page, child, "CHILD") for child in children],
        )
        for section, page, parent, children in _split_into_parent_child(text)
    ]


async def _insert_chunks(
    session: AsyncSession, doc_id: int, blocks: list[tuple[dict[str, Any], list[dict[str, Any]]]]
) -> int:
    # ORM flush of generated primary keys can emit one INSERT per parent even
    # with add_all. Use executemany and read back only this new document's ids.
    statement = insert(KnowledgeChunk)
    parents = [dict(parent, doc_id=doc_id) for parent, _ in blocks]
    for i in range(0, len(parents), 500):
        await session.execute(statement, parents[i : i + 500])
    ids = await session.scalars(
        select(KnowledgeChunk.id)
        .where(KnowledgeChunk.doc_id == doc_id, KnowledgeChunk.chunk_role == "PARENT")
        .order_by(KnowledgeChunk.id)
    )
    batch = []
    count = 0
    for parent_id, (_, children) in zip(ids, blocks, strict=True):
        for child in children:
            batch.append(dict(child, doc_id=doc_id, parent_chunk_id=parent_id))
            count += 1
            if len(batch) == 500:
                await session.execute(statement, batch)
                batch = []
    if batch:
        await session.execute(statement, batch)
    return count


async def document_progress(
    session: AsyncSession, doc_id: int, settings: Settings
) -> RagProgress | None:
    doc = await session.get(KnowledgeDoc, doc_id, populate_existing=True)
    if not doc:
        return None
    ids = list(
        await session.scalars(
            select(KnowledgeChunk.id).where(
                KnowledgeChunk.doc_id == doc_id, KnowledgeChunk.chunk_role == "CHILD"
            )
        )
    )
    state = doc.vector_status
    result = RagProgress(
        doc_id=doc_id, status=doc.status, vector_status=state, total_chunks=len(ids)
    )
    error = doc.vector_error
    await session.commit()
    if result.status == "FAILED" or state == "FAILED":
        result.stage = "FAILED"
        result.error = "索引构建失败，可重新提交"
    elif result.status != "INDEXED":
        result.stage = "INDEXING_BM25"
    elif state == "PENDING":
        result.stage = "EMBEDDING"
    else:
        result.stage = "COMPLETED"
        result.processed_chunks = len(ids)
    if state in {"PENDING", "FAILED"}:
        saved = re.search(r"(\d+)/(\d+)", error)
        if saved:
            result.processed_chunks = min(int(saved[1]), len(ids))
        if settings.rag_hybrid_enabled:
            try:
                result.processed_chunks = len(
                    await get_vector_store(settings).get_existing_chunk_ids(ids)
                )
            except Exception:
                logger.warning("rag_progress_using_last_checkpoint", doc_id=doc_id)
    return result


@lru_cache(maxsize=8)
def _repair_slots(loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
    return asyncio.Semaphore(2)


async def reindex_document_vectors(
    session: AsyncSession,
    doc_id: int,
    *,
    settings: Settings,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    progress: RagProgress | None = None,
) -> str:
    """Return the connection before waiting on Qdrant or the embedding provider."""
    async with vector_task(doc_id) as token, _repair_slots(asyncio.get_running_loop()):
        if token.is_set():
            return "SKIPPED"
        doc = await session.get(KnowledgeDoc, doc_id, populate_existing=True, with_for_update=True)
        if doc is None or doc.is_deleted:
            await session.commit()
            return "SKIPPED"
        if doc.status != "INDEXED":
            raise ValueError("Document is not indexed")
        if not settings.rag_hybrid_enabled or (not force and doc.vector_status == "INDEXED"):
            await session.commit()
            return doc.vector_status
        rows = await session.execute(
            select(KnowledgeChunk.id, KnowledgeChunk.content)
            .where(KnowledgeChunk.doc_id == doc_id, KnowledgeChunk.chunk_role == "CHILD")
            .order_by(KnowledgeChunk.id)
        )
        records = [(cid, doc_id, body) for cid, body in rows]
        doc.vector_status = "PENDING"
        doc.vector_error = ""
        doc.vector_indexed_at = None
        await session.commit()
        digest = doc.file_sha256
        job = progress or RagProgress()
        job.doc_id = doc_id
        job.status = "INDEXED"
        job.stage = "EMBEDDING"
        job.vector_status = "PENDING"
        job.total_chunks = len(records)
        job.processed_chunks = 0

        def checkpoint(done: int) -> None:
            job.processed_chunks = done

        error = ""
        try:
            store = get_vector_store(settings)
            if not await store.upsert_chunks(
                records,
                title_zh=doc.title_zh,
                force=force,
                transport=transport,
                progress=checkpoint,
                cancelled=token.is_set,
            ):
                error = store.last_error or "向量生成失败"
        except Exception as exc:
            error = f"向量索引异常（{type(exc).__name__}）"
        current = await session.scalar(
            select(KnowledgeDoc)
            .where(KnowledgeDoc.id == doc_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if token.is_set() or current is None or current.is_deleted or current.file_sha256 != digest:
            await session.commit()
            await get_vector_store(settings).delete_document_vectors(
                doc_id, [cid for cid, _, _ in records]
            )
            return "SKIPPED"
        doc.vector_status = "FAILED" if error else "INDEXED"
        doc.vector_error = f"{job.processed_chunks}/{len(records)} {error}"[:500] if error else ""
        doc.vector_indexed_at = None if error else now_mysql_naive()
        job.vector_status = doc.vector_status
        job.error = doc.vector_error
        await session.commit()
        return doc.vector_status


async def reindex_missing_vectors(
    session: AsyncSession,
    *,
    settings: Settings,
    doc_id: int | None = None,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    progress: RagProgress | None = None,
) -> VectorReindexResult:
    stmt = select(KnowledgeDoc.id).where(
        KnowledgeDoc.status == "INDEXED", KnowledgeDoc.is_deleted.is_(False)
    )
    if doc_id is not None:
        stmt = stmt.where(KnowledgeDoc.id == doc_id)
    if not force:
        stmt = stmt.where(KnowledgeDoc.vector_status != "INDEXED")
    ids = (await session.scalars(stmt.order_by(KnowledgeDoc.id))).all()
    if progress and len(ids) > 1:
        progress._batch_total = await session.scalar(
            select(func.count(KnowledgeChunk.id)).where(
                KnowledgeChunk.doc_id.in_(stmt), KnowledgeChunk.chunk_role == "CHILD"
            )
        )
    await session.commit()
    result = VectorReindexResult(total=len(ids))
    if not settings.rag_hybrid_enabled:
        result.skipped = len(ids)
        return result
    for target in ids:
        if progress and progress._batch_total is not None:
            progress._completed_chunks += progress.processed_chunks
            progress.processed_chunks = 0
        state = await reindex_document_vectors(
            session, target, settings=settings, force=force, transport=transport, progress=progress
        )
        if state == "SKIPPED":
            result.skipped += 1
        elif state == "INDEXED":
            result.indexed += 1
        else:
            result.failed += 1
    if progress and result.failed and not progress.error:
        progress.error = f"{result.failed} 篇文献向量补建失败"
    return result


async def ingest_document(
    session: AsyncSession,
    *,
    filename: str,
    content_bytes: bytes,
    metadata: DocumentMetadata,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    progress: RagProgress | None = None,
    allow_content_upgrade: bool = True,
    defer_bm25_sync: bool = False,
    defer_vector_index: bool = False,
    original_sha256: str | None = None,
    operator: TokenPayload | None = None,
) -> IngestResult:
    """Match by digest or academic identity before parsing or replacing chunks."""
    active_settings = settings or get_settings()
    job = progress or RagProgress()
    job.stage = "PARSING"
    if metadata.content_scope == "METADATA_ONLY":
        content_bytes = metadata.card()
        filename = "metadata.txt"
    file_sha256 = original_sha256 or await run_blocking(
        lambda: hashlib.sha256(content_bytes).hexdigest()
    )

    d = KnowledgeDoc
    keys = [
        ("sha256", file_sha256, d.file_sha256 == file_sha256),
        ("pmid", metadata.pmid, d.pmid == metadata.pmid),
        (
            "external_id",
            metadata.external_id,
            and_(d.source_origin == metadata.source_origin, d.external_id == metadata.external_id),
        ),
        ("pmcid", metadata.pmcid, d.pmcid == metadata.pmcid),
        ("doi", metadata.doi_normalized, d.doi_normalized == metadata.doi_normalized),
    ]
    async with AsyncExitStack() as stack:
        for key in sorted(f"{name}:{value.casefold()}" for name, value, _ in keys if value):
            await stack.enter_async_context(_lock(key))
        existing = None
        matched_by = ""
        for name, value, predicate in keys:
            if value:
                existing = await session.scalar(
                    select(d)
                    .where(predicate)
                    .order_by(d.id)
                    .limit(1)
                    .execution_options(populate_existing=True)
                )
                if existing:
                    matched_by = name
                    break
        return await _ingest(
            session,
            filename,
            content_bytes,
            metadata,
            active_settings,
            transport,
            job,
            file_sha256,
            existing,
            matched_by,
            allow_content_upgrade,
            defer_bm25_sync,
            defer_vector_index,
            operator,
        )


async def _ingest(
    session: AsyncSession,
    filename: str,
    content_bytes: bytes,
    metadata: DocumentMetadata,
    active_settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    job: RagProgress,
    file_sha256: str,
    existing: KnowledgeDoc | None,
    matched_by: str,
    allow_content_upgrade: bool,
    defer_bm25_sync: bool,
    defer_vector_index: bool,
    operator: TokenPayload | None,
) -> IngestResult:
    original_scope = existing.content_scope if existing is not None else None
    upgradable = bool(
        existing is not None
        and not existing.is_deleted
        and can_upgrade_content(existing.content_scope, metadata.content_scope)
    )
    upgrade = upgradable and allow_content_upgrade
    if existing is not None and not upgrade:
        if not existing.is_deleted:
            existing.pmcid = existing.pmcid or metadata.pmcid
            existing.doi_normalized = existing.doi_normalized or metadata.doi_normalized
        parent_cnt = int(
            (
                await session.scalar(
                    select(func.count(KnowledgeChunk.id)).where(
                        KnowledgeChunk.doc_id == existing.id,
                        KnowledgeChunk.chunk_role == "PARENT",
                    )
                )
            )
            or 0
        )
        child_cnt = int(
            (
                await session.scalar(
                    select(func.count(KnowledgeChunk.id)).where(
                        KnowledgeChunk.doc_id == existing.id,
                        KnowledgeChunk.chunk_role == "CHILD",
                    )
                )
            )
            or 0
        )
        job.doc_id = existing.id
        job.total_chunks = child_cnt
        job.processed_chunks = child_cnt
        await session.commit()
        if (
            active_settings.rag_hybrid_enabled
            and not defer_vector_index
            and not existing.is_deleted
            and existing.status == "INDEXED"
            and existing.vector_status != "INDEXED"
        ):
            await reindex_document_vectors(
                session, existing.id, settings=active_settings, transport=transport, progress=job
            )
        logger.info("rag_doc_deduplicated", doc_id=existing.id, sha256=file_sha256[:12])
        return IngestResult(
            doc_id=existing.id,
            title=existing.title,
            file_sha256=existing.file_sha256,
            deduplicated=True,
            in_trash=existing.is_deleted,
            upgradable=upgradable,
            existing_content_scope=original_scope,
            matched_by=matched_by,
            content_scope=existing.content_scope,
            message="该文献已存在于回收站，可直接恢复" if existing.is_deleted else "",
            parent_chunks=parent_cnt,
            child_chunks=child_cnt,
            status=existing.status,
            vector_status=existing.vector_status,
        )

    await session.commit()
    token = _EXTRACT_SETTINGS.set(active_settings)
    try:
        extracted = await run_blocking(extract_text_from_bytes, filename, content_bytes)
    finally:
        _EXTRACT_SETTINGS.reset(token)
    if not extracted:
        raise ValueError("Document contains no extractable text")

    job.stage = "CHUNKING"
    blocks = await run_blocking(_prepare, extracted, metadata.content_scope == "METADATA_ONLY")
    if not blocks:
        raise ValueError("Document contains no extractable text")
    async with AsyncExitStack() as stack:
        log = None
        if existing is not None:
            target = existing.id
            cancel(target)
            await stack.enter_async_context(_lock(f"doc:{target}"))
            await stack.enter_async_context(session.begin())
            current = await session.scalar(
                select(KnowledgeDoc)
                .where(KnowledgeDoc.id == target)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                current is None
                or current.is_deleted
                or not can_upgrade_content(current.content_scope, metadata.content_scope)
            ):
                raise ValueError("文献状态已变更，请重新提交")
            doc = current
            log = audit(
                doc, "CONTENT_UPGRADE", operator, await child_ids(session, target), matched_by
            )
            session.add(log)
            await session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == target))
            doc.content_scope = metadata.content_scope
            doc.file_sha256 = file_sha256
            doc.pmcid = doc.pmcid or metadata.pmcid
            doc.doi_normalized = doc.doi_normalized or metadata.doi_normalized
            doc.title = doc.title or metadata.title.strip()
            doc.pmid = doc.pmid or metadata.pmid
            doc.import_batch_id = metadata.import_batch_id or doc.import_batch_id
            # Manual curation owns these fields on upgrade. Fill them only when blank.
            doc.source_type = doc.source_type or metadata.source_type.upper()
            doc.evidence_level = doc.evidence_level or metadata.evidence_level.upper()
            if (not doc.wound_tags_json or doc.wound_tags_json == "[]") and metadata.wound_tags:
                doc.wound_tags_json = json.dumps(metadata.wound_tags, ensure_ascii=False)
            doc.assertions_version = CURRENT_ASSERTIONS_VERSION
            doc.vector_error = ""
            doc.vector_indexed_at = None
        else:
            doc = KnowledgeDoc(
                pmid=metadata.pmid,
                pmcid=metadata.pmcid,
                source_origin=metadata.source_origin,
                external_id=metadata.external_id,
                doi_normalized=metadata.doi_normalized,
                content_scope=metadata.content_scope,
                import_batch_id=metadata.import_batch_id,
                file_sha256=file_sha256,
                title=metadata.title.strip(),
                source_type=metadata.source_type.upper(),
                evidence_level=metadata.evidence_level.upper(),
                wound_tags_json=json.dumps(metadata.wound_tags or [], ensure_ascii=False),
                year=metadata.year,
                doi_or_ref=metadata.doi_or_ref.strip(),
                assertions_version=CURRENT_ASSERTIONS_VERSION,
                status="INDEXING",
            )
            session.add(doc)
        doc.title_zh = doc.title_zh or metadata.title_zh[:512]
        doc.collection_name = doc.collection_name or metadata.collection_name[:128]
        if metadata.authors is not None and (
            existing is None or not doc.authors_json or doc.authors_json == "[]"
        ):
            doc.authors_json = json.dumps(metadata.authors, ensure_ascii=False)
        if metadata.mesh_terms is not None:
            doc.mesh_terms_json = json.dumps(metadata.mesh_terms, ensure_ascii=False)
        if metadata.publication_types is not None:
            doc.publication_types_json = json.dumps(metadata.publication_types, ensure_ascii=False)
        doc.journal = doc.journal or metadata.journal[:256] or ""
        doc.fulltext_source_channel = metadata.fulltext_source_channel
        doc.fulltext_source_url = metadata.fulltext_source_url
        doc.fulltext_license = metadata.fulltext_license[:128]
        if existing is None:
            await session.flush()

        parent_count = len(blocks)
        child_count = await _insert_chunks(session, doc.id, blocks)
        del blocks, extracted
        job.total_chunks = child_count
        doc.status = "INDEXED"
        doc.vector_status = "PENDING" if active_settings.rag_hybrid_enabled else "NOT_CONFIGURED"
        if existing is None:
            await session.commit()

    # Refresh offline BM25 index
    job.doc_id = doc.id
    job.stage = "INDEXING_BM25"
    job.status = doc.status
    job.vector_status = doc.vector_status
    if not defer_bm25_sync:
        await get_bm25_index(active_settings).sync_from_db(session, release_reads=True)
    job.processed_chunks = child_count

    if log:
        await clean_audit(session, active_settings, log)
    # Optionally index into embedded Qdrant when hybrid embedding key is configured
    if active_settings.rag_hybrid_enabled and not defer_vector_index:
        await reindex_document_vectors(
            session, doc.id, settings=active_settings, transport=transport, progress=job
        )

    logger.info(
        "rag_doc_ingested",
        doc_id=doc.id,
        parent_chunks=parent_count,
        child_chunks=child_count,
    )
    return IngestResult(
        doc_id=doc.id,
        title=doc.title,
        file_sha256=doc.file_sha256,
        deduplicated=False,
        upgraded=upgrade,
        upgradable=upgradable,
        existing_content_scope=original_scope,
        matched_by=matched_by,
        content_scope=doc.content_scope,
        parent_chunks=parent_count,
        child_chunks=child_count,
        status=doc.status,
        vector_status=doc.vector_status,
    )
