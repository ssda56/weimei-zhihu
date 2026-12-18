"""Independent medical RAG module exposing strictly `ingest_document` and `retrieve_evidence`."""

from app.services.rag.ingestion import DocumentMetadata, ingest_document
from app.services.rag.retriever import retrieve_evidence
from app.services.rag.schemas import IngestResult, LiteratureEvidence

__all__ = [
    "DocumentMetadata",
    "IngestResult",
    "LiteratureEvidence",
    "ingest_document",
    "retrieve_evidence",
]
