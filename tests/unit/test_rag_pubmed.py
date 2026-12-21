"""Offline NCBI and lifecycle tests. No external requests or MySQL connections."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select
from test_ai_verifier_precision import gt as gt

from app.api.deps import get_current_user
from app.core.security import TokenPayload, UserRole
from app.main import create_app
from app.models import AiReport, KnowledgeChunk, KnowledgeDoc, User, Wound
from app.services.ai.orchestrator import generate_and_persist_report, list_wound_reports
from app.services.ai.schemas import DraftClaim, StructuredClinicalDraft
from app.services.ai.verifier import verify_clinical_draft
from app.services.rag import retrieve_evidence
from app.services.rag.pubmed_classifier import classify
from app.services.rag.pubmed_client import PubMedClient, PubMedError, _xml, clear_fulltext_cache
from app.services.rag.pubmed_query import (
    clear_translation_cache,
    identifier,
    links,
    translate_query,
)
from app.services.rag.schemas import PubMedArticle
from app.services.seed_service import seed_demo_data_if_empty


@pytest.fixture(autouse=True)
def isolated_fulltext():
    clear_fulltext_cache()
    yield
    clear_fulltext_cache()


def article(uid):
    abstract = (
        f"""<Abstract><AbstractText Label="METHODS">Biofilm {uid}</AbstractText>
    <AbstractText Label="RESULTS">清创促进愈合 {uid}</AbstractText></Abstract>"""
        if uid != "3"
        else ""
    )
    doi = "2" if uid == "5" else uid
    return f"""<PubmedArticle><MedlineCitation><PMID>{uid}</PMID><Article>
    <ArticleTitle>Diabetic <i>foot</i> wound {uid}</ArticleTitle>
    <Journal><Title>Wound Journal</Title><ISOAbbreviation>WJ</ISOAbbreviation>
    <JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>
    {abstract}<AuthorList><Author><LastName>Lin</LastName><ForeName>Wei</ForeName></Author>
    <Author><CollectiveName>Review Group</CollectiveName></Author></AuthorList>
    <PublicationTypeList><PublicationType>Randomized Controlled Trial</PublicationType>
    </PublicationTypeList></Article><MeshHeadingList><MeshHeading>
    <DescriptorName>Biofilms</DescriptorName></MeshHeading></MeshHeadingList>
    </MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="pmc">PMC{uid}</ArticleId>
    <ArticleId IdType="doi">10.1234/ABC{doi}</ArticleId></ArticleIdList>
    </PubmedData></PubmedArticle>"""


def jats(uid, lic="https://creativecommons.org/licenses/by/4.0/", body=True):
    text = (
        f"<body><sec><title>Methods</title><p>Full text 清创 {uid}</p></sec></body>" if body else ""
    )
    return f"""<OAI-PMH xmlns="urn:oai"><GetRecord><record><metadata>
    <article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
    <permissions><license xlink:href="{lic}"/></permissions></article-meta></front>
    {text}</article></metadata></record></GetRecord></OAI-PMH>"""


class Server:
    def __init__(self):
        self.full = {"1"}
        self.failed = {"4"}
        self.fetches = []
        self.requests = []

    def __call__(self, req):
        self.requests.append(req)
        p = httpx.QueryParams(req.content.decode()) if req.method == "POST" else req.url.params
        path = req.url.path.rstrip("/").split("/")[-1]
        if req.url.host in {"www.ebi.ac.uk", "doi.org"}:
            return httpx.Response(404)
        if path == "esearch.fcgi":
            return httpx.Response(200, json={"esearchresult": {"count": "2", "idlist": ["1", "2"]}})
        if path == "esummary.fcgi":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "1": {
                            "title": "Paper",
                            "pubdate": "2024 Aug",
                            "articleids": [{"idtype": "pmc", "value": "PMC1"}],
                            "authors": [{"name": "Li"}],
                        }
                    }
                },
            )
        if path == "efetch.fcgi":
            self.fetches.append(p["id"])
            if p["id"] in self.failed:
                return httpx.Response(400)
            records = "".join(article(x) for x in p["id"].split(","))
            return httpx.Response(200, text=f"<PubmedArticleSet>{records}</PubmedArticleSet>")
        if path == "elink.fcgi":
            return httpx.Response(
                200,
                text="""<eLinkResult><LinkSet><IdList><Id>1</Id></IdList>
            <LinkSetDb><Link><Id>11</Id></Link></LinkSetDb></LinkSet></eLinkResult>""",
            )
        if path == "articles":
            return httpx.Response(200, json={"records": [{"pmid": 1, "pmcid": "PMC1"}]})
        assert path == "mh" and p["metadataPrefix"] == "pmc"
        uid = p["identifier"].split(":")[-1]
        if uid in self.full:
            return httpx.Response(200, text=jats(uid))
        if uid == "3":
            return httpx.Response(200, text=jats(uid, body=False))
        return httpx.Response(200, text=jats(uid, "https://example.invalid/copyright"))


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr("app.services.rag.pubmed_client._throttle", AsyncMock())
    return Server()


async def test_six_interfaces(server, test_settings, caplog):
    caplog.set_level(logging.INFO)
    s = test_settings.model_copy(
        update=dict(ncbi_api_key="mock-private-value", ncbi_email="ops@example.invalid")
    )
    c = PubMedClient(s, httpx.MockTransport(server))
    result = await c.esearch("wounds", pub_types=["RCT"], year_from=2015, fulltext_only=True)
    assert result["total"] == 2 and result["pmids"] == ["1", "2"]
    params = httpx.QueryParams(server.requests[0].content.decode())
    assert params["tool"] == s.ncbi_tool and params["email"] == s.ncbi_email
    assert params["api_key"] == s.ncbi_api_key and "free full text" in params["term"]
    assert (await c.esummary(["1"]))[0].year == 2024
    a = (await c.efetch_pubmed(["1"]))[0]
    assert a.authors == ["Wei Lin", "Review Group"] and a.title == "Diabetic foot wound 1"
    assert a.journal_abbr == "WJ" and a.journal == "Wound Journal" and a.year == 2025
    assert a.doi_normalized == "10.1234/abc1" and a.mesh_terms == ["Biofilms"]
    assert "METHODS: Biofilm" in a.abstract and "RESULTS: 清创" in a.abstract
    assert await c.elink_pmc(["1"]) == {"1": "PMC11"}
    assert await c.resolve({"doi": "10.1234/abc1"}) == ["1"]
    assert await c.fetch_pmc_fulltext("PMC1") == ("## Methods\n\nFull text 清创 1", "CC BY")
    assert await c.fetch_pmc_fulltext("PMC2") is None
    assert await c.fetch_pmc_fulltext("PMC3") is None
    assert s.ncbi_api_key not in caplog.text and "Full text 清创" not in caplog.text
    with pytest.raises(PubMedError):
        _xml(b'<!DOCTYPE x [<!ENTITY a "bad">]><x>&a;</x>')


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_oai_slash_redirect(server, test_settings, status):
    legacy = "https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh"
    settings = test_settings.model_copy(update={"ncbi_pmc_oai_base_url": legacy})
    requests = []

    def handle(req):
        requests.append(req)
        if len(requests) == 1:
            assert req.url.path == "/api/oai/v1/mh"
            return httpx.Response(
                status, headers={"Location": req.url.path + "/?" + req.url.query.decode()}
            )
        assert req.url.path == "/api/oai/v1/mh/"
        assert req.url.params == requests[0].url.params
        return server(req)

    result = await PubMedClient(settings, httpx.MockTransport(handle)).inspect_pmc_fulltext("PMC1")
    assert result.available and result.license == "CC BY" and "Full text 清创 1" in result.text
    assert len(requests) == 2


@pytest.mark.parametrize(
    "location",
    [
        "https://pmc.ncbi.nlm.nih.gov.evil.invalid/mh/",
        "//evilncbi.nlm.nih.gov/mh/",
        "http://pmc.ncbi.nlm.nih.gov/mh/",
        "https://ncbi.nlm.nih.gov@evil.invalid/mh/",
        "/mh/?api_key=private",
        "/mh/?token=private",
    ],
)
async def test_oai_unsafe_redirect(server, test_settings, location):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(301, headers={"Location": location})

    settings = test_settings.model_copy(update={"ncbi_api_key": "private"})
    result = await PubMedClient(settings, httpx.MockTransport(handle)).inspect_pmc_fulltext("PMC1")
    assert not result.available and result.reason_code == "SOURCE_UNAVAILABLE"
    assert len(calls) == 1


async def test_legacy_idconv_redirect_preserves_ids(server, test_settings):
    old = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0"
    canonical = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
    settings = test_settings.model_copy(update={"ncbi_idconv_base_url": old})

    def handle(req):
        if req.url.host == "www.ncbi.nlm.nih.gov":
            return httpx.Response(301, headers={"Location": canonical})
        assert str(req.url).split("?")[0] == canonical
        assert req.url.params["ids"] == "PMC1"
        return server(req)

    client = PubMedClient(settings, httpx.MockTransport(handle))
    assert await client.resolve({"pmcid": "PMC1"}) == ["1"]


async def test_redirect_limit_and_post_credentials(server, test_settings):
    calls = []

    def handle(req):
        calls.append(req)
        assert req.method == "POST" and "private" not in str(req.url)
        assert httpx.QueryParams(req.content.decode())["api_key"] == "private"
        return httpx.Response(302, headers={"Location": "https://ncbi.nlm.nih.gov/loop"})

    settings = test_settings.model_copy(update={"ncbi_api_key": "private"})
    with pytest.raises(PubMedError):
        await PubMedClient(settings, httpx.MockTransport(handle)).esearch("wound")
    assert len(calls) == 3


async def test_backoff(test_settings):
    statuses = iter([429, 503, 200])

    def handler(req):
        return httpx.Response(next(statuses), json={"esearchresult": {"count": 0, "idlist": []}})

    with (
        patch("app.services.rag.pubmed_client._throttle", new_callable=AsyncMock) as limit,
        patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
    ):
        c = PubMedClient(test_settings, httpx.MockTransport(handler))
        await c.esearch("wound")
        assert [x.args[0] for x in limit.await_args_list] == [1 / 3] * 3
        assert [x.args[0] for x in sleep.await_args_list] == [0.5, 1]

        def timeout(req):
            raise httpx.ReadTimeout("offline")

        with pytest.raises(PubMedError):
            await PubMedClient(
                test_settings.model_copy(update={"ncbi_api_key": "mock"}),
                httpx.MockTransport(timeout),
            ).esearch("wound")
        assert limit.await_count == 6 and limit.await_args.args == (1 / 8,)


async def test_translation(test_settings):
    q = await translate_query("糖尿病足纳米酶抗菌促愈", test_settings, use_ai=True)
    assert q.translation_mode == "dictionary_mesh" and q.translated_query.count(" AND ") == 2
    assert all(x in q.translated_query for x in ("Diabetic Foot", "Nanozyme", "Wound Healing"))
    assert (await translate_query("wound", test_settings)).translation_mode == "passthrough_english"
    for prompt in (
        "38412345",
        "PMID: 38412345",
        "https://pubmed.ncbi.nlm.nih.gov/38412345/",
        "PMC10987654",
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC10987654/",
        "10.1038/s41467-025-12345-6",
        "https://doi.org/10.1234/ABC",
    ):
        assert (
            await translate_query(prompt, test_settings)
        ).translation_mode == "direct_identifier"
    assert identifier("doi:10.1234/ABC") == {"doi": "10.1234/abc"}
    assert not any(links("0", "PMC../1", "10.1234/a?token").values())
    s = test_settings.model_copy(
        update={"ai_api_key": "mock", "ai_base_url": "https://mock.invalid"}
    )
    for answer, mode in [('("wound"[Mesh])', "ai_assisted"), ("(invalid", "dictionary_mesh")]:
        clear_translation_cache()

        def llm(req, output=answer):
            return httpx.Response(200, json={"choices": [{"message": {"content": output}}]})

        result = await translate_query(
            "糖尿病足外泌体", s, use_ai=True, transport=httpx.MockTransport(llm)
        )
        assert result.translation_mode == mode


@pytest.mark.parametrize(
    ("kind", "code", "level"),
    [
        ("Practice Guideline", "CLINICAL_GUIDELINE", "LEVEL_1A"),
        ("Meta-Analysis", "META_ANALYSIS", "LEVEL_1A"),
        ("Systematic Review", "SYSTEMATIC_REVIEW", "LEVEL_1A"),
        ("Randomized Controlled Trial", "RCT", "LEVEL_2"),
        ("Cohort Study", "OBSERVATIONAL_STUDY", "LEVEL_2"),
        ("Animals", "ANIMAL_STUDY", "PRECLINICAL"),
        ("In vitro", "IN_VITRO_STUDY", "PRECLINICAL"),
        ("Unspecified", "OTHER", "LEVEL_2"),
    ],
)
def test_classifier(kind, code, level):
    hint = classify(PubMedArticle(pmid="1", title="MRSA diabetic foot", publication_types=[kind]))
    assert (hint.study_type_code, hint.suggested_evidence_level) == (code, level)
    assert set(hint.suggested_wound_tags) == {"DRUG_RESISTANT", "DIABETIC_FOOT"}
    assert "人工复核" in hint.caution_note


@pytest.fixture
async def api(server, db_manager, test_settings):
    await seed_demo_data_if_empty(db_manager, test_settings)
    async with db_manager.sessionmaker() as db:
        user = await db.scalar(select(User).where(User.role == "DOCTOR"))
        doctor = TokenPayload(user.id, user.username, user.full_name, UserRole.DOCTOR, None)
    app = create_app(test_settings, db_manager)
    app.state.pubmed_transport = httpx.MockTransport(server)
    app.dependency_overrides[get_current_user] = lambda: doctor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/rag/"
    ) as c:
        yield c, app, doctor
    await app.state.rag_jobs.close()


async def wait_job(c, job):
    async with asyncio.timeout(10):
        while True:
            r = await c.get("pubmed/import-jobs/" + job)
            assert r.status_code == 200
            if r.json()["status"] in {"COMPLETED", "FAILED"}:
                return r.json()
            await asyncio.sleep(0.01)


async def submit(c, *ids, background=False):
    items = [
        {
            "pmid": uid,
            "source_type": "GUIDELINE",
            "evidence_level": "LEVEL_1A",
            "wound_tags": ["LACS"],
        }
        for uid in ids
    ]
    r = await c.post("pubmed/import", json={"items": items, "async_mode": background})
    assert r.status_code == (202 if background else 200), r.text
    return await wait_job(c, r.json()["job_id"]) if background else r.json()


async def test_jobs_and_roles(api, server, db_manager):
    c, app, doctor = api
    payload = {"query": "糖尿病足"}
    assert (await c.post("pubmed/translate-query", json=payload)).status_code == 200
    status = await c.post("pubmed/search", json=payload)
    assert status.json()["items"][0]["local_status"] == "NOT_IMPORTED"
    batch = await submit(c, "1", "2", "3", "4", background=True)
    assert batch["failed"] == 1 and batch["completed"] == 4
    assert [i["content_scope"] for i in batch["items"]] == [
        "FULL_TEXT",
        "ABSTRACT_ONLY",
        "METADATA_ONLY",
        None,
    ]
    assert batch["items"][0]["fulltext_license"] == "CC BY"
    docs = (await c.get("documents", params={"import_batch_id": batch["import_batch_id"]})).json()
    assert len(docs) == 3 and all(
        d["wound_tags"] == ["LACS"]
        and d["source_type"] == "GUIDELINE"
        and d["evidence_level"] == "LEVEL_1A"
        for d in docs
    )
    async with db_manager.sessionmaker() as db:
        chunks = list(
            await db.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.doc_id == batch["items"][2]["doc_id"],
                    KnowledgeChunk.chunk_role == "CHILD",
                )
            )
        )
        assert (
            len(chunks) == 1
            and "仅元数据" in chunks[0].content
            and chunks[0].supported_assertions_json == "[]"
        )
    server.failed.clear()
    server.fetches.clear()
    path = "pubmed/import-jobs/" + batch["job_id"]
    retry = await c.post(path + "/retry")
    assert retry.status_code == 202
    assert (await wait_job(c, retry.json()["job_id"]))["failed"] == 0
    assert server.fetches == ["4"]
    server.requests.clear()
    cached = (await c.post("pubmed/search", json=payload)).json()["items"]
    assert [i["fulltext_status"] for i in cached] == ["VERIFIED", "ABSTRACT_ONLY"]
    assert cached[1]["local_status"] == "IN_LIBRARY"
    assert cached[1]["fulltext_reason_code"] == "LICENSE_ERROR"
    assert cached[0]["fulltext_license"] == "CC BY"
    clear_fulltext_cache()
    hits = (await c.post("pubmed/search", json=payload)).json()["items"]
    assert all(i["fulltext_status"] == "UNVERIFIED" for i in hits)
    assert not any("identifier" in r.url.params for r in server.requests)
    assert [h["local_status"] for h in hits] == ["IN_LIBRARY", "UPGRADABLE_ABSTRACT"]
    assert all(i["status"] == "DUPLICATE" for i in (await submit(c, "1", "5"))["items"])
    server.full.add("2")
    upgraded = (await submit(c, "2"))["items"][0]
    key = upgraded["doc_id"]
    assert upgraded["status"] == "UPGRADED" and key == batch["items"][1]["doc_id"]
    clear_fulltext_cache()
    server.full.remove("2")
    existing = (await submit(c, "2"))["items"][0]
    assert existing["content_scope"] == "FULL_TEXT" and existing["fulltext_license"] == "CC BY"
    assert existing["doc_id"] == key and existing["fulltext_reason"]
    assert (await c.delete(f"documents/{key}")).status_code == 200
    assert (await submit(c, "2"))["items"][0]["status"] == "IN_TRASH"
    assert (await c.post("pubmed/search", json=payload)).json()["items"][1][
        "local_status"
    ] == "IN_TRASH"
    count = len(server.requests)
    for private in ("患者 张三 住院号123456", "patient_id=851", "MRN: 123"):
        assert (await c.post("pubmed/search", json={"query": private})).status_code == 422
    app.dependency_overrides[get_current_user] = lambda: TokenPayload(
        2, "pat", "李", UserRole.PATIENT, 1
    )
    for url, data in [
        ("pubmed/translate-query", payload),
        ("pubmed/search", payload),
        ("pubmed/verify-fulltext", {"items": [{"pmid": "1"}]}),
        ("pubmed/import", {"items": [{"pmid": "1"}]}),
        (path + "/retry", {}),
    ]:
        assert (await c.post(url, json=data)).status_code == 403
    assert (await c.get(path)).status_code == 403 and len(server.requests) == count
    assert all(
        doctor.username not in str(r.url) and doctor.username.encode() not in r.content
        for r in server.requests
    )


async def test_citations_and_offline(api, server, db_manager, test_settings, gt):
    c, app, doctor = api
    key = (await submit(c, "2"))["items"][0]["doc_id"]
    async with db_manager.sessionmaker() as db:
        hits = await retrieve_evidence(db, query="Biofilm", settings=test_settings)
        ev = next(h for h in hits if h.doc_id == key)
        assert ev.content_scope == "ABSTRACT_ONLY" and ev.source_origin == "PUBMED_API"
        assert ev.pubmed_url == "https://pubmed.ncbi.nlm.nih.gov/2/"
        assert ev.pmc_url.endswith("/PMC2/") and ev.doi_url.endswith("/10.1234/abc2")
        assert ev.authors == ["Wei Lin", "Review Group"] and ev.journal == "Wound Journal"
        gt.evidences = [ev]

        def verify(text):
            claim = DraftClaim(
                statement=text, claim_type="CARE_ADVICE", citation_ids=[ev.citation_id]
            )
            return verify_clinical_draft(
                StructuredClinicalDraft(claims=[claim], summary_md=text), gt
            )

        result = verify("建议评估清创需求。")
        assert "仅摘要" in result.verified_markdown and "数据局限提示" in result.verified_markdown
        assert "仅摘要" not in verify("全文显示需要清创。").verified_markdown
        assert verify("全文显示需要清创。").status == "failed"
        gt.evidences = [ev.model_copy(update={"content_scope": "METADATA_ONLY"})]
        assert "仅元数据" in verify("该文献涉及清创。").verified_markdown
        assert verify("研究证明清创有效。").status == "failed"
        wound = await db.scalar(select(Wound))
        snap = json.dumps([ev.model_dump()])
        saved = AiReport(
            wound_id=wound.id,
            wound_stage="A",
            lacs_release_advice="",
            summary_md="历史",
            model_used="offline",
            verification_status="partial",
            citations_json=snap,
        )
        db.add(saved)
        await db.commit()
        for suffix in ("", "/permanent"):
            assert (await c.delete(f"documents/{key}{suffix}")).status_code == 200
            ref = (await list_wound_reports(db, wound.id))[0].model_dump()["citations"][0]
            assert ref["source_removed"] and ref["pmid"] == "2" and ref["journal"] == ev.journal
            await db.refresh(saved)
            assert saved.citations_json == snap
        app.state.pubmed_transport = httpx.MockTransport(lambda req: httpx.Response(400))
        assert (await c.post("pubmed/search", json={"query": "wound"})).status_code == 502
        assert await retrieve_evidence(db, query="糖尿病足", settings=test_settings)
        assert await generate_and_persist_report(
            db_manager, db, wound=wound, doctor=doctor, settings=test_settings
        )


async def test_rebuild_v1_and_metadata_assertions(api, db_manager, tmp_path):
    import sqlite3

    from app.services.rag.bm25_index import MedicalBM25Index
    from app.services.rag.ingestion import rebuild_knowledge_assertions

    c, _, _ = api
    key = (await submit(c, "3"))["items"][0]["doc_id"]
    path = tmp_path / "index.db"
    index = MedicalBM25Index(path)
    index.close()
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE index_meta SET value='1' WHERE key='schema_version'")
    conn.close()
    rebuilt = MedicalBM25Index(path)
    try:
        async with db_manager.sessionmaker() as db:
            await rebuild_knowledge_assertions(db)
            await rebuilt.sync_from_db(db)
            entry = next(row for row, _ in rebuilt.search("Biofilms") if row.doc_id == key)
            assert entry.authors == ["Wei Lin", "Review Group"] and entry.pmid == "3"
            assert entry.content_scope == "METADATA_ONLY" and not entry.supported_assertions
    finally:
        rebuilt.close()


async def test_oai_refusals_and_license_allowlist(test_settings, server):
    for xml, label in [
        ('<OAI-PMH><error code="cannotDisseminateFormat"/></OAI-PMH>', None),
        (jats("1", "https://creativecommons.org.evil.invalid/licenses/by/4.0/"), None),
        (jats("1", "https://creativecommons.org/licenses/by-nc-sa/4.0/"), "CC BY-NC-SA"),
        (jats("1", "https://creativecommons.org/publicdomain/zero/1.0/"), "CC0"),
        (
            "<article><permissions><license>not licensed under CC BY</license></permissions>"
            "<body><p>Private</p></body></article>",
            None,
        ),
        (
            '<article><permissions><license license-type="cc-by"/></permissions>'
            "<body><p>Open</p></body></article>",
            "CC BY",
        ),
    ]:
        clear_fulltext_cache()

        def handle(req, data=xml):
            return httpx.Response(200, text=data)

        client = PubMedClient(test_settings, httpx.MockTransport(handle))
        result = await client.fetch_pmc_fulltext("PMC1")
        assert (result[1] if result else None) == label


async def test_shutdown_wakes_queued_import(api):
    c, app, _ = api

    async def busy(job):
        await asyncio.Event().wait()

    jobs = app.state.rag_jobs
    jobs.submit(busy)
    jobs.submit(busy)
    response = await c.post("pubmed/import", json={"items": [{"pmid": "1"}]})
    assert response.status_code == 202
    await jobs.close()
    batch = await wait_job(c, response.json()["job_id"])
    assert batch["failed"] == 1 and batch["items"][0]["status"] == "FAILED"


@pytest.fixture(autouse=True)
def isolated_translations():
    clear_translation_cache()
    yield
    clear_translation_cache()


@pytest.fixture
def translation_settings(test_settings):
    return test_settings.model_copy(
        update={"ai_api_key": "translation-mock-key", "ai_base_url": "https://mock.invalid"}
    )


def completion(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


async def test_translation_request_and_cache(translation_settings):
    seen = []

    def handle(req):
        data = json.loads(req.content)
        assert set(req.extensions["timeout"].values()) == {15.0}
        assert data["temperature"] == 0.0
        system, user = data["messages"]
        for phrase in (
            "strict synonyms",
            "Hyperglycemia",
            "Hypoglycemia",
            "Insulin Resistance",
            "Blood Glucose",
            "type 1",
            "type 2",
        ):
            assert phrase in system["content"]
        seen.append(user["content"])
        return completion('"diabetes"[tiab]')

    async def run(q, settings=translation_settings):
        return await translate_query(
            q, settings, use_ai=True, transport=httpx.MockTransport(handle)
        )

    for q in [
        "1型糖尿病",
        "2型糖尿病",
        "糖尿病 AND wound healing",
        "糖尿病足 OR (清创 NOT 换药)",
        "压疮 OR 清创",
        "(压疮)",
        "2型糖尿病足",
        "压疮 NOT 换药",
    ]:
        result = await run(q)
        assert result.translation_mode == "ai_assisted" and not result.fallback_reason
        assert seen[-1] == q
    n = len(seen)
    result.warnings.append("mutation")
    hit = await run("  压疮  NOT 换药 ")
    assert hit.original_query == "  压疮  NOT 换药 " and not hit.warnings
    assert (await run("糖尿病足纳米酶抗菌促愈")).translation_mode == "dictionary_mesh"
    for private in ["患者张某 糖尿病", "住院号 3456", "MRN: 123 糖尿病"]:
        with pytest.raises(ValueError):
            await run(private)
    assert len(seen) == n
    for changes in [{"ai_model": "other"}, {"ai_base_url": "https://other.invalid"}]:
        await run("压疮 NOT 换药", translation_settings.model_copy(update=changes))
    assert len(seen) == n + 2


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError, 429, 503, 504]
)
async def test_transient_retry(failure, translation_settings):
    calls = []

    def handle(req):
        calls.append(req)
        if len(calls) == 1:
            if isinstance(failure, int):
                return httpx.Response(failure)
            raise failure("offline")
        return completion('"Diabetes Mellitus"[Mesh]')

    with patch("app.services.rag.pubmed_query.asyncio.sleep", new_callable=AsyncMock) as sleep:
        for _ in range(2):
            result = await translate_query(
                "糖尿病", translation_settings, use_ai=True, transport=httpx.MockTransport(handle)
            )
            assert result.translation_mode == "ai_assisted" and not result.warnings
        sleep.assert_awaited_once_with(0.5)
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("failure", "reason", "attempts"),
    [
        ("timeout", "ai_timeout", 2),
        *((code, "ai_service_error", 2) for code in (500, 502)),
        *((code, "ai_service_error", 1) for code in (400, 401, 403, 404)),
        *(
            (bad, "ai_invalid_response", 1)
            for bad in (
                "not-json",
                {},
                [],
                {"choices": []},
                {"choices": [None]},
                None,
                "",
                "  ",
                "```bad```",
                "(bad",
                "a\nb",
                "word\n",
                "中文",
                "x" * 2001,
            )
        ),
    ],
)
async def test_failure_not_cached(failure, reason, attempts, translation_settings, caplog, capsys):
    calls = []

    def handle(req):
        calls.append(req)
        if failure == "timeout":
            raise httpx.ReadTimeout("private-response")
        if isinstance(failure, int):
            return httpx.Response(failure, text="private-response")
        if failure == "not-json":
            return httpx.Response(200, text="private-response")
        if isinstance(failure, (dict, list)):
            return httpx.Response(200, json=failure)
        return completion(failure)

    with patch("app.services.rag.pubmed_query.asyncio.sleep", new_callable=AsyncMock):
        for _ in range(2):
            result = await translate_query(
                "外泌体", translation_settings, use_ai=True, transport=httpx.MockTransport(handle)
            )
            assert result.fallback_reason == reason and not result.translated_query
            assert "重新生成" in result.warnings[0] and "英文检索式" in result.warnings[0]
    assert len(calls) == 2 * attempts
    captured = capsys.readouterr()
    logs = caplog.text + captured.out + captured.err
    assert all(
        value not in logs
        for value in (
            "translation-mock-key",
            "Authorization",
            "外泌体",
            "private-response",
            "messages",
        )
    )


async def test_partial_fallback(translation_settings, test_settings):
    for settings, enabled in [(translation_settings, False), (test_settings, True)]:
        r = await translate_query("外泌体", settings, use_ai=enabled)
        assert r.fallback_reason == "dictionary_uncovered" and "未完整覆盖" in r.warnings[0]
    r = await translate_query(
        "压疮外泌体",
        translation_settings,
        use_ai=True,
        transport=httpx.MockTransport(lambda _: httpx.Response(401)),
    )
    assert r.fallback_reason == "ai_service_error" and "Pressure Ulcer" in r.translated_query
    assert "部分结果" in r.warnings[0] and "核对" in r.warnings[0]


@pytest.mark.parametrize(
    ("tag", "examples"),
    [
        (
            "DRUG_RESISTANT",
            [
                "MRSA",
                "MRSE",
                "VRE",
                "VRSA",
                "ESBL",
                "CRE",
                "Drug Resistance, Bacterial",
                "antimicrobial resistance",
                "antibiotic resistance",
                "methicillin-resistant",
                "multidrug-resistant wound",
                "耐药菌",
                "耐万古霉素",
            ],
        ),
        ("POST_OP_SSI", ["surgical site infection", "postoperative wound infection", "术后切口"]),
        ("DIABETIC_FOOT", ["diabetic foot ulcer", "DFU", "糖尿病足"]),
        ("PRESSURE_ULCER", ["pressure injury", "pressure ulcers", "压疮"]),
        ("ZFMs", ["ZFMs", "nanozyme", "纳米酶"]),
        ("LACS", ["chitosan", "LACS hydrogel", "敷料 LACS"]),
    ],
)
def test_contextual_tags(tag, examples):
    for term in examples:
        assert classify(PubMedArticle(pmid="1", title=term)).suggested_wound_tags == [tag], term


@pytest.mark.parametrize(
    "abstract",
    [
        "insulin resistance",
        "insulin-resistant",
        "vascular resistance",
        "water-resistant",
        "chemotherapy resistance",
        "postoperative pain",
        "postoperative nausea",
        "postoperative insulin resistance",
        "ZFM1 gene",
        "FLACS cataract surgery",
        "lacunar stroke (LACS)",
        "blood pressure",
        "negative pressure wound therapy",
    ],
)
def test_unrelated_terms(abstract):
    paper = PubMedArticle(pmid="37836562", title="Study", abstract=abstract)
    assert classify(paper).suggested_wound_tags == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Prior systematic reviews informed this randomized controlled trial", "RCT"),
        ("Previous meta-analyses prompted this prospective cohort study", "OBSERVATIONAL_STUDY"),
        (
            "Guidelines recommend wound cleansing: a retrospective cohort study",
            "OBSERVATIONAL_STUDY",
        ),
    ],
)
def test_p1_10_cited_prior_reviews_and_guideline_recommendations_do_not_promote(text, expected):
    assert classify(PubMedArticle(pmid="1", title=text)).study_type_code == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("case-control study", "OBSERVATIONAL_STUDY"),
        ("cross sectional study", "OBSERVATIONAL_STUDY"),
        ("caseXcontrol", "OTHER"),
        ("crossXsectional", "OTHER"),
        ("nonrandomized trial", "OTHER"),
    ],
)
def test_study_type_boundaries(text, expected):
    assert classify(PubMedArticle(pmid="1", title=text)).study_type_code == expected


_BY = "https://creativecommons.org/licenses/by/4.0/"
_BMC = """<license license-type="OpenAccess">
<license_ref specific-use="textmining" content-type="ccbylicense">https://creativecommons.org/licenses/by/4.0/</license_ref>
<license-p><bold>Open Access</bold>This article is licensed under a Creative Commons Attribution
4.0 International License, which permits use, sharing, adaptation, distribution and reproduction
in any medium or format, as long as you give appropriate credit to the original author(s) and
the source, provide a link to the Creative Commons licence, and indicate if changes were made.
The images or other third party material in this article are included in the article's Creative
Commons licence, unless indicated otherwise in a credit line to the material.
If material is not included in the article's Creative Commons licence and your intended use is
not permitted by statutory regulation or exceeds the permitted use, you will need to obtain
permission directly from the copyright holder. To view a copy of this licence, visit
<ext-link ext-link-type="uri" xlink:href="http://creativecommons.org/licenses/by/4.0/">http://creativecommons.org/licenses/by/4.0/</ext-link>.
The Creative Commons Public Domain Dedication waiver
(<ext-link ext-link-type="uri" xlink:href="http://creativecommons.org/publicdomain/zero/1.0/">http://creativecommons.org/publicdomain/zero/1.0/</ext-link>)
applies to the data made available in this article, unless otherwise stated in a credit line to
the data.</license-p></license>"""


def licensed(license_xml):
    return jats("1").replace(f'<license xlink:href="{_BY}"/>', license_xml)


async def test_bmc_verification_and_import(api, db_manager):
    c, app, _ = api
    uid = "32998720"
    record = (
        article(uid)
        .replace("PMC32998720", "PMC7528332")
        .replace("10.1234/ABC32998720", "10.1186/s12941-020-00389-5")
    )
    # Supplied PMC7528332 license, synthetic paragraphs matching the reported scale.
    body = "".join(f"<p>Paragraph {i} " + "wound healing. " * 50 + "</p>" for i in range(70))
    xml = licensed(_BMC).replace("<p>Full text 清创 1</p>", body)
    calls = []

    def handler(req):
        if req.url.path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{record}</PubmedArticleSet>")
        calls.append(req.url.params["identifier"])
        return httpx.Response(200, text=xml)

    app.state.pubmed_transport = httpx.MockTransport(handler)
    item = {"pmid": uid, "pmcid": "PMC7528332"}
    response = await c.post("pubmed/verify-fulltext", json={"items": [item]})
    assert response.status_code == 200
    check = response.json()["items"][0]
    assert check["fulltext_status"] == "VERIFIED" and check["fulltext_available"]
    assert check["fulltext_source_channel"] == "PMC"
    assert check["fulltext_reason_code"] == "OK" and check["fulltext_license"] == "CC BY"
    imported = (await submit(c, uid))["items"][0]
    assert imported["content_scope"] == "FULL_TEXT" and imported["fulltext_license"] == "CC BY"
    assert imported["fulltext_reason_code"] == "OK" and not imported["fulltext_reason"]
    assert calls == ["oai:pubmedcentral.nih.gov:7528332"]
    async with db_manager.sessionmaker() as db:
        assert await db.scalar(
            select(KnowledgeChunk.id).where(
                KnowledgeChunk.doc_id == imported["doc_id"],
                KnowledgeChunk.content.contains("Paragraph 69"),
            )
        )


@pytest.mark.parametrize(
    ("license_xml", "expected"),
    [
        ("<license><license-p>" + _BMC.split("<license-p>")[1], "CC BY"),
        (f'<license href="{_BY}">without restriction</license>', "CC BY"),
        ('<license license-type="cc-by-nc">for non-commercial use only</license>', "CC BY-NC"),
        (
            '<license license-type="cc-by-nd">no modifications or adaptations are made</license>',
            "CC BY-ND",
        ),
        ('<license license-type="cc0">no copyright</license>', "CC0"),
        (f'<license><license-p><ext-link href="{_BY}"/></license-p></license>', "CC BY"),
        (
            f"<license><license_ref>{_BY}</license_ref><license_ref>bad</license_ref></license>",
            "LICENSE_UNRECOGNIZED",
        ),
        (
            f"<license><license_ref>{_BY}</license_ref>"
            f"<license_ref>{_BY.replace('4.0', '3.0')}</license_ref></license>",
            "LICENSE_CONFLICT",
        ),
        ('<license license-type="restricted">CC BY</license>', "LICENSE_RESTRICTED"),
        ('<license license-type="closed-access">CC BY</license>', "LICENSE_RESTRICTED"),
        ('<license license-type="unknown">CC BY</license>', "LICENSE_UNRECOGNIZED"),
        (f'<license href="{_BY}">Third party material is not covered by CC BY.</license>', "CC BY"),
        (
            f'<license href="{_BY}">Figures excluded, this article is not open access.</license>',
            "LICENSE_RESTRICTED",
        ),
        (f'<license href="{_BY}?x"/>', "LICENSE_UNRECOGNIZED"),
        (f'<license href="{_BY}">CC BY-NC</license>', "LICENSE_CONFLICT"),
        (f'<license href="{_BY}">non-commercial use only</license>', "LICENSE_CONFLICT"),
        (f'<license href="{_BY}"/><license>CC0</license>', "LICENSE_CONFLICT"),
        *[
            (f'<license href="{_BY}">{text}</license>', "LICENSE_RESTRICTED")
            for text in [
                "All rights are reserved",
                "All rights reserved",
                "not licensed under CC BY",
                "Third party material excluded. This article itself is not licensed under CC BY",
                "not permitted",
                "not covered",
                "not granted",
                "no reuse",
                "permission required",
                "not open access",
                "protected by copyright",
                "proprietary",
                "closed-access",
                "restricted-use",
                "not in the public domain",
            ]
        ],
    ],
)
async def test_article_permissions(server, test_settings, license_xml, expected):
    xml = licensed(license_xml).replace(
        "</body>",
        "<fig><permissions><license>All rights reserved</license></permissions></fig></body>",
    )
    client = PubMedClient(
        test_settings, httpx.MockTransport(lambda _: httpx.Response(200, text=xml))
    )
    result = await client.inspect_pmc_fulltext("PMC1")
    if result.available:
        assert result.license == expected
    else:
        from app.services.rag.pubmed_client import fulltext_reason_message

        assert result.license_blocked and result.reason_code == "LICENSE_ERROR"
        assert result.reason_message == fulltext_reason_message(expected)


async def test_verify_fallbacks_and_limit(api):
    c, app, _ = api
    active = peak = 0
    cases = [
        (licensed(""), "LICENSE_MISSING"),
        (jats("1", body=False), "BODY_MISSING"),
        (jats("1").replace("<p>Full text 清创 1</p>", ""), "BODY_MISSING"),
        ("<OAI-PMH><error/></OAI-PMH>", "OAI_UNAVAILABLE"),
        (
            jats("1").replace(
                "<record>", "<record><header><identifier>wrong</identifier></header>"
            ),
            "OAI_UNAVAILABLE",
        ),
        (None, "NO_PMCID"),
    ]

    async def handle(req):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(
            200, text=cases[int(req.url.params["identifier"].split(":")[-1]) - 1][0]
        )

    app.state.pubmed_transport = httpx.MockTransport(handle)
    items = [
        dict(pmid=str(i), pmcid=f"PMC{i}" if xml else None, has_abstract=flag)
        for flag in (True, False)
        for i, (xml, _) in enumerate(cases, 1)
    ]
    resp = await c.post("pubmed/verify-fulltext", json={"items": items})
    assert resp.status_code == 200 and peak == 2
    for result, item, (_, code) in zip(resp.json()["items"], items, cases * 2, strict=True):
        assert result["fulltext_status"] == (
            "UNVERIFIED"
            if item["pmcid"]
            else "ABSTRACT_ONLY"
            if item["has_abstract"]
            else "METADATA_ONLY"
        )
        assert (
            result["fulltext_reason_code"]
            == {"LICENSE_MISSING": "LICENSE_ERROR", "BODY_MISSING": "INCOMPLETE_CONTENT"}.get(
                code, "SOURCE_UNAVAILABLE"
            )
            and result["fulltext_reason"]
        )
        assert result["fulltext_available"] == result["can_deep_verify"] == bool(item["pmcid"])
    for invalid in [[], items * 2, [{"pmid": "01"}]]:
        assert (await c.post("pubmed/verify-fulltext", json={"items": invalid})).status_code == 422


@pytest.mark.parametrize("failure", [503, 429, "timeout"])
async def test_retry_recovery_and_expiry(api, test_settings, monkeypatch, failure):
    c, app, _ = api
    attempts = 0

    def handler(req):
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            if failure == "timeout":
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(failure)
        return httpx.Response(200, text=jats("1"))

    app.state.pubmed_transport = httpx.MockTransport(handler)
    client = PubMedClient(test_settings, app.state.pubmed_transport)
    monkeypatch.setattr("app.services.rag.pubmed_client._clock", lambda: 0)

    async def verify():
        response = await c.post(
            "pubmed/verify-fulltext", json={"items": [{"pmid": "1", "pmcid": "PMC1"}]}
        )
        return response.json()["items"][0]

    with patch("app.services.rag.pubmed_client.asyncio.sleep", AsyncMock()):
        failed = await verify()
    assert failed["fulltext_status"] == "UNVERIFIED" and failed["fulltext_available"]
    assert failed["fulltext_reason_code"] == ("RATE_LIMITED" if failure == 429 else "NETWORK_ERROR")
    assert attempts == 3 and client.cached_fulltext("PMC1") is None
    assert (await verify())["fulltext_status"] == "VERIFIED"
    monkeypatch.setattr("app.services.rag.pubmed_client._clock", lambda: 181)
    meta = client.cached_fulltext("PMC1")
    assert meta.available and not meta.text and attempts == 4
    assert (await client.inspect_pmc_fulltext("PMC1")).text and attempts == 5
    monkeypatch.setattr("app.services.rag.pubmed_client._clock", lambda: 2000)
    assert client.cached_fulltext("PMC1") is None


async def test_redacted_import_reason(api, caplog, capsys):
    c, app, _ = api

    def handler(req):
        if req.url.path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{article('2')}</PubmedArticleSet>")
        return httpx.Response(
            200,
            text=licensed("<license>All rights reserved</license>").replace(
                "Full text", "SECRET_BODY"
            ),
        )

    app.state.pubmed_transport = httpx.MockTransport(handler)
    with caplog.at_level(logging.INFO):
        item = (await submit(c, "2"))["items"][0]
    assert item["fulltext_reason_code"] == "LICENSE_ERROR" and item["fulltext_reason"]
    output = capsys.readouterr()
    logs = caplog.text + output.out + output.err
    assert "pubmed_fulltext_unavailable" in logs and "SECRET_BODY" not in logs


async def test_hot_cache_lru_and_utf8_budget(server, test_settings):
    calls = []

    def handle(req):
        uid = req.url.params["identifier"].split(":")[-1]
        calls.append(uid)
        xml = jats(uid)
        if uid in {"21", "22"}:
            xml = xml.replace("Full text", "文" * 330_000)
        return httpx.Response(200, text=xml)

    client = PubMedClient(test_settings, httpx.MockTransport(handle))
    for i in range(1, 17):
        assert (await client.inspect_pmc_fulltext(f"PMC{i}")).available
    for i in (1, 17, 1, 2):
        assert (await client.inspect_pmc_fulltext(f"PMC{i}")).available
    assert calls.count("1") == 1 and calls.count("2") == 2
    for i in (21, 22, 21):
        assert (await client.inspect_pmc_fulltext(f"PMC{i}")).available
    assert calls.count("21") == 2 and client.cached_fulltext("PMC22").available


async def import_mode(c, uid, mode):
    response = await c.post(
        "pubmed/import", json={"items": [{"pmid": uid}], "async_mode": False, "import_mode": mode}
    )
    assert response.status_code == 200, response.text
    return response.json()["items"][0]


async def test_no_abstract_open_pmc(api):
    c, app, _ = api
    uid = "33692967"
    record = (
        article("3")
        .replace("<PMID>3", "<PMID>" + uid)
        .replace("PMC3", "PMC7937965")
        .replace("10.1234/ABC3", "10.3389/fcimb.2021.632429")
    )
    calls = []

    def handle(req):
        if req.url.path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{record}</PubmedArticleSet>")
        calls.append(req.url.params["identifier"])
        return httpx.Response(200, text=jats(uid))

    app.state.pubmed_transport = httpx.MockTransport(handle)
    skipped = await import_mode(c, uid, "ABSTRACT_ONLY")
    assert skipped["status"] == "SKIPPED" and "摘要" in skipped["fulltext_reason"] and not calls
    check = await c.post(
        "pubmed/verify-fulltext",
        json={"items": [dict(pmid=uid, pmcid="PMC7937965", has_abstract=False)]},
    )
    assert check.json()["items"][0]["fulltext_status"] == "VERIFIED"
    result = await import_mode(c, uid, "FULLTEXT_ONLY")
    assert result["content_scope"] == "FULL_TEXT" and result["fulltext_source_channel"] == "PMC"
    assert calls == ["oai:pubmedcentral.nih.gov:7937965"]


def sample_pdf():
    """Small valid one-page PDF, parsed by the real isolated pdfplumber worker."""
    stream = b"BT /F1 12 Tf 70 720 Td (Methods: granulation biomarkers in wounds.) Tj ET"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
        b"/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    data = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    start = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    for n in offsets:
        data += b"%010d 00000 n \n" % n
    return data + b"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % start


_DOI = "10.47391/JPMA.24-36"
_PAGE = f'<meta name="citation_doi" content="{_DOI}"><link rel="license" href="{_BY}">'


async def test_ojs_pdf_end_to_end(api, db_manager, test_settings):
    c, app, _ = api
    uid = "38783456"
    record = (
        article(uid)
        .replace(f'<ArticleId IdType="pmc">PMC{uid}</ArticleId>', "")
        .replace("10.1234/ABC" + uid, _DOI)
    )
    external = []

    def handle(req):
        path = req.url.path
        if path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{record}</PubmedArticleSet>")
        if path.endswith("elink.fcgi"):
            return httpx.Response(200, text="<eLinkResult/>")
        if path.endswith("/tools/idconv/api/v1/articles/"):
            # Unified PMCID enrichment now also checks the official NCBI converter.
            return httpx.Response(200, json={"records": []})
        external.append(path)
        if path.endswith("/search"):
            return httpx.Response(200, json={"resultList": {"result": []}})
        if req.url.host == "doi.org":
            return httpx.Response(
                302, headers={"Location": "https://journal.invalid/article/view/24"}
            )
        if path == "/article/view/24":
            return httpx.Response(
                200,
                text=_PAGE + '<a class="obj_galley_link pdf" href="/article/download/24">PDF</a>',
            )
        assert path == "/article/download/24"
        return httpx.Response(200, content=sample_pdf())

    app.state.pubmed_transport = httpx.MockTransport(handle)
    hit = (await c.post("pubmed/search", json={"query": uid})).json()["items"][0]
    assert hit["fulltext_status"] == "UNVERIFIED" and hit["can_deep_verify"] and not external
    check = (
        await c.post("pubmed/verify-fulltext", json={"items": [hit], "strategy": "ALL_CHANNELS"})
    ).json()["items"][0]
    assert check["fulltext_status"] == "VERIFIED", check
    assert (
        check["fulltext_source_channel"] == "PUBLISHER_PDF" and check["fulltext_license"] == "CC BY"
    )
    result = await import_mode(c, uid, "PREFER_FULLTEXT")
    assert result["content_scope"] == "FULL_TEXT" and not result["downgraded"]
    assert result["fulltext_source_url"] == "https://journal.invalid/article/download/24"
    assert external.count("/article/download/24") == 1
    docs = (await c.get("documents")).json()
    assert any(
        d["id"] == result["doc_id"] and d["fulltext_source_channel"] == "PUBLISHER_PDF"
        for d in docs
    )
    async with db_manager.sessionmaker() as db:
        hits = await retrieve_evidence(db, query="granulation biomarkers", settings=test_settings)
        assert any(h.doc_id == result["doc_id"] for h in hits)


async def test_europe_singleflight_and_sort(api, server):
    c, app, _ = api
    calls = []

    async def handle(req):
        if req.url.path.endswith("fullTextXML"):
            calls.append(req.url.path)
            await asyncio.sleep(0.02)
            return httpx.Response(200, text=jats("2"))
        if req.url.path.endswith("/mh/"):
            return httpx.Response(200, text="<OAI-PMH><error/></OAI-PMH>")
        return server(req)

    app.state.pubmed_transport = httpx.MockTransport(handle)
    before = (await c.post("pubmed/search", json={"query": "wound"})).json()["items"]
    assert [i["pmid"] for i in before] == ["1", "2"]
    request = {"items": [before[1]] * 2, "strategy": "ALL_CHANNELS"}
    checks = (await c.post("pubmed/verify-fulltext", json=request)).json()["items"]
    assert all(i["fulltext_source_channel"] == "EUROPE_PMC" for i in checks)
    after = (await c.post("pubmed/search", json={"query": "wound"})).json()["items"]
    assert [i["pmid"] for i in after] == ["2", "1"] and len(calls) == 1


@pytest.mark.parametrize(
    "license_xml",
    [
        "<license>All rights reserved</license>",
        f'<license href="{_BY}">CC BY-NC</license>',
        '<license href="https://example.invalid"/>',
    ],
)
async def test_blocked_no_other_channels(api, license_xml):
    c, app, _ = api
    calls = []

    def handle(req):
        calls.append(req.url.path)
        return httpx.Response(200, text=licensed(license_xml))

    app.state.pubmed_transport = httpx.MockTransport(handle)
    result = (
        await c.post(
            "pubmed/verify-fulltext",
            json={
                "strategy": "ALL_CHANNELS",
                "items": [{"pmid": "1", "pmcid": "PMC1", "doi_normalized": _DOI}],
            },
        )
    ).json()["items"][0]
    assert result["fulltext_reason_code"] == "LICENSE_ERROR" and not result["can_deep_verify"]
    assert calls == ["/api/oai/v1/mh/"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<h2>Methods</h2><p>Body</p><aside><p>Ads</p></aside><script>junk</script>", "OK"),
        ("<h2>Abstract</h2><p>Only abstract.</p>", "INCOMPLETE_CONTENT"),
        ("<title>Login</title><h2>Methods</h2><p>Body</p>", "SOURCE_UNAVAILABLE"),
        ("<title>404 Not Found</title>", "SOURCE_UNAVAILABLE"),
        ('<meta name="citation_doi" content="10.9999/bad">', "SOURCE_UNAVAILABLE"),
        ('<meta name="citation_pdf_url" content="/invalid.pdf">', "PARSE_ERROR"),
        ('<a href="http://bad.invalid/file.pdf">PDF</a>', "SOURCE_UNAVAILABLE"),
        ('<a href="https://127.0.0.1/file.pdf">PDF</a>', "SOURCE_UNAVAILABLE"),
        ('<a href="https://[::1]/file.pdf">PDF</a>', "SOURCE_UNAVAILABLE"),
        ('<a href="https://169.254.169.254/file.pdf">PDF</a>', "SOURCE_UNAVAILABLE"),
        ('<a href="https://192.168.1.1/file.pdf">PDF</a>', "SOURCE_UNAVAILABLE"),
        ('<a href="/big.pdf">PDF</a>', "INCOMPLETE_CONTENT"),
    ],
)
async def test_publisher_guards(server, test_settings, body, expected):
    from app.services.rag.fulltext_fetcher import acquire
    from app.services.rag.schemas import PubMedVerifyItem

    def handle(req):
        if req.url.host == "www.ebi.ac.uk":
            return httpx.Response(404)
        if req.url.path.endswith("elink.fcgi"):
            return httpx.Response(200, text="<eLinkResult/>")
        assert req.url.host == "doi.org"
        if req.url.path.endswith(".pdf"):
            return httpx.Response(200, content=b"x" * (1025 if "big" in req.url.path else 20))
        return httpx.Response(200, text=_PAGE + body)

    client = PubMedClient(
        test_settings.model_copy(update={"fulltext_max_download_bytes": 1024}),
        httpx.MockTransport(handle),
    )
    result = await acquire(client, PubMedVerifyItem(pmid="1", doi_normalized=_DOI))
    assert result.reason_code == expected
    if expected == "OK":
        assert result.source_channel == "PUBLISHER_HTML" and result.text == "## Methods\n\nBody"


async def test_upgrade_failure_preserves_abstract(api, db_manager, server, test_settings):
    c, _, _ = api
    original = await import_mode(c, "2", "ABSTRACT_ONLY")
    assert original["content_scope"] == "ABSTRACT_ONLY" and len(server.requests) == 1
    async with db_manager.sessionmaker() as db:
        stmt = select(KnowledgeChunk.id).where(KnowledgeChunk.doc_id == original["doc_id"])
        ids = list(await db.scalars(stmt))
    skipped = await import_mode(c, "2", "FULLTEXT_ONLY")
    assert skipped["status"] == "SKIPPED" and skipped["doc_id"] is None
    fallback = await import_mode(c, "2", "PREFER_FULLTEXT")
    assert fallback["downgraded"] and fallback["fulltext_reason_code"] == "LICENSE_ERROR"
    async with db_manager.sessionmaker() as db:
        assert ids and list(await db.scalars(stmt)) == ids
        assert any(
            h.doc_id == original["doc_id"]
            for h in await retrieve_evidence(db, query="Biofilm", settings=test_settings)
        )


async def test_retryable_skipped(api, server):
    c, app, _ = api

    def handle(req):
        if req.url.path.endswith("/mh/"):
            return httpx.Response(429)
        return server(req)

    app.state.pubmed_transport = httpx.MockTransport(handle)
    with patch("app.services.rag.pubmed_client.asyncio.sleep", AsyncMock()):
        job = (
            await c.post(
                "pubmed/import",
                json={
                    "async_mode": False,
                    "items": [{"pmid": "1", "import_mode": "FULLTEXT_ONLY"}],
                },
            )
        ).json()
    item = job["items"][0]
    assert (
        item["status"] == "SKIPPED"
        and item["retryable"]
        and item["fulltext_reason_code"] == "RATE_LIMITED"
    )
    app.state.pubmed_transport = httpx.MockTransport(server)
    retry = await c.post(f"pubmed/import-jobs/{job['job_id']}/retry")
    assert retry.status_code == 202
    assert (await wait_job(c, retry.json()["job_id"]))["items"][0]["content_scope"] == "FULL_TEXT"


async def test_linkout_and_europe_discovery(server, test_settings):
    from app.services.rag.fulltext_fetcher import acquire
    from app.services.rag.schemas import PubMedVerifyItem

    def handle(req):
        if req.url.path.endswith("/search"):
            uid = "1" if "EXT_ID:1 " in req.url.params["query"] else "2"
            return httpx.Response(
                200,
                json={
                    "resultList": {
                        "result": [
                            dict(id=uid, pmcid="PMC" + uid, isOpenAccess="Y" if uid == "1" else "N")
                        ]
                    }
                },
            )
        if req.url.path.endswith("/PMC1/fullTextXML"):
            return httpx.Response(200, text=jats("1"))
        if req.url.path.endswith("elink.fcgi"):
            assert req.url.params["cmd"] == "llinks"
            return httpx.Response(
                200,
                text="<eLinkResult><IdUrlSet><Id>2</Id><ObjUrl>"
                "<Url>https://publisher.invalid/article</Url></ObjUrl></IdUrlSet></eLinkResult>",
            )
        assert req.url.host == "publisher.invalid"
        return httpx.Response(
            200,
            text='<meta name="citation_title" content="Article">'
            '<meta name="dc.rights" content="CC BY"><h2>Results</h2><p>Open.</p>',
        )

    client = PubMedClient(test_settings, httpx.MockTransport(handle))
    for uid, channel in [("1", "EUROPE_PMC"), ("2", "PUBLISHER_HTML")]:
        result = await acquire(client, PubMedVerifyItem(pmid=uid, title="Article"))
        assert result.source_channel == channel


async def test_total_budget_and_no_timeout_cache(server, test_settings):
    from app.services.rag.fulltext_fetcher import acquire, cached
    from app.services.rag.schemas import PubMedVerifyItem

    calls = []

    async def handle(req):
        calls.append(req.url)
        await asyncio.sleep(1)
        return httpx.Response(200, text=jats("1"))

    client = PubMedClient(
        test_settings.model_copy(update={"fulltext_total_budget_seconds": 0.05}),
        httpx.MockTransport(handle),
    )
    item = PubMedVerifyItem(pmid="1", pmcid="PMC1")
    async with asyncio.timeout(0.8):
        result = await acquire(client, item)
    assert result.retryable and result.reason_code == "NETWORK_ERROR"
    assert len(calls) == 1 and cached(client, item) == (None, False)


async def test_no_batch_upgrades(api):
    c, _, _ = api
    original = await import_mode(c, "1", "ABSTRACT_ONLY")
    duplicate = (await submit(c, "1", "2"))["items"][0]
    assert duplicate["status"] == "DUPLICATE" and duplicate["content_scope"] == "ABSTRACT_ONLY"
    single = await import_mode(c, "1", "FULLTEXT_ONLY")
    assert single["status"] == "UPGRADED" and single["doc_id"] == original["doc_id"]
    assert single["fulltext_source_channel"] == "PMC" and "PMC1/" in single["fulltext_source_url"]


async def test_redirect_ip_recheck_and_dns(server, test_settings, monkeypatch):
    from app.services.rag.fulltext_fetcher import _download, _Failure, _pin

    lookup = AsyncMock(return_value=[(2, 1, 6, "", ("10.0.0.1", 443))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    with pytest.raises(_Failure):
        await _pin(httpx.URL("https://example.invalid"), False)
    calls = []

    def handle(req):
        calls.append(req.url)
        return httpx.Response(302, headers={"Location": "https://127.0.0.1/private"})

    client = PubMedClient(test_settings, httpx.MockTransport(handle))
    with pytest.raises(_Failure):
        await _download(client, "https://publisher.invalid")
    assert len(calls) == 1


async def test_p1_11_search_marks_metadata_only_local_doc_as_upgradable(
    api, db_manager, test_settings
):
    from app.services.rag.ingestion import DocumentMetadata, ingest_document

    c, _, _ = api
    async with db_manager.sessionmaker() as db:
        await ingest_document(
            db,
            filename="metadata.txt",
            content_bytes=b"unused",
            settings=test_settings,
            metadata=DocumentMetadata(
                title="Local metadata", pmid="2", content_scope="METADATA_ONLY"
            ),
        )
    response = await c.post("pubmed/search", json={"query": "糖尿病足"})
    assert response.status_code == 200
    hit = next(item for item in response.json()["items"] if item["pmid"] == "2")
    assert hit["local_status"] == "UPGRADABLE_METADATA"
    assert hit["local_content_scope"] == "METADATA_ONLY"


async def test_p1_11_pubmed_metadata_only_upgrades_to_abstract_and_full_text(
    api, server, db_manager
):
    c, app, _ = api
    metadata_only = await import_mode(c, "3", "PREFER_FULLTEXT")
    assert metadata_only["content_scope"] == "METADATA_ONLY"
    key = metadata_only["doc_id"]

    with_abstract = article("3").replace(
        "<AuthorList>",
        "<Abstract><AbstractText>New abstract after metadata import</AbstractText></Abstract>"
        "<AuthorList>",
    )

    def abstract_handler(req):
        if req.url.path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{with_abstract}</PubmedArticleSet>")
        return server(req)

    app.state.pubmed_transport = httpx.MockTransport(abstract_handler)
    upgraded_abstract = await import_mode(c, "3", "ABSTRACT_ONLY")
    assert upgraded_abstract["status"] == "UPGRADED"
    assert upgraded_abstract["doc_id"] == key
    assert upgraded_abstract["content_scope"] == "ABSTRACT_ONLY"

    uid = "33999999"
    record = (
        article("3")
        .replace("<PMID>3</PMID>", f"<PMID>{uid}</PMID>")
        .replace("PMC3", f"PMC{uid}")
        .replace("10.1234/ABC3", f"10.1234/ABC{uid}")
    )

    def metadata_handler(req):
        if req.url.path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{record}</PubmedArticleSet>")
        return server(req)

    app.state.pubmed_transport = httpx.MockTransport(metadata_handler)
    seeded_metadata = await import_mode(c, uid, "PREFER_FULLTEXT")
    assert seeded_metadata["content_scope"] == "METADATA_ONLY"
    server.full.add(uid)
    clear_fulltext_cache()
    upgraded_full = await import_mode(c, uid, "PREFER_FULLTEXT")
    assert upgraded_full["status"] == "UPGRADED"
    assert upgraded_full["doc_id"] == seeded_metadata["doc_id"]
    assert upgraded_full["content_scope"] == "FULL_TEXT"
    async with db_manager.sessionmaker() as db:
        assert await db.get(KnowledgeDoc, key) is not None
        assert await db.get(KnowledgeDoc, seeded_metadata["doc_id"]) is not None


async def test_p1_11_upload_form_default_blocks_then_authorizes_fulltext_upgrade(
    api, db_manager, test_settings
):
    from app.services.rag.ingestion import DocumentMetadata, ingest_document

    c, _, _ = api
    doi = "10.5555/upload-upgrade-18"
    async with db_manager.sessionmaker() as db:
        seeded = await ingest_document(
            db,
            filename="abstract.txt",
            content_bytes=b"Original abstract body",
            settings=test_settings,
            metadata=DocumentMetadata(
                title="Manual upload title",
                source_type="PROJECT_EXP",
                evidence_level="PRECLINICAL",
                wound_tags=["LACS"],
                title_zh="人工上传标题",
                collection_name="人工上传合集",
                pmid="88000001",
                doi_or_ref=doi,
                content_scope="ABSTRACT_ONLY",
            ),
        )
    old_id = seeded.doc_id
    form = {
        "title": "Upload candidate title",
        "source_type": "GUIDELINE",
        "evidence_level": "LEVEL_1A",
        "wound_tags": "DIABETIC_FOOT",
        "year": "2024",
        "doi_or_ref": doi,
    }
    body = "上传升级全文 独有上传升级标记 beta".encode()
    default = await c.post(
        "documents", data=form, files={"file": ("uploaded.md", body, "text/markdown")}
    )
    assert default.status_code == 201, default.text
    blocked = default.json()
    assert blocked["deduplicated"] and blocked["upgradable"] and not blocked["upgraded"]
    assert blocked["existing_content_scope"] == blocked["content_scope"] == "ABSTRACT_ONLY"
    async with db_manager.sessionmaker() as db:
        doc = await db.get(KnowledgeDoc, old_id, populate_existing=True)
        assert doc.content_scope == "ABSTRACT_ONLY" and doc.source_type == "PROJECT_EXP"

    allowed = await c.post(
        "documents",
        data={**form, "allow_content_upgrade": "true"},
        files={"file": ("uploaded.md", body, "text/markdown")},
    )
    assert allowed.status_code == 201, allowed.text
    upgraded = allowed.json()
    assert upgraded["upgraded"] and upgraded["doc_id"] == old_id
    assert upgraded["content_scope"] == "FULL_TEXT"
    assert upgraded["existing_content_scope"] == "ABSTRACT_ONLY"
    async with db_manager.sessionmaker() as db:
        doc = await db.get(KnowledgeDoc, old_id, populate_existing=True)
        assert doc.content_scope == "FULL_TEXT"
        assert doc.source_type == "PROJECT_EXP" and doc.evidence_level == "PRECLINICAL"
        assert json.loads(doc.wound_tags_json) == ["LACS"]
        assert doc.title_zh == "人工上传标题" and doc.collection_name == "人工上传合集"


async def test_p1_09_shared_pmcid_enrichment_and_body_cache_reuse(api):
    c, app, _ = api
    uid = "37000001"
    pmcid = "PMC37000111"
    record = article(uid).replace(f'<ArticleId IdType="pmc">PMC{uid}</ArticleId>', "")
    calls = {"elink": 0, "oai": 0}

    def handle(req):
        path = req.url.path
        if path.endswith("efetch.fcgi"):
            return httpx.Response(200, text=f"<PubmedArticleSet>{record}</PubmedArticleSet>")
        if path.endswith("elink.fcgi"):
            calls["elink"] += 1
            return httpx.Response(
                200,
                text="<eLinkResult><LinkSet><IdList><Id>" + uid + "</Id></IdList>"
                "<LinkSetDb><Link><Id>"
                + pmcid[3:]
                + "</Id></Link></LinkSetDb></LinkSet></eLinkResult>",
            )
        identifier = req.url.params.get("identifier", "")
        if identifier:
            calls["oai"] += 1
            return httpx.Response(200, text=jats(identifier.split(":")[-1]))
        return httpx.Response(404)

    app.state.pubmed_transport = httpx.MockTransport(handle)
    response = await c.post("pubmed/verify-fulltext", json={"items": [{"pmid": uid}]})
    item = response.json()["items"][0]
    assert (item["pmcid"], item["fulltext_status"]) == (pmcid, "VERIFIED")
    assert calls["oai"] == 1

    # Search and import receive the same PMCID and reuse the body-bearing cache.
    hit = (await c.post("pubmed/search", json={"query": uid})).json()["items"][0]
    assert (hit["pmcid"], hit["fulltext_status"]) == (pmcid, "VERIFIED")
    imported = (await submit(c, uid))["items"][0]
    assert imported["content_scope"] == "FULL_TEXT" and imported["status"] == "IMPORTED"
    assert calls["oai"] == 1 and calls["elink"] >= 3


@pytest.mark.parametrize(
    ("title", "code", "level"),
    [
        (
            "Retrospective analysis of adherence to clinical guidelines",
            "OBSERVATIONAL_STUDY",
            "LEVEL_2",
        ),
        (
            "A prospective cohort study following clinical guidelines",
            "OBSERVATIONAL_STUDY",
            "LEVEL_2",
        ),
        ("Evaluation of clinical practice guidelines for wound care", "OTHER", "LEVEL_2"),
        ("Discussion of meta-analyses and systematic reviews", "OTHER", "LEVEL_2"),
        ("Adherence to clinical guidelines in wound care", "OTHER", "LEVEL_2"),
        (
            "Systematic review and meta-analysis of randomized controlled trials",
            "META_ANALYSIS",
            "LEVEL_1A",
        ),
        ("Randomized controlled trial of a guideline implementation strategy", "RCT", "LEVEL_2"),
        ("A systematic review of clinical guidelines", "SYSTEMATIC_REVIEW", "LEVEL_1A"),
        ("Animal model of wound healing", "ANIMAL_STUDY", "PRECLINICAL"),
        ("In vitro wound model", "IN_VITRO_STUDY", "PRECLINICAL"),
    ],
)
def test_p1_10_context_guarded_narrative_study_type(title, code, level):
    hint = classify(PubMedArticle(pmid="1", title=title))
    assert (hint.study_type_code, hint.suggested_evidence_level) == (code, level)


def test_p1_10_authoritative_types_and_mesh_terms_take_precedence():
    authoritative = PubMedArticle(
        pmid="1",
        title="Retrospective analysis of adherence to clinical guidelines",
        publication_types=["Randomized Controlled Trial"],
    )
    assert classify(authoritative).study_type_code == "RCT"
    animals_only = PubMedArticle(
        pmid="1", title="Human randomized controlled trial", mesh_terms=["Animals"]
    )
    assert classify(animals_only).study_type_code == "ANIMAL_STUDY"
    both_species = PubMedArticle(pmid="1", title="Cohort study", mesh_terms=["Animals", "Humans"])
    assert classify(both_species).study_type_code == "OBSERVATIONAL_STUDY"
    generic_review = PubMedArticle(
        pmid="1",
        title="Retrospective analysis of adherence to clinical guidelines",
        publication_types=["Review"],
    )
    assert classify(generic_review).study_type_code == "OBSERVATIONAL_STUDY"


async def test_p1_09_body_bearing_all_channel_cache_is_reused_by_import(
    server, test_settings, monkeypatch
):
    from dataclasses import replace

    from app.services.rag.fulltext_fetcher import _key, acquire, cached
    from app.services.rag.pubmed_client import _clock, _remember
    from app.services.rag.schemas import PubMedVerifyItem

    client = PubMedClient(test_settings, httpx.MockTransport(server))
    item = PubMedVerifyItem(pmid="1", pmcid="PMC1", title="Article", has_abstract=True)
    pmc = await client.inspect_pmc_fulltext("PMC1")
    now = _clock()
    monkeypatch.setattr("app.services.rag.pubmed_client._clock", lambda: now + 181)
    # Simulate a prior ALL_CHANNELS verification whose body cache is still alive
    # while the PMC cache has degraded to an empty metadata shell.
    _remember(_key(client, item), replace(pmc, source_channel="EUROPE_PMC"))
    got, complete = cached(client, item)
    assert complete and got and got.available and got.text
    assert got.source_channel == "EUROPE_PMC"
    before = len(server.requests)
    reused = await acquire(client, item)
    assert reused.available and reused.text and reused.source_channel == "EUROPE_PMC"
    assert len(server.requests) == before


async def test_p1_09_metadata_only_cache_is_not_reported_as_verified(
    server, test_settings, monkeypatch
):
    from app.services.rag.fulltext_fetcher import acquire, cached
    from app.services.rag.pubmed_client import _clock
    from app.services.rag.schemas import PubMedVerifyItem

    client = PubMedClient(test_settings, httpx.MockTransport(server))
    item = PubMedVerifyItem(pmid="1", pmcid="PMC1")
    assert (await client.inspect_pmc_fulltext("PMC1")).available
    assert cached(client, item)[0].text
    monkeypatch.setattr("app.services.rag.pubmed_client._clock", lambda: _clock() + 181)
    # Hot text is evicted; only the metadata shell remains. It may not be shown as VERIFIED.
    meta = client.cached_fulltext("PMC1")
    assert meta is not None and meta.available and not meta.text
    assert cached(client, item) == (None, False)
    got = await acquire(client, item)
    assert got.available and got.text and cached(client, item)[0] is not None


async def test_p2_04_single_upload_invalid_pdf_returns_clear_422(api):
    c, _, _ = api
    response = await c.post(
        "documents",
        data={"title": "Broken PDF"},
        files={"file": ("broken.pdf", b"%PDF-bad", "application/pdf")},
    )
    assert response.status_code == 422, response.text
    assert "PDF" in response.json()["detail"]
