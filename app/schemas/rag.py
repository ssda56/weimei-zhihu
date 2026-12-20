"""Pydantic v2 API schemas for the independent medical RAG routes."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.services.rag.schemas import (
    BatchDeleteFailure,
    BatchDeleteRequest,
    BatchDeleteResponse,
    DocumentLifecycleResponse,
    ImportMode,
    IngestResult,
    LiteratureEvidence,
    PubMedFulltextCheck,
    PubMedImportItem,
    PubMedJob,
    PubMedResults,
    PubMedSearch,
    PubMedTranslation,
    PubMedVerifyFulltextRequest,
    PubMedVerifyFulltextResponse,
    PubMedVerifyItem,
    RagProgress,
    RetrievalResult,
    VectorCleanupResult,
    VectorReindexResult,
)


class KnowledgeDocumentResponse(BaseModel):
    """Serialized knowledge base document metadata."""

    journal: str = ""
    authors: list[str] = Field(default_factory=list)
    publication_types: list[str] = Field(default_factory=list)
    pubmed_url: str | None = None
    pmc_url: str | None = None
    doi_url: str | None = None
    mesh_terms: list[str] = Field(default_factory=list)
    fulltext_license: str = ""
    fulltext_source_channel: str = ""
    fulltext_source_url: str = ""
    is_deleted: bool = False
    deleted_at: datetime | None = None
    deleted_by_name: str = ""
    vector_cleanup_pending: bool = False
    source_origin: str = "LOCAL_UPLOAD"
    external_id: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    doi_normalized: str | None = None
    content_scope: str = "FULL_TEXT"
    import_batch_id: str | None = None
    id: int
    file_sha256: str
    title: str
    title_zh: str = ""
    collection_name: str = ""
    source_type: str
    evidence_level: str
    wound_tags: list[str] = Field(default_factory=list)
    year: int
    doi_or_ref: str
    chunk_count: int = 0
    status: str
    created_at: datetime
    vector_status: str = "NOT_CONFIGURED"


class VectorReindexRequest(BaseModel):
    doc_id: int | None = Field(default=None, ge=1)
    force: bool = False
    async_mode: bool = False


class RagSearchRequest(BaseModel):
    """Debug/standalone RAG retrieval request (DOCTOR only)."""

    query: str = Field(min_length=1, max_length=500)
    wound_type: str | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    mode: Literal["HYBRID", "BM25_ONLY"] | None = None


class RagSearchResponse(RetrievalResult):
    """Structured RAG search result with retrieval mode and latency."""

    latency_ms: int


__all__ = [
    "PubMedTranslation",
    "PubMedVerifyItem",
    "PubMedFulltextCheck",
    "PubMedVerifyFulltextRequest",
    "PubMedVerifyFulltextResponse",
    "PubMedJob",
    "PubMedResults",
    "PubMedSearch",
    "PubMedImportItem",
    "PubMedImportRequest",
    "PubMedQueryRequest",
    "BatchDeleteRequest",
    "BatchDeleteFailure",
    "BatchDeleteResponse",
    "DocumentLifecycleResponse",
    "VectorCleanupResult",
    "KnowledgeDocumentPageResponse",
    "IngestResult",
    "KnowledgeDocumentResponse",
    "LiteratureEvidence",
    "RagProgress",
    "RagSearchRequest",
    "RagSearchResponse",
    "VectorReindexRequest",
    "VectorReindexResult",
]


class KnowledgeDocumentPageResponse(BaseModel):
    items: list[KnowledgeDocumentResponse]
    total: int
    page: int
    page_size: int
    active_count: int
    trash_count: int


class PubMedQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    use_ai: bool = False


class PubMedImportRequest(BaseModel):
    import_mode: ImportMode = "PREFER_FULLTEXT"
    items: list[PubMedImportItem] = Field(min_length=1, max_length=50)
    async_mode: bool = True
