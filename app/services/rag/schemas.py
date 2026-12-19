"""Public contracts for the independent RAG module."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, PrivateAttr, computed_field


class LiteratureEvidence(BaseModel):
    """Structured citation evidence returned by `retrieve_evidence()` for AI & verifier."""

    source_removed: bool = False
    source_status_label: str | None = None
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
    in_trash: bool = False
    upgraded: bool = False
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
    message: str = ""


class VectorCleanupResult(BaseModel):
    total: int = 0
    cleaned: int = 0
    failed: int = 0
