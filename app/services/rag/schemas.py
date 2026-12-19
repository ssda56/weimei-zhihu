"""Public contracts for the independent RAG module."""

from pydantic import BaseModel, Field


class LiteratureEvidence(BaseModel):
    """Structured citation evidence returned by `retrieve_evidence()` for AI & verifier."""

    citation_id: int
    doc_id: int
    chunk_id: int
    title: str
    source_type: str
    evidence_level: str
    year: int
    section_title: str = ""
    page_ref: str = ""
    doi_or_ref: str = ""
    excerpt: str
    parent_context: str = ""
    supported_assertions: list[str] = Field(default_factory=list)
    relevance_score: float = 0.0
    retrieval_mode: str = "bm25_offline"


class IngestResult(BaseModel):
    """Document ingestion outcome."""

    doc_id: int
    title: str
    file_sha256: str
    deduplicated: bool
    parent_chunks: int
    child_chunks: int
    status: str
    vector_status: str = "NOT_CONFIGURED"


class VectorReindexResult(BaseModel):
    """Counts for documents selected for vector repair."""

    total: int = 0
    indexed: int = 0
    failed: int = 0
    skipped: int = 0
