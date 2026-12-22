"""Pydantic v2 API schemas for AI status, sessions, Verify-Before-Emit SSE chat & reports."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import VerificationStatus
from app.services.ai.schemas import VerificationResult
from app.services.rag.schemas import LiteratureEvidence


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
