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
from app.models import AiReport, KnowledgeChunk, User, Wound
from app.services.ai.orchestrator import generate_and_persist_report, list_wound_reports
from app.services.ai.schemas import DraftClaim, StructuredClinicalDraft
from app.services.ai.verifier import verify_clinical_draft
from app.services.rag import retrieve_evidence
from app.services.rag.pubmed_classifier import classify
from app.services.rag.pubmed_client import PubMedClient, PubMedError, _xml
from app.services.rag.pubmed_query import (
    clear_translation_cache,
    identifier,
    links,
    translate_query,
)
from app.services.rag.schemas import PubMedArticle
from app.services.seed_service import seed_demo_data_if_empty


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
        path = req.url.path.split("/")[-1]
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
        if path == "v1.0":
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
    hits = (await c.post("pubmed/search", json=payload)).json()["items"]
    assert [h["local_status"] for h in hits] == ["IN_LIBRARY", "UPGRADABLE_ABSTRACT"]
    assert all(i["status"] == "DUPLICATE" for i in (await submit(c, "1", "5"))["items"])
    server.full.add("2")
    upgraded = (await submit(c, "2"))["items"][0]
    key = upgraded["doc_id"]
    assert upgraded["status"] == "UPGRADED" and key == batch["items"][1]["doc_id"]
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
        ("case-control study", "OBSERVATIONAL_STUDY"),
        ("cross sectional study", "OBSERVATIONAL_STUDY"),
        ("caseXcontrol", "OTHER"),
        ("crossXsectional", "OTHER"),
        ("nonrandomized trial", "OTHER"),
    ],
)
def test_study_type_boundaries(text, expected):
    assert classify(PubMedArticle(pmid="1", title=text)).study_type_code == expected
