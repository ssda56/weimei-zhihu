"""Offline synthetic bundles only. SQLite tests do not exercise MySQL row locking."""

import hashlib
import io
import json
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
from app.services.rag.medcite_parser import probe_pdf, unpack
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


async def upload(c, files, kind="MULTI_PDF", split=False, wait=True):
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
    body = res.json()
    if not wait:
        return url, body
    manager = c._transport.app.state.batch_imports
    task = manager.tasks.get(body["session_uid"])
    if task is not None:
        await task
    body = (await c.get(url)).json()
    return url, body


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


async def test_p1_12_preview_exposes_conflict_kinds_and_safe_attachments(api):
    c, _, _ = api
    weak = list(row(1, "one.pdf"))
    weak[1] = ""
    rows = (
        tuple(weak),
        row(2, "three.pdf"),
        row(3, "broken.pdf"),
    )
    entries = [
        ("records.xlsx", book(*rows)),
        ("one.pdf", pdf(1)),
        ("three.pdf", pdf(3)),
        ("broken.pdf", b"%PDF-bad"),
        ("unknown.pdf", sample_pdf()),
    ]
    url, b = await upload(c, [("docs.zip", archive(entries))], "MEDCITE_ZIP")
    items = b["items"]
    assert [i["conflict_kind"] for i in items] == [
        "WEAK_MATCH",
        "IDENTITY_CONFLICT",
        "CORRUPT_ATTACHMENT",
        "MISSING_IDENTITY",
    ]
    assert [i["preview_status"] for i in items] == [
        "NEEDS_CONFIRM",
        "NEEDS_CONFIRM",
        "PARSE_FAILED",
        "NEEDS_CONFIRM",
    ]
    assert items[1]["identity_conflict"] is True and items[0]["identity_conflict"] is False
    assert items[1]["attachment_doi"] == "10.1234/abc3"
    assert items[1]["attachment_title"] == "Paper 3"
    assert items[0]["attachment_doi"] == "10.1234/abc1"

    assert set(b["attachments"][0]) == {
        "key",
        "filename",
        "doi",
        "title",
        "assigned_item_id",
    }
    by_name = {a["filename"]: a for a in b["attachments"]}
    assert set(by_name) == {"one.pdf", "three.pdf", "broken.pdf", "unknown.pdf"}
    assert by_name["one.pdf"]["assigned_item_id"] == 1
    assert by_name["unknown.pdf"]["assigned_item_id"] == 4
    safe = str(b["attachments"]) + str(items[0]["available_attachments"])
    for leaked in ("local_file", "entry0", "tmp", "uploads"):
        assert leaked not in safe
    assert all(item["available_attachments"] for item in items)
    assert all(
        a["key"] and "filename" in a for item in items for a in item["available_attachments"]
    )


async def test_p1_12_identity_conflict_is_skipped_even_with_confirm_and_others_continue(
    api, db_manager
):
    c, app, _ = api
    entries = [
        ("records.xlsx", book(row(1, "one.pdf"), row(2, "three.pdf"))),
        ("one.pdf", pdf(1)),
        ("three.pdf", pdf(3)),
    ]
    url, b = await upload(c, [("docs.zip", archive(entries))], "MEDCITE_ZIP")
    assert b["items"][1]["conflict_kind"] == "IDENTITY_CONFLICT"
    response = await c.post(
        url + "/submit",
        json={
            "items": [
                {"item_id": 1, "selected": True, "allow_upgrade": True},
                {"item_id": 2, "selected": True, "confirm_attachment": True, "allow_upgrade": True},
            ]
        },
    )
    assert response.status_code == 200, response.text
    task = app.state.batch_imports.tasks.get(b["session_uid"])
    if task is not None:
        await task
    result = (await c.get(url)).json()
    assert result["imported_count"] == 1 and result["skipped_count"] == 1
    assert result["items"][0]["status"] == "IMPORTED"
    assert result["items"][1]["status"] == "SKIPPED"
    assert "身份冲突" in result["items"][1]["error"]
    async with db_manager.sessionmaker() as db:
        docs = list(await db.scalars(select(KnowledgeDoc)))
        assert len(docs) == 1 and docs[0].doi_normalized == "10.1234/abc1"


async def test_p1_12_patch_use_attachment_identity_detach_and_rebind(api):
    c, _, _ = api
    conflict_row = list(row(2, "three.pdf"))
    conflict_row[5] = ""
    conflict_row = tuple(conflict_row)
    url, b = await upload(
        c,
        [
            (
                "docs.zip",
                archive(
                    [
                        ("records.xlsx", book(conflict_row)),
                        ("three.pdf", pdf(3)),
                    ]
                ),
            )
        ],
        "MEDCITE_ZIP",
    )
    item = b["items"][0]
    assert item["conflict_kind"] == "IDENTITY_CONFLICT" and item["identity_conflict"]
    attachment_key = b["attachments"][0]["key"]
    path = url + "/items/" + str(item["item_id"])

    adopted = await c.patch(path, json={"use_attachment_identity": True})
    assert adopted.status_code == 200, adopted.text
    detail = adopted.json()
    view = detail["items"][0]
    assert view["doi_normalized"] == "10.1234/abc3"
    assert view["title"] == "Paper 3"
    assert view["conflict_kind"] == "NONE" and not view["identity_conflict"]
    assert view["preview_status"] == "READY_FULLTEXT" and view["selected"] is True
    assert detail["summary"]["needs_confirm"] == 0
    assert detail["summary"]["ready_fulltext"] == 1
    assert view["attachment_doi"] == "10.1234/abc3"
    assert view["attachment_title"] == "Paper 3"

    detached = await c.patch(path, json={"detach_attachment": True})
    assert detached.status_code == 200, detached.text
    detail = detached.json()
    view = detail["items"][0]
    assert view.get("attachment_key") is None and "local_file" not in view
    assert view["conflict_kind"] == "NONE" and not view["identity_conflict"]
    assert view["preview_status"] == "MISSING_ATTACHMENT"
    assert detail["summary"]["missing_attachment"] == 1
    assert detail["attachments"][0]["assigned_item_id"] is None
    assert detail["items"][0]["available_attachments"][0]["key"] == attachment_key

    rebound = await c.patch(path, json={"attachment_key": attachment_key})
    assert rebound.status_code == 200, rebound.text
    detail = rebound.json()
    view = detail["items"][0]
    assert view["attachment_key"] == attachment_key
    assert view["conflict_kind"] == "NONE" and view["preview_status"] == "READY_FULLTEXT"
    assert detail["attachments"][0]["assigned_item_id"] == 1


async def test_p1_12_patch_manual_identity_edit_rechecks_library_dedupe(api, db_manager):
    from app.services.rag.ingestion import DocumentMetadata, ingest_document

    c, _, s = api
    async with db_manager.sessionmaker() as db:
        existing = await ingest_document(
            db,
            filename="library.md",
            content_bytes=b"Existing library content",
            settings=s,
            metadata=DocumentMetadata(
                title="Library target",
                doi_or_ref="10.1234/librarytarget18",
                pmid="99182736",
            ),
        )
    conflict_row = list(row(2, "three.pdf"))
    conflict_row[5] = ""
    conflict_row = tuple(conflict_row)
    url, b = await upload(
        c,
        [
            (
                "docs.zip",
                archive(
                    [
                        ("records.xlsx", book(conflict_row)),
                        ("three.pdf", pdf(3)),
                    ]
                ),
            )
        ],
        "MEDCITE_ZIP",
    )
    path = url + "/items/" + str(b["items"][0]["item_id"])
    edited = await c.patch(
        path,
        json={
            "detach_attachment": True,
            "title": "Library target",
            "doi_normalized": "10.1234/librarytarget18",
        },
    )
    assert edited.status_code == 200, edited.text
    detail = edited.json()
    assert detail["items"][0]["preview_status"] == "DUPLICATE_IN_LIBRARY"
    assert detail["items"][0]["doc_id"] == existing.doc_id
    assert detail["summary"]["duplicate_in_library"] == 1


async def test_p1_12_patch_requires_preview_state_doctor_and_valid_attachment(api):
    c, app, _ = api
    conflict_row = list(row(2, "three.pdf"))
    conflict_row[5] = ""
    conflict_row = tuple(conflict_row)
    url, b = await upload(
        c,
        [
            (
                "docs.zip",
                archive(
                    [
                        ("records.xlsx", book(conflict_row)),
                        ("three.pdf", pdf(3)),
                    ]
                ),
            )
        ],
        "MEDCITE_ZIP",
    )
    path = url + "/items/" + str(b["items"][0]["item_id"])
    assert (await c.patch(path, json={"attachment_key": "missing-key"})).status_code == 422
    original = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        1, "test", "Patient", UserRole.PATIENT, 1
    )
    try:
        denied = await c.patch(path, json={"title": "should not edit"})
        assert denied.status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = original
    cancelled = await c.post(url + "/cancel")
    assert cancelled.status_code == 200
    assert (await c.patch(path, json={"title": "after cancel"})).status_code == 409


@pytest.mark.parametrize(
    ("meta_doi", "text", "expected"),
    [
        (
            "https://doi.org/10.1234/Meta.ABC",
            "Article body DOI: 10.9999/bodyhead\nReferences\n1. Ref DOI: 10.8888/refonly.",
            "10.1234/meta.abc",
        ),
        (
            "",
            "Abstract text DOI: 10.9999/BODYHEAD.\nBibliography\n1. Ref 10.8888/refonly",
            "10.9999/bodyhead",
        ),
        ("", "Body no DOI\n参考文献\n1. 文献 DOI: 10.8888/refonly", None),
    ],
)
def test_p1_12_probe_pdf_prefers_metadata_and_ignores_reference_doi(
    tmp_path, test_settings, monkeypatch, meta_doi, text, expected
):
    path = tmp_path / "probe.pdf"
    path.write_bytes(b"%PDF-1.4 probe")
    payload = {"meta": {"DOI": meta_doi, "Title": "PDF Title"}, "text": text, "pages": 2}
    monkeypatch.setattr(
        "app.services.rag.medcite_parser.pdf_text",
        lambda _path, _settings, _probe=False: json.dumps(payload),
    )
    result = probe_pdf(path, "probe.pdf", test_settings)
    assert result["doi_normalized"] == expected


async def test_p1_12_patch_recomputes_batch_duplicate_and_attachment_ownership(api):
    c, _, _ = api
    entries = [
        ("records.xlsx", book(row(1, "one.pdf"), row(2, "two.pdf"))),
        ("one.pdf", pdf(1)),
        ("two.pdf", pdf(2)),
    ]
    url, b = await upload(c, [("docs.zip", archive(entries))], "MEDCITE_ZIP")
    assert [i["preview_status"] for i in b["items"]] == ["READY_FULLTEXT", "READY_FULLTEXT"]
    keys = {a["filename"]: a["key"] for a in b["attachments"]}

    duplicate = await c.patch(
        url + "/items/2",
        json={"detach_attachment": True, "doi_normalized": "10.1234/abc1"},
    )
    assert duplicate.status_code == 200, duplicate.text
    detail = duplicate.json()
    assert detail["items"][1]["preview_status"] == "DUPLICATE_IN_BATCH"
    assert detail["summary"]["duplicate_in_batch"] == 1
    assert detail["summary"]["ready_fulltext"] == 1

    # Start from a fresh preview, then move item 1 onto the attachment of item 2.
    url, b = await upload(c, [("docs.zip", archive(entries))], "MEDCITE_ZIP")
    keys = {a["filename"]: a["key"] for a in b["attachments"]}
    moved = await c.patch(url + "/items/1", json={"attachment_key": keys["two.pdf"]})
    assert moved.status_code == 200, moved.text
    detail = moved.json()
    assert detail["items"][0]["conflict_kind"] == "IDENTITY_CONFLICT"
    assert detail["items"][1]["preview_status"] == "MISSING_ATTACHMENT"
    assignments = {a["key"]: a["assigned_item_id"] for a in detail["attachments"]}
    assert assignments[keys["two.pdf"]] == 1
    assert assignments[keys["one.pdf"]] is None


async def test_p1_11_batch_metadata_only_to_abstract_upgrade_is_allowed(api, db_manager):
    c, _, s = api
    async with db_manager.sessionmaker() as db:
        old = await ingest_document(
            db,
            filename="metadata.txt",
            content_bytes=b"unused",
            settings=s,
            metadata=DocumentMetadata(
                title="Original Metadata",
                pmid="2",
                title_zh="人工维护元数据",
                source_type="GUIDELINE",
                evidence_level="LEVEL_1A",
                wound_tags=["LACS"],
                content_scope="METADATA_ONLY",
            ),
        )
    url, b = await upload(c, [("list.xlsx", book(row(2)))], "EXCEL_LIST")
    assert b["summary"]["upgradable_metadata"] == 1
    assert b["items"][0]["preview_status"] == "UPGRADABLE_METADATA"
    result = await submit(
        api, url, [1], import_mode="PREFER_FULLTEXT", enrich_missing_fulltext=True
    )
    assert result["upgraded_count"] == 1
    assert result["items"][0]["status"] == "UPGRADED"
    assert result["items"][0]["content_scope"] == "ABSTRACT_ONLY"
    assert result["items"][0]["doc_id"] == old.doc_id
    async with db_manager.sessionmaker() as db:
        doc = await db.get(KnowledgeDoc, old.doc_id, populate_existing=True)
        assert doc.content_scope == "ABSTRACT_ONLY"
        assert doc.title_zh == "人工维护元数据"
        assert doc.source_type == "GUIDELINE" and doc.evidence_level == "LEVEL_1A"


async def test_p1_14_two_managers_chunk_progress_is_database_backed(api, db_manager):
    import asyncio

    from app.models import RagImportChunk

    c, _, s = api
    init = await c.post(
        ROOT,
        json={
            "source_kind": "MULTI_PDF",
            "chunk_size": 3,
            "files": [{"filename": "a.pdf", "size_bytes": 5}],
        },
    )
    uid = init.json()["session_uid"]
    url = ROOT + "/" + uid

    class Part:
        def __init__(self, body: bytes):
            self.file = io.BytesIO(body)

    first = BatchImportManager(db_manager, s)
    second = BatchImportManager(db_manager, s)
    assert first.worker_id != second.worker_id
    await asyncio.gather(
        first.chunk(1, uid, 0, 0, Part(b"abc"), None),
        second.chunk(1, uid, 1, 0, Part(b"de"), None),
    )
    body = (await c.get(url)).json()
    assert body["files"][0]["received_chunks"] == [0, 1]
    await first.chunk(1, uid, 0, 0, Part(b"abc"), None)
    async with db_manager.sessionmaker() as db:
        rows = list(
            await db.scalars(select(RagImportChunk).where(RagImportChunk.session_uid == uid))
        )
    assert len(rows) == 2
    assert sorted(row.chunk_index for row in rows) == [0, 1]


async def test_p1_15_lease_claim_blocks_active_worker_and_expired_takeover(api, db_manager):
    from datetime import timedelta

    from app.models.base import now_mysql_naive

    c, _, s = api
    init = await c.post(
        ROOT,
        json={
            "source_kind": "MULTI_PDF",
            "files": [{"filename": "a.pdf", "size_bytes": 5}],
            "chunk_size": 5,
        },
    )
    uid = init.json()["session_uid"]
    first = BatchImportManager(db_manager, s)
    second = BatchImportManager(db_manager, s)
    other = BatchImportManager(db_manager, s)
    assert await first._claim(uid, ("UPLOADING",), "PARSING") is True
    assert await second._claim(uid, ("PARSING",), "PARSING") is False
    await other.recover()
    assert uid not in other.tasks
    async with db_manager.sessionmaker() as db:
        row = await db.get(RagImportSession, uid)
        assert row is not None
        row.lease_expires_at = now_mysql_naive() - timedelta(seconds=1)
        await db.commit()
    await other.recover()
    task = other.tasks.get(uid)
    assert task is not None
    await task
    async with db_manager.sessionmaker() as db:
        row = await db.get(RagImportSession, uid, populate_existing=True)
        assert row is not None and row.lease_owner is None and row.lease_expires_at is None
        assert row.status == "FAILED" and row.data["retry_target"] == "PARSING"


async def test_p1_16_cleanup_expired_protects_live_leases_and_orphans_inside_root(api, db_manager):
    import os
    import time
    from datetime import timedelta

    from app.models.base import now_mysql_naive

    c, app, s = api
    req = {
        "source_kind": "MULTI_PDF",
        "files": [{"filename": "a.pdf", "size_bytes": 5}],
        "chunk_size": 5,
    }
    expired_id = (await c.post(ROOT, json=req)).json()["session_uid"]
    protected_id = (await c.post(ROOT, json=req)).json()["session_uid"]
    fresh_id = (await c.post(ROOT, json=req)).json()["session_uid"]
    manager = app.state.batch_imports
    now = now_mysql_naive()
    async with db_manager.sessionmaker() as db:
        expired = await db.get(RagImportSession, expired_id)
        protected = await db.get(RagImportSession, protected_id)
        assert expired is not None and protected is not None
        expired.status = "FAILED"
        expired.expires_at = now - timedelta(hours=1)
        protected.status = "PARSING"
        protected.expires_at = now - timedelta(hours=1)
        protected.lease_owner = "another-live-worker"
        protected.lease_expires_at = now + timedelta(hours=1)
        await db.commit()
    root = s.rag_batch_tmp_dir
    old_orphan = root / "orphan-old"
    new_orphan = root / "orphan-new"
    old_orphan.mkdir(parents=True)
    (old_orphan / "junk.txt").write_text("x", encoding="utf-8")
    new_orphan.mkdir()
    old = time.time() - 2 * 24 * 3600
    os.utime(old_orphan, (old, old))
    os.utime(old_orphan / "junk.txt", (old, old))

    expired_now = await manager.cleanup_expired()
    assert expired_id in expired_now
    body = (await c.get(ROOT + "/" + expired_id)).json()
    assert body["status"] == "EXPIRED"
    assert not manager.folder(expired_id).exists()
    assert manager.folder(protected_id).exists()
    assert manager.folder(fresh_id).exists()
    assert not old_orphan.exists() and new_orphan.exists()
    async with db_manager.sessionmaker() as db:
        protected = await db.get(RagImportSession, protected_id, populate_existing=True)
        fresh = await db.get(RagImportSession, fresh_id, populate_existing=True)
        expired = await db.get(RagImportSession, expired_id, populate_existing=True)
        assert protected is not None and protected.status == "PARSING"
        assert fresh is not None and fresh.status == "UPLOADING"
        assert expired is not None and expired.status == "EXPIRED"


async def test_p1_17_finalize_returns_parsing_snapshot_then_stages_and_counts_align(
    api, monkeypatch
):
    import asyncio
    import threading

    from app.services.rag import batch_importer as bi

    c, app, s = api
    await c.get(ROOT)
    manager = app.state.batch_imports
    seen: list[tuple[str, int, int]] = []
    original_progress = manager._set_parse_progress

    async def capture(uid, stage, completed=0, total=0):
        seen.append((stage, completed, total))
        await original_progress(uid, stage, completed, total)

    monkeypatch.setattr(manager, "_set_parse_progress", capture)
    original_probe = bi.probe_pdf
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original_probe(*args, **kwargs)

    monkeypatch.setattr(bi, "probe_pdf", slow_probe)
    url, initial = await upload(c, [("a.pdf", pdf(1)), ("b.pdf", pdf(2))], wait=False)
    assert initial["status"] == "PARSING"
    assert initial["parse_progress"]["stage"] == "ASSEMBLING"
    assert initial["selected_items"] == initial["total_items"] == initial["completed_items"] == 0
    await asyncio.to_thread(entered.wait, 5)
    visible = (await c.get(url)).json()
    progress = visible["parse_progress"]
    assert visible["status"] == "PARSING" and progress["stage"] == "PROBING_PDF"
    assert progress["completed"] == 0 and progress["total"] == 2
    release.set()
    task = manager.tasks.get(initial["session_uid"])
    assert task is not None
    await task
    final = (await c.get(url)).json()
    assert final["status"] == "PREVIEW"
    assert final["parse_progress"]["stage"] == "AWAITING_CONFIRM"
    assert final["total_items"] == 2 and final["selected_items"] == 0
    names = [stage for stage, _, _ in seen]
    for required in (
        "ASSEMBLING",
        "EXTRACTING",
        "PARSING_EXCEL",
        "PROBING_PDF",
        "MATCHING",
        "DEDUPLICATING",
    ):
        assert required in names
    assert ("PROBING_PDF", 1, 2) in seen and ("PROBING_PDF", 2, 2) in seen

    queued = await c.post(
        url + "/submit",
        json={"items": [{"item_id": 1, "selected": True}, {"item_id": 2, "selected": True}]},
    )
    assert queued.status_code == 200, queued.text
    snapshot = queued.json()
    assert snapshot["status"] == "QUEUED" and snapshot["selected_items"] == 2
    task = manager.tasks.get(initial["session_uid"])
    assert task is not None
    await task
    final = (await c.get(url)).json()
    assert final["completed_items"] == final["selected_items"] == 2
    assert final["completed_items"] == (
        final["imported_count"]
        + final["upgraded_count"]
        + final["skipped_count"]
        + final["failed_count"]
    )
    listing = (await c.get(ROOT)).json()["items"]
    listed = next(item for item in listing if item["session_uid"] == initial["session_uid"])
    for key in (
        "total_items",
        "selected_items",
        "completed_items",
        "imported_count",
        "upgraded_count",
        "skipped_count",
        "failed_count",
    ):
        assert listed[key] == final[key]


async def test_p1_17_parse_failure_retry_target_and_retry_success(api, monkeypatch):
    from app.services.rag import batch_importer as bi

    c, app, _ = api
    await c.get(ROOT)
    original = bi.unpack

    def broken(*args, **kwargs):
        raise ValueError("broken bundle")

    monkeypatch.setattr(bi, "unpack", broken)
    url, failed = await upload(c, [("a.pdf", pdf(1))])
    assert failed["status"] == "FAILED"
    assert failed["retry_target"] == "PARSING" and failed["parse_progress"] is None
    monkeypatch.setattr(bi, "unpack", original)
    retried = await c.post(url + "/retry")
    assert retried.status_code == 200, retried.text
    snapshot = retried.json()
    assert snapshot["status"] == "PARSING"
    task = app.state.batch_imports.tasks.get(failed["session_uid"])
    assert task is not None
    await task
    final = (await c.get(url)).json()
    assert final["status"] == "PREVIEW" and final["retry_target"] is None
    assert final["summary"]["total"] == 1


async def test_p1_17_cancel_parsing_clears_progress_and_lease(api, monkeypatch):
    import asyncio
    import threading

    from app.services.rag import batch_importer as bi

    c, app, _ = api
    await c.get(ROOT)
    original_probe = bi.probe_pdf
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original_probe(*args, **kwargs)

    monkeypatch.setattr(bi, "probe_pdf", slow_probe)
    url, initial = await upload(c, [("a.pdf", pdf(1))], wait=False)
    uid = initial["session_uid"]
    await asyncio.to_thread(entered.wait, 5)
    cancel_task = asyncio.create_task(c.post(url + "/cancel"))
    await asyncio.sleep(0.05)
    release.set()
    response = await cancel_task
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "CANCELLED"
    assert body["parse_progress"] is None and body["retry_target"] is None
    assert app.state.batch_imports.tasks.get(uid) is None
