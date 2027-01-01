"""Pydantic v2 API schemas for AI status, sessions, Verify-Before-Emit SSE chat & reports."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import VerificationStatus
from app.schemas.rag import LiteratureEvidence


class VerificationLayerDetail(BaseModel):
    """Audit outcome of one of the 5 verification layers."""

    layer: Literal[
        "numeric_check",
        "citation_check",
        "evidence_entailment",
        "data_sufficiency",
        "clinical_scope",
    ]
    passed: bool
    message: str
    corrections: list[str] = Field(default_factory=list)


TaskCheckStatus = Literal["READY", "LIMITED", "INSUFFICIENT"]
FailureCategory = Literal[
    "INSUFFICIENT_DATA",
    "FORMAT_ERROR",
    "NUMERIC_BINDING",
    "CITATION_ERROR",
    "CLINICAL_SCOPE",
    "VERIFIER_ERROR",
]


class TaskCheck(BaseModel):
    """Per-task Layer 4 data-sufficiency outcome (Phase 21)."""

    task_key: str
    label: str
    status: TaskCheckStatus
    detail: str

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)


class VerificationResult(BaseModel):
    """Final 6-state verification decision emitted prior to `verified_chunk` SSE events."""

    status: VerificationStatus
    label: str
    layers: list[VerificationLayerDetail] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)
    verified_markdown: str
    failure_category: FailureCategory | None = None
    summary_reason: str | None = None
    engine_used: str | None = None
    fallback_reason: str | None = None
    task_checks: list[TaskCheck] = Field(default_factory=list)


class AiStatusResponse(BaseModel):
    """Runtime LLM, RAG, and verifier capability status."""

    ai_llm_enabled: bool
    llm_mode: str
    ai_model: str
    rag_hybrid_enabled: bool
    rag_mode: str
    verifier_enabled: bool = True
    max_repair_retries: int = 1


class AiChatStreamRequest(BaseModel):
    """Request payload for Verify-Before-Emit SSE clinical assistant."""

    wound_id: int
    question: str = Field(min_length=1, max_length=2000)
    ai_session_id: int | None = Field(default=None, gt=0)
    time_window_hours: int | None = Field(default=None, ge=1, le=720)


class AiMessageResponse(BaseModel):
    """Persisted AI chat turn with verification metadata, charts & citations."""

    id: int
    ai_session_id: int
    role: str
    content: str
    verification_status: VerificationStatus
    pipeline_trace: list[dict[str, Any]] = Field(default_factory=list)
    charts: list[dict[str, Any]] = Field(default_factory=list)
    verification: dict[str, Any] = Field(default_factory=dict)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    model_used: str
    created_at: datetime


class AiSessionResponse(BaseModel):
    """Persisted AI clinical assistant conversation session."""

    id: int
    user_id: int
    wound_id: int | None = None
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[AiMessageResponse] = Field(default_factory=list)


class AiSessionDeleteResponse(BaseModel):
    """Acknowledgement for a permanently deleted AI conversation."""

    id: int
    deleted: bool = True


class AiReportArchiveRequest(BaseModel):
    """Archive one already verified assistant message owned by the current doctor."""

    message_id: int = Field(gt=0)


class AiReportDeleteResponse(BaseModel):
    """Acknowledgement for a permanently deleted archived AI report."""

    id: int
    deleted: bool = True


class AiReportResponse(BaseModel):
    """Persisted 5-layer verified clinical wound assessment report."""

    id: int
    wound_id: int
    session_id: int | None = None
    wound_stage: str
    infection_risk_score: int | None = None
    risk_score_model_version: str | None = None
    risk_score_assessed_at: datetime | None = None
    risk_score_unavailable_reason: str | None = None
    predicted_healing_days: float | None = None
    lacs_release_advice: str
    verification_status: VerificationStatus
    summary_md: str
    charts: list[dict[str, Any]] = Field(default_factory=list)
    verification: VerificationResult | dict[str, Any]
    citations: list[LiteratureEvidence] | list[dict[str, Any]] = Field(default_factory=list)
    model_used: str
    created_at: datetime
