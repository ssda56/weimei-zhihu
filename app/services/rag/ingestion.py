"""Medical document ingestion: PDF/DOCX/MD parsing, sha256 deduplication & Parent-Child chunking."""

import hashlib
import io
import json
import re
from dataclasses import dataclass

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.models import KnowledgeChunk, KnowledgeDoc
from app.services.rag.bm25_index import get_bm25_index
from app.services.rag.schemas import IngestResult
from app.services.rag.vector_store import LocalQdrantVectorStore

logger = get_logger(__name__)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s*")
_HEADING_RE = re.compile(r"^#{1,4}\s+(.+)$")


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


def _extract_assertions(chunk_text: str) -> list[str]:
    """Extract concise verifiable factual assertions from a chunk for Layer-3 entailment checks."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(chunk_text) if len(s.strip()) >= 8]
    assertions: list[str] = []
    for sent in sentences:
        cleaned = re.sub(r"^[-*•\d.]+\s*", "", sent).strip()
        if cleaned:
            assertions.append(cleaned[:180])
        if len(assertions) >= 5:
            break
    return assertions or ([chunk_text[:180]] if chunk_text else [])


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
        select(KnowledgeDoc).where(KnowledgeDoc.file_sha256 == file_sha256)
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
        logger.info("rag_doc_deduplicated", doc_id=existing.id, sha256=file_sha256[:12])
        return IngestResult(
            doc_id=existing.id,
            title=existing.title,
            file_sha256=existing.file_sha256,
            deduplicated=True,
            parent_chunks=parent_cnt,
            child_chunks=child_cnt,
            status=existing.status,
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
        status="INDEXING",
    )
    session.add(doc)
    await session.flush()

    blocks = _split_into_parent_child(extracted)
    parent_count = 0
    child_count = 0
    child_records_for_qdrant: list[tuple[int, int, str]] = []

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
            await session.flush()
            child_count += 1
            child_records_for_qdrant.append((child_chunk.id, doc.id, c_text))

    doc.status = "INDEXED"
    await session.commit()

    # Refresh offline BM25 index
    await get_bm25_index().sync_from_db(session, force=True)

    # Optionally index into embedded Qdrant when hybrid embedding key is configured
    if active_settings.rag_hybrid_enabled:
        vector_store = LocalQdrantVectorStore(active_settings)
        await vector_store.upsert_chunks(child_records_for_qdrant, transport=transport)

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
    )
