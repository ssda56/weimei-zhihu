"""Public RAG ingestion, retrieval and vector repair services."""

from app.services.rag.ingestion import (
    DocumentMetadata,
    ingest_document,
    normalize_doi,
    reindex_document_vectors,
    reindex_missing_vectors,
)
from app.services.rag.lifecycle import (
    batch_soft_delete_documents,
    cleanup_pending_vectors,
    permanent_delete_document,
    restore_document,
    soft_delete_document,
)
from app.services.rag.retriever import retrieve_evidence, retrieve_evidence_detailed
from app.services.rag.schemas import IngestResult, LiteratureEvidence, RetrievalResult

__all__ = [
    "normalize_doi",
    "soft_delete_document",
    "batch_soft_delete_documents",
    "restore_document",
    "permanent_delete_document",
    "cleanup_pending_vectors",
    "DocumentMetadata",
    "IngestResult",
    "LiteratureEvidence",
    "ingest_document",
    "reindex_missing_vectors",
    "reindex_document_vectors",
    "retrieve_evidence",
    "retrieve_evidence_detailed",
    "RetrievalResult",
]
