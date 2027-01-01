"""Shared 5-layer verification gate with failure-aware, latency-bounded repair."""

import time
from collections.abc import Awaitable, Callable

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.common import VerificationStatus
from app.services.ai.draft_generator import (
    LOCAL_ENGINE,
    build_local_clinical_draft,
    synthesize_draft_via_llm,
)
from app.services.ai.schemas import StructuredClinicalDraft, VerificationResult
from app.services.ai.verifier import ClinicalGroundTruth, verify_clinical_draft

logger = get_logger(__name__)

RECOVERABLE_LLM_FAILURES = frozenset({"FORMAT_ERROR", "NUMERIC_BINDING"})

VerifierFn = Callable[..., VerificationResult]
DraftSynthesizer = Callable[..., Awaitable[tuple[StructuredClinicalDraft, str]]]


def verification_with_engine(
    verification: VerificationResult,
    *,
    engine_used: str,
    fallback_reason: str | None,
) -> VerificationResult:
    """Attach engine provenance after verification (never before a verdict exists)."""
    return verification.model_copy(
        update={"engine_used": engine_used, "fallback_reason": fallback_reason}
    )


def verification_step_status(verification: VerificationResult) -> str:
    """Map a verification status to the pipeline trace / SSE step status string."""
    if verification.status == VerificationStatus.PASSED:
        return "done"
    if verification.status in {VerificationStatus.PARTIAL, VerificationStatus.CORRECTED}:
        return "warn"
    return "error"


def try_local_deterministic_fallback(
    verification: VerificationResult,
    *,
    question: str,
    gt: ClinicalGroundTruth,
    model_used: str,
    fallback_reason: str | None,
    verifier_fn: VerifierFn = verify_clinical_draft,
) -> tuple[VerificationResult, str, str | None]:
    """Regenerate safely with local GroundTruth engine only for recoverable LLM faults.

    A full re-verification always runs. Data insufficiency and L5 clinical-scope
    failures are never eligible and therefore cannot be bypassed.
    """
    if (
        verification.status == VerificationStatus.FAILED
        and verification.failure_category in RECOVERABLE_LLM_FAILURES
        and model_used != LOCAL_ENGINE
    ):
        local_draft = build_local_clinical_draft(question, gt)
        local_verification = verifier_fn(local_draft, gt)
        category_reason = (
            "在线模型输出格式异常，已切换本地确定性引擎并重新通过五层校验"
            if verification.failure_category == "FORMAT_ERROR"
            else "在线模型结构化绑定未通过，已切换本地确定性引擎并重新通过五层校验"
        )
        return (
            local_verification,
            LOCAL_ENGINE,
            fallback_reason or category_reason,
        )
    return verification, model_used, fallback_reason


async def verify_with_bounded_repair(
    *,
    question: str,
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
    settings: Settings,
    model_used: str,
    fallback_reason: str | None,
    transport: httpx.AsyncBaseTransport | None = None,
    simulate_internal_error: bool = False,
    verifier_fn: VerifierFn = verify_clinical_draft,
    draft_synthesizer: DraftSynthesizer = synthesize_draft_via_llm,
) -> tuple[VerificationResult, str, int]:
    """Run the 5-layer gate with a failure-aware, latency-bounded repair policy."""
    started = time.perf_counter()
    verification = verifier_fn(draft, gt, simulate_internal_error=simulate_internal_error)
    initial_status = verification.status
    initial_failure = verification.failure_category

    # Recoverable output failures already have a complete deterministic replacement
    # path. Run it before the online-repair branch so it never pays for an extra LLM
    # round-trip that the existing fallback would discard anyway.
    verification, model_used, fallback_reason = try_local_deterministic_fallback(
        verification,
        question=question,
        gt=gt,
        model_used=model_used,
        fallback_reason=fallback_reason,
        verifier_fn=verifier_fn,
    )

    repair_retries = 0
    repair_ms = 0
    if (
        verification.status == VerificationStatus.FAILED
        and settings.ai_max_repair_retries > 0
        and settings.ai_llm_enabled
        and model_used != LOCAL_ENGINE
    ):
        repair_retries = 1
        failed_feedback = "；".join(
            layer.message for layer in verification.layers if not layer.passed
        )
        repair_diagnostics: dict[str, str] = {}
        repair_started = time.perf_counter()
        repaired_draft, model_used = await draft_synthesizer(
            question,
            gt,
            settings,
            repair_feedback=failed_feedback,
            transport=transport,
            diagnostics=repair_diagnostics,
            timeout_seconds=min(settings.ai_repair_timeout_seconds, settings.ai_timeout_seconds),
        )
        repair_ms = max(1, int((time.perf_counter() - repair_started) * 1000))
        fallback_reason = repair_diagnostics.get("fallback_reason")
        verification = verifier_fn(repaired_draft, gt)
        verification, model_used, fallback_reason = try_local_deterministic_fallback(
            verification,
            question=question,
            gt=gt,
            model_used=model_used,
            fallback_reason=fallback_reason,
            verifier_fn=verifier_fn,
        )

    verification = verification_with_engine(
        verification, engine_used=model_used, fallback_reason=fallback_reason
    )
    logger.info(
        "ai_verification_completed",
        initial_status=initial_status.value,
        initial_failure_category=initial_failure,
        repair_retry_count=repair_retries,
        repair_ms=repair_ms,
        total_ms=max(1, int((time.perf_counter() - started) * 1000)),
        final_status=verification.status.value,
        engine_used=model_used,
    )
    return verification, model_used, repair_retries
