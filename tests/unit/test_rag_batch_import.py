"""Offline synthetic bundles only. SQLite tests do not exercise MySQL row locking."""

import hashlib
import io
import stat
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

import httpx
import pytest
from sqlalchemy import select
from test_rag_pubmed import Server, sample_pdf

from app.api.deps import get_current_user
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import KnowledgeDoc, RagImportItem, RagImportSession, User
from app.services.rag import retrieve_evidence
from app.services.rag.batch_importer import BatchImportManager
from app.services.rag.ingestion import DocumentMetadata, ingest_document
from app.services.rag.medcite_parser import unpack
from app.services.rag.pubmed_client import clear_fulltext_cache

ROOT = "batch-imports/sessions"


def archive(entries):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        for name, raw in entries:
            z.writestr(name, raw)
    return buf.getvalue()


def book(*rows):
    table = ""
    for r in [
        (
            "附件名称",
            "DOI",
            "标题",
            "中文标题",
            "所在收藏夹",
            "pubmed网址",
            "发表日期",
            "笔记",
            "附件链接",
        ),
        *rows,
    ]:
        cells = "".join(f'<c t="inlineStr"><is><t>{escape(v)}</t></is></c>' for v in r)
        table += f"<row>{cells}<c><f>secret()</f></c></row>"
    return archive(
        [("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{table}</sheetData></worksheet>")]
    )


def row(i, filename=""):
    return (
        filename,
        f"10.1234/abc{i}",
        f"Paper {i}",
        "创面微循环重塑",
        "外科资料",
        f"https://pubmed.ncbi.nlm.nih.gov/{i}/",
        "45000",
        "SECRET",
        "https://unused.invalid",
    )


def pdf(i):
    old = b"Methods: granulation biomarkers in wounds."
    return sample_pdf().replace(
        old, f"Paper {i} Methods: 2023 DOI:10.1234/abc{i}".encode().ljust(len(old))
    )


@pytest.fixture
async def api(tmp_path, test_settings, db_manager):
    clear_fulltext_cache()
    s = test_settings.model_copy(
        update=dict(
            rag_batch_tmp_dir=tmp_path / "uploads",
            rag_bm25_index_path=tmp_path / "fts.db",
            ai_api_key=None,
            embedding_api_key=None,
            rerank_api_key=None,
        )
    )
    async with db_manager.sessionmaker() as db:
        db.add(
            User(id=1, username="test", password_hash="unused", full_name="Doctor", role="DOCTOR")
        )
        await db.commit()
    app = create_app(s, db_manager)
    app.state.pubmed_transport = httpx.MockTransport(Server())
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        1, "test", "Doctor", UserRole.DOCTOR, None
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/rag/"
    ) as client:
        yield client, app, s
    if hasattr(app.state, "batch_imports"):
        await app.state.batch_imports.close()
    clear_fulltext_cache()


async def upload(c, files, kind="MULTI_PDF", split=False):
    size = 450 if split else 1024 * 1024
    req = dict(
        source_kind=kind,
        chunk_size=size,
        files=[
            dict(filename=n, size_bytes=len(v), sha256=hashlib.sha256(v).hexdigest())
            for n, v in files
        ],
    )
    init = await c.post(ROOT, json=req)
    assert init.status_code == 200, init.text
    url = ROOT + "/" + init.json()["session_uid"]
    for j, (_, v) in enumerate(files):
        for i, pos in enumerate(range(0, len(v), size)):
            part = v[pos : pos + size]
            path = f"{url}/chunks/{i}"
            if split and i == 0:
                assert (
                    await c.put(
                        path, data={"file_index": j, "chunk_sha256": "bad"}, files={"chunk": part}
                    )
                ).status_code == 422
                await c.put(path, data={"file_index": j}, files={"chunk": part})
                assert (await c.get(url)).json()["files"][j]["received_chunks"] == [0]
            resp = await c.put(path, data={"file_index": j}, files={"chunk": part})
            assert resp.status_code == 200, resp.text
    res = await c.post(url + "/finalize")
    assert res.status_code == 200, res.text
    return url, res.json()


async def submit(api, url, ids, **opts):
    c, app, _ = api
    req = dict(items=[dict(item_id=i, selected=True, allow_upgrade=True) for i in ids], **opts)
    result = await c.post(url + "/submit", json=req)
    assert result.status_code == 200, result.text
    await app.state.batch_imports.tasks[result.json()["session_uid"]]
    return (await c.get(url)).json()


async def test_medcite(api, db_manager):
    c, app, s = api
    entries = [
        ("records.xlsx", book(row(1, "first....pdf"), row(2), row(3, "third.pdf"))),
        ("dir/third.pdf", pdf(3)),
        ("dir/first-long.pdf", pdf(1)),
    ]
    url, b = await upload(c, [("docs.zip", archive(entries))], "MEDCITE_ZIP", True)
    assert b["summary"]["ready_fulltext"] == 2 and b["summary"]["missing_attachment"] == 1
    assert b["items"][2]["filename"] == "third.pdf" and b["items"][2]["pmid"] == "3"
    assert b["items"][0]["year"] == 2023
    assert all(v not in str(b) for v in ("SECRET", "unused.invalid", "secret()"))
    assert (await c.get(ROOT)).json()["total"] == 1
    result = await submit(api, url, [1, 3])
    assert result["imported_count"] == 2, result
    assert not (s.rag_batch_tmp_dir / b["session_uid"]).exists()
    assert (
        await c.post(url + "/submit", json={"items": [{"item_id": 1, "selected": True}]})
    ).status_code == 409
    async with db_manager.sessionmaker() as db:
        hits = await retrieve_evidence(db, query="创面微循环重塑", settings=s)
        assert hits and "Methods" in hits[0].excerpt and "创面" not in hits[0].excerpt
    for q in ("外科资料", "微循环"):
        assert len((await c.get("documents", params={"q": q})).json()) == 2


async def test_preview_and_cancel(api):
    c, _, s = api
    url, b = await upload(
        c,
        [
            ("1.pdf", pdf(1)),
            ("copy.pdf", pdf(1)),
            ("broken.pdf", b"%PDF-bad"),
            ("unknown.pdf", sample_pdf()),
        ],
    )
    assert [i["preview_status"] for i in b["items"]] == [
        "READY_FULLTEXT",
        "DUPLICATE_IN_BATCH",
        "PARSE_FAILED",
        "NEEDS_CONFIRM",
    ]
    assert b["items"][0]["doi_normalized"] == "10.1234/abc1" and b["items"][0]["year"] == 2023
    assert (await c.post(url + "/cancel")).json()["status"] == "CANCELLED"
    assert not (s.rag_batch_tmp_dir / b["session_uid"]).exists()
    url, b = await upload(c, [("a.zip", archive([("dir/test.pdf", pdf(2))]))], "ZIP_PDF")
    assert b["source_kind"] == "ZIP_PDF"
    url, b = await upload(
        c,
        [("a.zip", archive([("a.xlsx", book(row(1, "b.pdf"))), ("b.pdf", pdf(2))]))],
        "MEDCITE_ZIP",
    )
    assert b["summary"]["needs_confirm"] == 1
    assert (
        await c.post(url + "/submit", json={"items": [{"item_id": 1, "selected": True}]})
    ).status_code == 422


@pytest.mark.parametrize(
    "name",
    [
        "../evil.pdf",
        "C:/evil.pdf",
        "a.zip",
        "a.xlsm",
        "sub/hidden.tar",
        "a.7z",
        "link.pdf",
        "large.pdf",
    ],
)
def test_unsafe(tmp_path, test_settings, name):
    entry = ZipInfo(name)
    if name == "link.pdf":
        entry.external_attr = stat.S_IFLNK << 16
    path = tmp_path / "a.zip"
    path.write_bytes(archive([(entry, b"12345")]))
    s = test_settings.model_copy(
        update={"rag_batch_max_extracted_bytes": 4 if name == "large.pdf" else 10000}
    )
    with pytest.raises(ValueError):
        unpack([("a.zip", path)], tmp_path, s)


async def test_patient(api):
    c, app, _ = api
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        1, "test", "Patient", UserRole.PATIENT, 1
    )
    for method, path in [
        ("GET", ""),
        ("POST", ""),
        ("GET", "/uid"),
        ("PUT", "/uid/chunks/0"),
        *[("POST", "/uid/" + x) for x in ("finalize", "submit", "retry", "cancel")],
    ]:
        assert (await c.request(method, ROOT + path, json={})).status_code == 403


@pytest.mark.parametrize(
    ("mode", "scope"),
    [
        ("ABSTRACT_ONLY", "ABSTRACT_ONLY"),
        ("FULLTEXT_ONLY", "FULL_TEXT"),
        ("PREFER_FULLTEXT", "FULL_TEXT"),
    ],
)
async def test_online(api, mode, scope):
    url, _ = await upload(api[0], [("list.xlsx", book(row(1)))], "EXCEL_LIST")
    result = await submit(api, url, [1], import_mode=mode, enrich_missing_fulltext=True)
    assert result["items"][0]["content_scope"] == scope, result


async def test_upgrade(api, db_manager):
    c, _, s = api
    async with db_manager.sessionmaker() as db:
        old = await ingest_document(
            db,
            filename="a.txt",
            content_bytes=b"Original abstract",
            settings=s,
            metadata=DocumentMetadata(
                title="Manual", pmid="1", title_zh="手工维护", content_scope="ABSTRACT_ONLY"
            ),
        )
    url, b = await upload(
        c,
        [("bundle.zip", archive([("a.xlsx", book(row(1, "a.pdf"))), ("a.pdf", pdf(1))]))],
        "MEDCITE_ZIP",
    )
    assert b["summary"]["upgradable_abstract"] == 1
    result = await submit(api, url, [1])
    assert result["upgraded_count"] == 1, result
    async with db_manager.sessionmaker() as db:
        doc = await db.get(KnowledgeDoc, old.doc_id)
        assert (
            doc.title == "Manual"
            and doc.title_zh == "手工维护"
            and doc.content_scope == "FULL_TEXT"
        )
    _, b = await upload(c, [("a.pdf", pdf(1))])
    assert b["summary"]["duplicate_in_library"] == 1


async def test_retry_and_recovery(api, db_manager, monkeypatch):
    c, app, s = api
    url, b = await upload(c, [("a.pdf", pdf(1)), ("b.pdf", pdf(2))])
    manager = app.state.batch_imports
    original = manager.one

    async def fail_once(batch, data):
        if data["filename"] == "b.pdf":
            raise ValueError
        return await original(batch, data)

    monkeypatch.setattr(manager, "one", fail_once)
    result = await submit(api, url, [1, 2])
    assert result["failed_count"] == result["imported_count"] == 1
    uid = b["session_uid"]
    monkeypatch.setattr(manager, "one", original)
    assert (await c.post(url + "/retry")).status_code == 200
    await manager.tasks[uid]
    assert (await c.get(url)).json()["imported_count"] == 2
    async with db_manager.sessionmaker() as db:
        batch = await db.get(RagImportSession, uid)
        batch.status = "RUNNING"
        item = await db.get(RagImportItem, (uid, 1))
        item.status = "RUNNING"
        await db.commit()
    restored = BatchImportManager(db_manager, s)
    await restored.recover()
    await restored.tasks[uid]
    assert (await c.get(url)).json()["imported_count"] == 2
    async with db_manager.sessionmaker() as db:
        assert len(list(await db.scalars(select(KnowledgeDoc)))) == 2


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("xl/vbaProject.bin", b"macro"),
        (
            "_rels/.rels",
            b'<Relationships><Relationship TargetMode="External" Target="https://unused.invalid"/></Relationships>',
        ),
        ("xl/sharedStrings.xml", b'<!DOCTYPE s [<!ENTITY x "private">]><s/>'),
    ],
)
def test_unsafe_sheet(tmp_path, test_settings, name, data):
    path = tmp_path / "sheet.xlsx"
    path.write_bytes(book(row(1)))
    with ZipFile(path, "a") as z:
        z.writestr(name, data)
    with pytest.raises(ValueError):
        unpack([(path.name, path)], tmp_path, test_settings)


async def test_resume_and_ownership(api, db_manager):
    c, app, s = api
    req = dict(
        idempotency_key="repeat",
        source_kind="MULTI_PDF",
        files=[dict(filename="a.pdf", size_bytes=5)],
        chunk_size=3,
    )
    uid = (await c.post(ROOT, json=req)).json()["session_uid"]
    url = ROOT + "/" + uid
    assert (await c.post(ROOT, json=req)).json()["session_uid"] == uid
    assert (
        await c.put(url + "/chunks/0", data={"file_index": 0}, files={"chunk": b"abc"})
    ).status_code == 200
    app.state.batch_imports = BatchImportManager(db_manager, s)
    assert (await c.get(url)).json()["files"][0]["received_chunks"] == [0]
    assert (await c.post(url + "/finalize")).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        2, "other", "Other", UserRole.DOCTOR, None
    )
    assert (await c.get(url)).status_code == 404
    assert (await c.post(url + "/cancel")).status_code == 404
    assert (await c.get(ROOT)).json()["total"] == 0


async def test_interval_flush_and_encrypted_file(api, monkeypatch):
    c, app, _ = api
    encrypted = sample_pdf().replace(b"/Root 1 0 R", b"/Root 1 0 R/Encrypt 1 0 R")
    url, b = await upload(c, [("a.pdf", pdf(1)), ("b.pdf", pdf(2)), ("c.pdf", encrypted)])
    assert b["items"][2]["preview_status"] == "PARSE_FAILED"
    manager = app.state.batch_imports
    flushed = []
    original = manager.flush

    async def observe(items):
        flushed.append(len(items))
        await original(items)

    monkeypatch.setattr(manager, "flush", observe)
    await submit(api, url, [1, 2])
    assert flushed == [2]
