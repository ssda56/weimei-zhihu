"""Read untrusted literature bundles without using archive paths on disk."""

import contextlib
import hashlib
import json
import re
import stat
import subprocess
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo

from app.core.config import Settings
from app.services.rag.ingestion import normalize_doi

Row = dict[str, Any]
ALIASES = {
    "number": "序号|编号|no",
    "impact_factor": "if|影响因子",
    "year": "发表日期|年份|year|出版日期|发表年份|date",
    "journal": "期刊|journal|期刊名称",
    "title": "英文标题|标题|title|英文题名|文献标题",
    "title_zh": "中文标题|中文题名|title_zh",
    "authors": "作者|authors|author",
    "tags": "标签|tags",
    "notes": "笔记|notes",
    "collection_name": "所在收藏夹|收藏夹|collection",
    "attachment_name": "附件名称|附件名|附件|filename|attachment",
    "attachment_link": "附件链接|attachment link",
    "pmid": "pubmed网址|pubmed链接|pmid|pubmed|pubmed url",
    "doi_normalized": "doi|doi号",
}
HEADERS = {alias: key for key, aliases in ALIASES.items() for alias in aliases.split("|")}


def canonical(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def checked(z: ZipFile, count: int, single: int, total: int) -> list[ZipInfo]:
    entries = z.infolist()
    if len(entries) > count or sum(i.file_size for i in entries) > total:
        raise ValueError("压缩包文件数或解压体积超限")
    for i in entries:
        p = PureWindowsPath(i.filename)
        if (
            p.anchor
            or ".." in p.parts
            or ":" in i.filename
            or i.flag_bits & 1
            or stat.S_ISLNK(i.external_attr >> 16)
            or i.file_size > single
            or p.suffix.lower() in {".zip", ".rar", ".7z", ".tar", ".gz", ".xlsm", ".bin"}
            or i.file_size > max(1024 * 1024, 250 * i.compress_size)
        ):
            raise ValueError("不安全的文件路径、类型或压缩比例")
    return [i for i in entries if not i.is_dir()]


def year(value: str) -> int:
    if (m := re.search(r"(?:18|19|20)[0-9]{2}", value)) and not re.fullmatch(
        r"\d{5}(?:\.0+)?", value
    ):
        return int(m[0])
    if re.fullmatch(r"\d{5}(?:\.\d+)?", value):
        return (datetime(1899, 12, 30) + timedelta(days=float(value))).year
    return 0


def spreadsheet(path: Path, s: Settings) -> list[Row]:
    with ZipFile(path) as z:
        entries = checked(z, 1000, 8 << 20, min(32 << 20, s.rag_batch_max_extracted_bytes))

        def xml(name: str) -> ET.Element:
            raw = z.read(name)
            if b"\0" in raw or re.search(rb"<!DOCTYPE|<!ENTITY", raw, re.I):
                raise ValueError("不安全的表格内容")
            return ET.fromstring(raw)

        for i in entries:
            name = i.filename.lower()
            if (
                "externallinks/" in name
                or "vbaproject" in name
                or (
                    name.endswith(".rels")
                    and any(
                        r.get("TargetMode", "").lower() == "external"
                        or re.match(r"^(?:\w+:|//)", r.get("Target", ""))
                        for r in xml(i.filename)
                    )
                )
            ):
                raise ValueError("表格含外部引用或宏")
        shared = (
            ["".join(x.itertext()) for x in xml("xl/sharedStrings.xml")]
            if "xl/sharedStrings.xml" in z.namelist()
            else []
        )
        result = []
        for sheet in sorted(
            n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+.xml", n)
        ):
            keys: dict[str, str] = {}
            for row in xml(sheet).iterfind(".//{*}row"):
                cells = {}
                for pos, c in enumerate(row.findall("{*}c")):
                    if c.find("{*}f") is not None:
                        continue
                    col = re.sub(r"\d+$", "", c.get("r", "")) or str(pos)
                    val = c.findtext("{*}v", "")
                    if c.get("t") == "s":
                        val = shared[int(val)]
                    if c.get("t") == "inlineStr":
                        val = "".join(c.itertext())
                    cells[col] = val.strip()[:4096]
                if not keys:
                    mapped = {
                        k: HEADERS[v.lower()] for k, v in cells.items() if v.lower() in HEADERS
                    }
                    if {"title", "pmid", "doi_normalized", "attachment_name"} & set(
                        mapped.values()
                    ):
                        keys = mapped
                    continue
                record: Row = {
                    field: cells.get(col, "")
                    for col, field in keys.items()
                    if field not in {"notes", "attachment_link"}
                }
                pmid = re.fullmatch(
                    r"(?:https?://pubmed\.ncbi\.nlm\.nih\.gov/)?([1-9]\d{0,8})/?(?:\?.*)?",
                    record.get("pmid", ""),
                    re.I,
                )
                record.update(
                    year=year(record.get("year", "")),
                    doi_normalized=normalize_doi(record.get("doi_normalized")),
                    pmid=pmid[1] if pmid else None,
                    authors=[
                        v.strip() for v in re.split("[;；]", record.get("authors", "")) if v.strip()
                    ],
                )
                if any(
                    record.get(k)
                    for k in ("title", "pmid", "doi_normalized", "attachment_name", "title_zh")
                ):
                    result.append(record)
                if len(result) > s.rag_batch_max_files:
                    raise ValueError("文献数量超限")
        if not result:
            raise ValueError("未识别文献清单")
        return result


def pdf_text(path: Path, s: Settings, probe: bool = False) -> str:
    with path.open("rb", buffering=0) as f:
        if f.read(5) != b"%PDF-":
            raise ValueError("PDF 格式无效")
        f.seek(0)
        command = [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("_pdf_worker.py")),
            str(s.fulltext_max_pdf_pages),
        ]
        result = subprocess.run(
            command + (["--probe"] if probe else []),
            stdin=f,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=s.fulltext_publisher_timeout_seconds,
        )
    text = result.stdout.decode().strip()
    if result.returncode or not text:
        raise ValueError("PDF 已损坏、加密、超限或没有可读正文")
    return text


def probe_pdf(path: Path, name: str, s: Settings) -> Row:
    row: Row = {"filename": name, "local_file": path.name, "sha256": digest(path)}
    try:
        data = json.loads(pdf_text(path, s, True))
        meta = data["meta"]
        text = data["text"].strip()
        if not canonical(text):
            raise ValueError
        title = meta.get("Title", "").strip()
        if title.casefold() in {"untitled", "unknown", "document"}:
            title = ""
        doi = re.search(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", meta.get("DOI", "") + " " + text, re.I)
        row.update(
            title=title
            or next(
                (
                    t.strip()
                    for t in re.split(r"\b(?:doi|methods|abstract)\b|\n", text, flags=re.I)
                    if len(t.strip()) >= 5 and "10." not in t
                ),
                "",
            )[:512],
            authors=[meta["Author"]] if meta.get("Author") else [],
            year=year(text[:800]) or year(meta.get("CreationDate", "")),
            doi_normalized=normalize_doi(doi[0].rstrip(".,;:") if doi else None),
            pages=data["pages"],
            _title=title,
            _text=canonical(text[:20000]),
        )
    except (ValueError, subprocess.SubprocessError, OSError):
        row.update(preview_status="PARSE_FAILED", error="PDF 损坏、加密、超限或无可读正文")
    return row


def match(rows: list[Row], pdfs: list[Row]) -> list[Row]:
    has_sheet = bool(rows)
    used = set()
    for row in rows:
        filename = PureWindowsPath(row.get("attachment_name", "")).stem
        prefix = canonical(re.split(r"\.{3,}|…", filename)[0])
        doi = row.get("doi_normalized")
        candidates = [p for p in pdfs if prefix and canonical(Path(p["filename"]).stem) == prefix]
        if not candidates and prefix and ("..." in filename or "…" in filename):
            candidates = [p for p in pdfs if canonical(Path(p["filename"]).stem).startswith(prefix)]
        by_doi = [p for p in pdfs if doi and p.get("doi_normalized") == doi]
        if not candidates:
            candidates = by_doi
        elif len(candidates) > 1:
            candidates = [p for p in candidates if p in by_doi] or candidates
        if len(candidates) != 1:
            row["preview_status"] = "NEEDS_CONFIRM" if candidates else "MISSING_ATTACHMENT"
            continue
        pdf = candidates[0]
        used.add(pdf["local_file"])
        for key in ("filename", "local_file", "sha256", "pages", "error", "preview_status"):
            if key in pdf:
                row[key] = pdf[key]
        if pdf.get("error"):
            continue
        title = canonical(row.get("title", ""))
        title_ok = bool(title and (title == canonical(pdf["_title"]) or title in pdf["_text"]))
        conflict = bool(doi and pdf.get("doi_normalized") and pdf["doi_normalized"] != doi)
        if (
            conflict
            or (title and pdf["_title"] and not title_ok)
            or not (title_ok or pdf in by_doi)
        ):
            row.update(
                preview_status="NEEDS_CONFIRM",
                error="附件身份存在冲突或缺少核验依据",
                attachment_doi=pdf.get("doi_normalized"),
                attachment_title=pdf.get("title"),
            )
        for key in ("doi_normalized", "title", "authors", "year"):
            if not row.get(key):
                row[key] = pdf.get(key)
    for pdf in pdfs:
        if pdf["local_file"] not in used:
            if not pdf.get("error") and (
                has_sheet
                or not pdf.get("title")
                or not (pdf.get("doi_normalized") or pdf["_title"])
            ):
                pdf["preview_status"] = "NEEDS_CONFIRM"
            rows.append({k: v for k, v in pdf.items() if not k.startswith("_")})
    for row in rows:
        row.setdefault("preview_status", "READY_FULLTEXT")
    return rows


def unpack(
    paths: list[tuple[str, Path]], folder: Path, s: Settings
) -> tuple[str, list[Row], list[tuple[str, Path]]]:
    archive = len(paths) == 1 and paths[0][0].lower().endswith(".zip")
    if archive:
        with paths[0][1].open("rb") as stream:
            if stream.read(4) != b"PK\x03\x04":
                raise ValueError("无效的压缩包")
        with ZipFile(paths[0][1]) as z:
            paths = []
            remaining = s.rag_batch_max_extracted_bytes
            for i, entry in enumerate(
                checked(z, s.rag_batch_max_files, s.rag_batch_max_single_file_bytes, remaining)
            ):
                name = entry.filename
                if not entry.flag_bits & 0x800:
                    with contextlib.suppress(UnicodeError):
                        name = name.encode("cp437").decode("gbk")
                name = PureWindowsPath(name).name
                if not name.lower().endswith((".pdf", ".xlsx")):
                    raise ValueError("不支持的文件类型")
                dest = folder / f"entry{i}"
                with z.open(entry) as src, dest.open("wb") as out:
                    while block := src.read(65536):
                        remaining -= len(block)
                        if (
                            remaining < 0
                            or out.tell() + len(block) > s.rag_batch_max_single_file_bytes
                        ):
                            raise ValueError("解压超过限额")
                        out.write(block)
                paths.append((name, dest))
    if sum(path.stat().st_size for _, path in paths) > s.rag_batch_max_extracted_bytes:
        raise ValueError("解压体积超限")
    rows = []
    pdfs = []
    for name, path in paths:
        with path.open("rb") as f:
            magic = f.read(4)
        if name.lower().endswith(".xlsx") and magic == b"PK\x03\x04":
            rows.extend(spreadsheet(path, s))
        elif name.lower().endswith(".pdf") and not magic.startswith(
            (b"PK", b"Rar!", b"7z", b"\x1f\x8b")
        ):
            pdfs.append((name, path))
        else:
            raise ValueError("附件类型不符")
    if not paths or len(rows) > s.rag_batch_max_files:
        raise ValueError("文献包为空或超过限额")
    kind = (
        ("MEDCITE_ZIP" if pdfs else "EXCEL_LIST") if rows else "ZIP_PDF" if archive else "MULTI_PDF"
    )
    return kind, rows, pdfs
