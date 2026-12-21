"""Shared isolated PDF extraction with bounded memory, time and output size."""

import contextlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

_WORKER = Path(__file__).with_name("_pdf_worker.py")


class PdfExtractError(ValueError):
    """A clear, local-only PDF failure suitable for an API 422 detail."""

    def __init__(self, message: str, *, reason: str = "PARSE_ERROR") -> None:
        super().__init__(message)
        self.reason = reason


def _run_worker(
    raw: bytes, args: list[str], *, timeout: float, max_pages: int, max_chars: int
) -> str:
    command = [
        sys.executable,
        "-I",
        str(_WORKER),
        "--max-pages",
        str(max_pages),
        "--max-chars",
        str(max_chars),
        *args,
    ]
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise PdfExtractError("PDF 解析器无法启动，请稍后重试") from exc
    timed_out = False
    out = b""
    try:
        try:
            out, _ = process.communicate(input=raw, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
    if timed_out:
        raise PdfExtractError(f"PDF 解析超时（超过 {timeout:g} 秒），请稍后重试", reason="TIMEOUT")
    if process.returncode == 2:
        raise PdfExtractError(
            f"PDF 页数超过限制（最多 {max_pages} 页）", reason="INCOMPLETE_CONTENT"
        )
    if process.returncode == 4:
        raise PdfExtractError(
            f"PDF 文本超过长度限制（最多 {max_chars} 字符）", reason="INCOMPLETE_CONTENT"
        )
    if process.returncode == 3:
        raise PdfExtractError("PDF 已加密、损坏或没有可读页面")
    if process.returncode:
        raise PdfExtractError("PDF 已损坏或无法解析")
    try:
        text = out.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PdfExtractError("PDF 解析输出无效") from exc
    if not text.strip():
        raise PdfExtractError("PDF 没有可提取的文本", reason="INCOMPLETE_CONTENT")
    return text


def extract_pdf_text(
    raw: bytes,
    *,
    max_pages: int,
    max_chars: int,
    timeout: float = 15.0,
    paged: bool = False,
) -> str:
    if not raw.startswith(b"%PDF-"):
        raise PdfExtractError("PDF 文件头无效或已损坏")
    return _run_worker(
        raw,
        ["--paged"] if paged else [],
        timeout=timeout,
        max_pages=max_pages,
        max_chars=max_chars,
    )


def probe_pdf_bytes(
    raw: bytes,
    *,
    max_pages: int,
    max_chars: int,
    timeout: float = 15.0,
) -> dict[str, Any]:
    if not raw.startswith(b"%PDF-"):
        raise PdfExtractError("PDF 文件头无效或已损坏")
    text = _run_worker(raw, ["--probe"], timeout=timeout, max_pages=max_pages, max_chars=max_chars)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PdfExtractError("PDF 元数据解析失败") from exc
    if not isinstance(data, dict) or not isinstance(data.get("text"), str):
        raise PdfExtractError("PDF 元数据解析失败")
    return data
