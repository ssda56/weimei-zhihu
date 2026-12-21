"""Isolated pdfplumber child process. Read one bounded PDF from stdin."""

import io
import json
import sys


def _limit_memory() -> None:
    limit = 512 * 1024 * 1024
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [
                ("times", ctypes.c_longlong * 2),
                ("flags", wintypes.DWORD),
                ("min", ctypes.c_size_t),
                ("max", ctypes.c_size_t),
                ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t),
                ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("basic", Basic),
                ("io", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t),
                ("rest", ctypes.c_size_t * 3),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
        info = Extended()
        info.basic.flags = 0x100
        info.process_memory = limit
        if not kernel.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        ) or not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(-1)):
            raise OSError("PDF worker memory limit unavailable")
    else:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("legacy_max_pages", nargs="?")
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--max-chars", type=int, default=1_000_000)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--paged", action="store_true")
    options = parser.parse_args()
    max_pages = options.max_pages
    if max_pages is None and options.legacy_max_pages:
        max_pages = int(options.legacy_max_pages)
    if max_pages is None:
        max_pages = 80
    if max_pages <= 0 or options.max_chars <= 0:
        raise SystemExit(2)

    _limit_memory()
    import pdfplumber

    raw = sys.stdin.buffer.read()
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        if pdf.doc.encryption or not pdf.pages:
            raise SystemExit(3)
        if len(pdf.pages) > max_pages:
            raise SystemExit(2)
        parts = []
        size = 0
        for page in pdf.pages[:2] if options.probe else pdf.pages:
            text = (page.extract_text() or "").strip()
            size += len(text)
            if size > options.max_chars:
                raise SystemExit(4)
            parts.append(text)
            page.close()
        if options.probe:
            meta = {
                k: str(v)[:1024]
                for k, v in pdf.metadata.items()
                if k in {"Title", "Author", "CreationDate", "DOI"}
            }
            sys.stdout.buffer.write(
                json.dumps(dict(meta=meta, pages=len(pdf.pages), text=" ".join(parts))).encode()
            )
            return
        if options.paged:
            text = "\n\n".join(
                f"## Page {index}\n{part}" for index, part in enumerate(parts, 1) if part
            )
        else:
            text = "\n\n".join(parts).strip()
        sys.stdout.buffer.write(text.encode())


if __name__ == "__main__":
    main()
