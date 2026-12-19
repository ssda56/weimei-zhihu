"""Medical document ingestion: PDF/DOCX/MD parsing, sha256 deduplication & Parent-Child chunking."""

import hashlib
import io
import json
import re
from dataclasses import dataclass

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.models import KnowledgeChunk, KnowledgeDoc
from app.models.base import now_mysql_naive
from app.services.rag.bm25_index import get_bm25_index
from app.services.rag.schemas import IngestResult, VectorReindexResult
from app.services.rag.vector_store import LocalQdrantVectorStore

logger = get_logger(__name__)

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


@dataclass(slots=True)
class DocumentMetadata:
    """Metadata attached to an ingested medical guideline, paper, or project experiment doc."""

    title: str
    source_type: str = "GUIDELINE"  # GUIDELINE | SCI_PAPER | PROJECT_EXP | SOP
    evidence_level: str = "LEVEL_2"  # LEVEL_1A | LEVEL_2 | PRECLINICAL
    wound_tags: list[str] | None = None
    year: int = 2025
    doi_or_ref: str = ""


def extract_text_from_bytes(filename: str, content_bytes: bytes) -> str:
    """Parse PDF (`pdfplumber`), DOCX (`python-docx`), or Markdown/TXT into clean UTF-8 text."""
    lower = filename.lower()
    if lower.endswith(".pdf"):
        import pdfplumber

        pages: list[str] = []
        with pdfplumber.open(io.BytesIO(content_bytes)) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    pages.append(f"## Page {idx}\n{txt}")
        return "\n\n".join(pages)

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
        stmt = select(KnowledgeDoc.id)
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


async def reindex_document_vectors(
    session: AsyncSession,
    doc_id: int,
    *,
    settings: Settings,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Repair one indexed document without holding a transaction across embedding I/O."""
    doc = await session.get(KnowledgeDoc, doc_id, populate_existing=True)
    if doc is None or doc.status != "INDEXED":
        raise ValueError("Document is not indexed")
    if not settings.rag_hybrid_enabled or (not force and doc.vector_status == "INDEXED"):
        return doc.vector_status

    rows = await session.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.content)
        .where(KnowledgeChunk.doc_id == doc_id, KnowledgeChunk.chunk_role == "CHILD")
        .order_by(KnowledgeChunk.id)
    )
    records = [(cid, doc_id, content) for cid, content in rows]
    doc.vector_status = "PENDING"
    doc.vector_error = ""
    doc.vector_indexed_at = None
    await session.commit()

    error = ""
    try:
        store = LocalQdrantVectorStore(settings)
        if not records:
            error = "没有可建立向量索引的子分块"
        elif not await store.upsert_chunks(records, transport=transport):
            error = store.last_error or "向量生成或写入失败"
    except Exception as exc:
        # Do not expose upstream URLs, credentials or document content.
        error = f"向量索引异常（{type(exc).__name__}）"
    doc.vector_status = "FAILED" if error else "INDEXED"
    doc.vector_error = error[:500]
    doc.vector_indexed_at = None if error else now_mysql_naive()
    await session.commit()
    return doc.vector_status


async def reindex_missing_vectors(
    session: AsyncSession,
    *,
    settings: Settings,
    doc_id: int | None = None,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> VectorReindexResult:
    stmt = select(KnowledgeDoc.id).where(KnowledgeDoc.status == "INDEXED")
    if doc_id is not None:
        stmt = stmt.where(KnowledgeDoc.id == doc_id)
    if not force:
        stmt = stmt.where(KnowledgeDoc.vector_status != "INDEXED")
    ids = (await session.scalars(stmt.order_by(KnowledgeDoc.id))).all()
    result = VectorReindexResult(total=len(ids))
    if not settings.rag_hybrid_enabled:
        result.skipped = len(ids)
        return result
    for target in ids:
        state = await reindex_document_vectors(
            session, target, settings=settings, force=force, transport=transport
        )
        if state == "INDEXED":
            result.indexed += 1
        else:
            result.failed += 1
    return result


async def ingest_document(
    session: AsyncSession,
    *,
    filename: str,
    content_bytes: bytes,
    metadata: DocumentMetadata,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> IngestResult:
    """Ingest PDF/DOCX/MD document with sha256 deduplication and Parent-Child chunking."""
    active_settings = settings or get_settings()
    file_sha256 = hashlib.sha256(content_bytes).hexdigest()

    existing = await session.scalar(
        select(KnowledgeDoc)
        .where(KnowledgeDoc.file_sha256 == file_sha256)
        .execution_options(populate_existing=True)
    )
    if existing is not None:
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
        if (
            active_settings.rag_hybrid_enabled
            and existing.status == "INDEXED"
            and existing.vector_status != "INDEXED"
        ):
            await reindex_document_vectors(
                session, existing.id, settings=active_settings, transport=transport
            )
        logger.info("rag_doc_deduplicated", doc_id=existing.id, sha256=file_sha256[:12])
        return IngestResult(
            doc_id=existing.id,
            title=existing.title,
            file_sha256=existing.file_sha256,
            deduplicated=True,
            parent_chunks=parent_cnt,
            child_chunks=child_cnt,
            status=existing.status,
            vector_status=existing.vector_status,
        )

    extracted = extract_text_from_bytes(filename, content_bytes)
    if not extracted:
        raise ValueError("Document contains no extractable text")

    doc = KnowledgeDoc(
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
    await session.flush()

    blocks = _split_into_parent_child(extracted)
    parent_count = 0
    child_count = 0

    for sec_title, page_ref, parent_text, child_texts in blocks:
        parent_chunk = KnowledgeChunk(
            doc_id=doc.id,
            parent_chunk_id=None,
            chunk_role="PARENT",
            section_title=sec_title,
            page_ref=page_ref,
            content=parent_text,
            supported_assertions_json=json.dumps(
                _extract_assertions(parent_text), ensure_ascii=False
            ),
            token_count=len(parent_text),
        )
        session.add(parent_chunk)
        await session.flush()
        parent_count += 1

        for c_text in child_texts:
            child_chunk = KnowledgeChunk(
                doc_id=doc.id,
                parent_chunk_id=parent_chunk.id,
                chunk_role="CHILD",
                section_title=sec_title,
                page_ref=page_ref,
                content=c_text,
                supported_assertions_json=json.dumps(
                    _extract_assertions(c_text), ensure_ascii=False
                ),
                token_count=len(c_text),
            )
            session.add(child_chunk)
            child_count += 1

    doc.status = "INDEXED"
    doc.vector_status = "PENDING" if active_settings.rag_hybrid_enabled else "NOT_CONFIGURED"
    await session.commit()

    # Refresh offline BM25 index
    await get_bm25_index(active_settings).sync_from_db(session)

    # Optionally index into embedded Qdrant when hybrid embedding key is configured
    if active_settings.rag_hybrid_enabled:
        await reindex_document_vectors(
            session, doc.id, settings=active_settings, transport=transport
        )

    logger.info(
        "rag_doc_ingested",
        doc_id=doc.id,
        title=doc.title,
        parent_chunks=parent_count,
        child_chunks=child_count,
    )
    return IngestResult(
        doc_id=doc.id,
        title=doc.title,
        file_sha256=doc.file_sha256,
        deduplicated=False,
        parent_chunks=parent_count,
        child_chunks=child_count,
        status=doc.status,
        vector_status=doc.vector_status,
    )
