"""Phase 19 P2-04: shared isolated PDF extractor failure and cleanup semantics."""

import subprocess

import pytest
from test_rag_pubmed import sample_pdf

from app.services.rag.pdf_extractor import PdfExtractError, extract_pdf_text


def test_p2_04_paged_pdf_text_keeps_page_structure() -> None:
    text = extract_pdf_text(sample_pdf(), max_pages=80, max_chars=1_000_000, timeout=15, paged=True)
    assert "## Page 1" in text and "granulation biomarkers" in text


@pytest.mark.parametrize(
    ("raw", "max_pages", "max_chars", "needle"),
    [
        (b"not a pdf", 80, 1_000_000, "PDF"),
        (b"%PDF-bad", 80, 1_000_000, "PDF"),
        (sample_pdf(), 0, 1_000_000, "页数"),
        (sample_pdf(), 80, 10, "长度"),
    ],
)
def test_p2_04_pdf_failures_are_clear_errors(raw, max_pages, max_chars, needle) -> None:
    with pytest.raises(PdfExtractError) as error:
        extract_pdf_text(raw, max_pages=max_pages, max_chars=max_chars, timeout=15)
    assert needle in str(error.value)


def test_p2_04_encrypted_pdf_is_rejected() -> None:
    encrypted = sample_pdf().replace(b"/Root 1 0 R", b"/Root 1 0 R/Encrypt 1 0 R")
    with pytest.raises(PdfExtractError):
        extract_pdf_text(encrypted, max_pages=80, max_chars=1_000_000, timeout=15)


def test_p2_04_timeout_kills_and_waits_child_process(monkeypatch) -> None:
    calls = {"kill": 0, "wait": 0}

    class TimedOutProcess:
        stdin = stdout = stderr = None

        def communicate(self, input, timeout):
            raise subprocess.TimeoutExpired(["pdf-worker"], timeout)

        def poll(self):
            return None

        def kill(self):
            calls["kill"] += 1

        def wait(self, timeout=None):
            calls["wait"] += 1
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: TimedOutProcess())
    with pytest.raises(PdfExtractError) as error:
        extract_pdf_text(sample_pdf(), max_pages=80, max_chars=1_000_000, timeout=0.01)
    assert error.value.reason == "TIMEOUT" and "超时" in str(error.value)
    assert calls == {"kill": 1, "wait": 1}
