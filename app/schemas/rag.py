"""Shared RAG contracts and Pydantic v2 schemas for the medical RAG routes."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, PrivateAttr, computed_field


class LiteratureEvidence(BaseModel):
    """Structured citation evidence returned by `retrieve_evidence()` for AI & verifier."""

    source_origin: str = "LOCAL_UPLOAD"
    pmid: str | None = None
    pmcid: str | None = None
    doi_normalized: str | None = None
    content_scope: str = "FULL_TEXT"
    journal: str = ""
    authors: list[str] = Field(default_factory=list)
    publication_types: list[str] = Field(default_factory=list)
    pubmed_url: str | None = None
    pmc_url: str | None = None
    doi_url: str | None = None
    source_removed: bool = False
    source_status_label: str | None = None
    citation_id: int
    doc_id: int
    chunk_id: int
    title: str
    title_zh: str = ""
    collection_name: str = ""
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


TranslationSource = Literal["none", "dictionary", "ai", "cache", "fallback"]


class RetrievalResult(BaseModel):
    mode: str = "bm25_offline"
    hits: list[LiteratureEvidence] = Field(default_factory=list)
    original_query: str = ""
    translated_query: str | None = None
    translation_source: TranslationSource = "none"
    cross_lingual: bool = False
    recall_sources: list[str] = Field(default_factory=list)


class IngestResult(BaseModel):
    """Document ingestion outcome."""

    doc_id: int
    title: str
    file_sha256: str
    deduplicated: bool
    in_trash: bool = False
    upgraded: bool = False
    upgradable: bool = False
    existing_content_scope: str | None = None
    matched_by: str = ""
    content_scope: str = "FULL_TEXT"
    message: str = ""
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


class RagProgress(BaseModel):
    """A process-local job snapshot or a document status reconstructed from storage."""

    job_id: str | None = None
    doc_id: int | None = None
    stage: str = "QUEUED"
    status: str | None = None
    vector_status: str | None = None
    total_chunks: int = 0
    processed_chunks: int = 0
    error: str = ""

    _batch_total: int | None = PrivateAttr(default=None)
    _completed_chunks: int = PrivateAttr(default=0)

    def snapshot(self) -> "RagProgress":
        if self._batch_total is None:
            return self.model_copy()
        return self.model_copy(
            update={
                "total_chunks": self._batch_total,
                "processed_chunks": self._completed_chunks + self.processed_chunks,
            }
        )

    @computed_field
    def progress_pct(self) -> int:
        if self.stage == "COMPLETED":
            return 100
        if self.total_chunks:
            return min(99, 100 * self.processed_chunks // self.total_chunks)
        return 0


class BatchDeleteRequest(BaseModel):
    doc_ids: list[Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]] = Field(
        min_length=1, max_length=200
    )


class BatchDeleteFailure(BaseModel):
    doc_id: int
    reason: str


class BatchDeleteResponse(BaseModel):
    deleted_ids: list[int] = Field(default_factory=list)
    already_deleted_ids: list[int] = Field(default_factory=list)
    failed: list[BatchDeleteFailure] = Field(default_factory=list)
    vector_cleanup_pending_ids: list[int] = Field(default_factory=list)


class DocumentLifecycleResponse(BaseModel):
    doc_id: int
    is_deleted: bool
    deleted_at: datetime | None = None
    deleted_by_name: str = ""
    deleted_by_user_id: int | None = None
    vector_cleanup_pending: bool = False
    fulltext_source_channel: str = ""
    fulltext_source_url: str = ""
    message: str = ""


class VectorCleanupResult(BaseModel):
    total: int = 0
    cleaned: int = 0
    failed: int = 0


TranslationFallback = Literal[
    "ai_timeout", "ai_service_error", "ai_invalid_response", "dictionary_uncovered"
]


class PubMedTranslation(BaseModel):
    fallback_reason: TranslationFallback | None = None
    original_query: str
    translated_query: str
    translation_mode: str
    matched_terms: list[str] = Field(default_factory=list)
    direct_identifiers: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class PubMedArticle(BaseModel):
    pmid: str = Field(pattern=r"^[1-9][0-9]{0,8}$")
    title: str
    abstract: str = ""
    authors: list[str] = Field(default_factory=list)
    journal: str = ""
    journal_abbr: str = ""
    year: int = 0
    pmcid: str | None = None
    doi_normalized: str | None = None
    publication_types: list[str] = Field(default_factory=list)
    mesh_terms: list[str] = Field(default_factory=list)


class PubMedSuggestion(BaseModel):
    study_type_code: str
    study_type_label: str
    suggested_source_type: str
    suggested_evidence_level: str
    suggested_wound_tags: list[str]
    caution_note: str = (
        "自动建议仅基于文献类型与主题词，不代表最终证据质量评价，"
        "请结合方法学偏倚与样本量由医护人员人工复核"
    )


FulltextChannel = Literal["", "LOCAL_PDF", "PMC", "EUROPE_PMC", "PUBLISHER_PDF", "PUBLISHER_HTML"]
FulltextReasonCode = Literal[
    "OK",
    "NETWORK_ERROR",
    "RATE_LIMITED",
    "SOURCE_UNAVAILABLE",
    "LICENSE_ERROR",
    "PARSE_ERROR",
    "INCOMPLETE_CONTENT",
]
ImportMode = Literal["PREFER_FULLTEXT", "FULLTEXT_ONLY", "ABSTRACT_ONLY"]
VerifyStrategy = Literal["PMC_ONLY", "ALL_CHANNELS"]
FulltextStatus = Literal["VERIFIED", "UNVERIFIED", "ABSTRACT_ONLY", "METADATA_ONLY"]


class PubMedVerifyItem(BaseModel):
    pmid: str = Field(pattern=r"^[1-9][0-9]{0,8}$")
    pmcid: str | None = None
    has_abstract: bool = True
    doi_normalized: str | None = Field(None, max_length=256)
    title: str = Field("", max_length=4096)


class PubMedVerifyFulltextRequest(BaseModel):
    strategy: VerifyStrategy = "PMC_ONLY"
    items: list[PubMedVerifyItem] = Field(min_length=1, max_length=20)


class PubMedFulltextCheck(BaseModel):
    pmid: str
    pmcid: str | None
    fulltext_status: FulltextStatus = "METADATA_ONLY"
    fulltext_available: bool
    can_deep_verify: bool = False
    fulltext_license: str = ""
    fulltext_source_channel: FulltextChannel = ""
    fulltext_source_url: str = ""
    retryable: bool = False
    fulltext_reason_code: FulltextReasonCode | Literal[""] = ""
    fulltext_reason: str = ""


class PubMedVerifyFulltextResponse(BaseModel):
    items: list[PubMedFulltextCheck]


class PubMedHit(PubMedArticle, PubMedSuggestion, PubMedFulltextCheck):
    pubmed_url: str | None
    pmc_url: str | None
    doi_url: str | None
    local_status: str = "NOT_IMPORTED"
    local_doc_id: int | None = None
    local_content_scope: str | None = None


class PubMedResults(BaseModel):
    total: int
    page: int
    page_size: int
    translated_query: str
    items: list[PubMedHit]


class PubMedImportItem(BaseModel):
    import_mode: ImportMode = "PREFER_FULLTEXT"
    pmid: str = Field(pattern=r"^[1-9][0-9]{0,8}$")
    source_type: Literal["GUIDELINE", "SCI_PAPER", "PROJECT_EXP", "SOP"] | None = None
    evidence_level: Literal["LEVEL_1A", "LEVEL_2", "PRECLINICAL"] | None = None
    wound_tags: list[str] | None = Field(default=None, max_length=32)
    allow_content_upgrade: bool = True


class PubMedProgress(PubMedImportItem):
    downgraded: bool = False
    status: Literal[
        "QUEUED", "FETCHING", "IMPORTED", "UPGRADED", "DUPLICATE", "IN_TRASH", "SKIPPED", "FAILED"
    ] = "QUEUED"
    doc_id: int | None = None
    content_scope: str | None = None
    fulltext_license: str = ""
    fulltext_source_channel: FulltextChannel = ""
    fulltext_source_url: str = ""
    retryable: bool = False
    fulltext_reason_code: FulltextReasonCode | Literal[""] = ""
    fulltext_reason: str = ""
    error: str = ""


class PubMedJob(BaseModel):
    job_id: str
    import_batch_id: str
    items: list[PubMedProgress]
    status: str = "QUEUED"
    total: int
    completed: int = 0
    failed: int = 0


class PubMedSearch(BaseModel):
    query: str = Field(default="", max_length=500)
    translated_query: str | None = Field(default=None, max_length=2000)
    use_ai: bool = False
    year_from: int | None = Field(default=None, ge=1000, le=9999)
    year_to: int | None = Field(default=None, ge=1000, le=9999)
    study_types: list[str] = Field(default_factory=list, max_length=8)
    fulltext_only: bool = False
    sort: Literal["relevance", "pub_date"] = "relevance"
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=50)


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
