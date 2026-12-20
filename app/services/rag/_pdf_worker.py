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
    _limit_memory()
    import pdfplumber

    raw = sys.stdin.buffer.read()
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        if pdf.doc.encryption or not pdf.pages:
            raise SystemExit(3)
        probe = "--probe" in sys.argv
        if len(pdf.pages) > int(sys.argv[1]):
            raise SystemExit(2)
        parts = []
        size = 0
        for page in pdf.pages[:2] if probe else pdf.pages:
            text = (page.extract_text() or "").strip()
            size += len(text)
            if size > 1_000_000:
                raise SystemExit(2)
            parts.append(text)
            page.close()
        if probe:
            meta = {
                k: str(v)[:1024]
                for k, v in pdf.metadata.items()
                if k in {"Title", "Author", "CreationDate", "DOI"}
            }
            sys.stdout.buffer.write(
                json.dumps(dict(meta=meta, pages=len(pdf.pages), text=" ".join(parts))).encode()
            )
            return
        sys.stdout.buffer.write("\n\n".join(parts).strip().encode())


if __name__ == "__main__":
    main()
