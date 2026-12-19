"""NCBI-only literature client with no clinical dependencies."""

import asyncio
import re
import threading
import time
from typing import Any
from xml.etree import ElementTree as ET

import httpx

from app.core.config import Settings
from app.services.rag.ingestion import normalize_doi
from app.services.rag.pubmed_classifier import FILTERS
from app.services.rag.pubmed_query import identifier, validate_term
from app.services.rag.schemas import PubMedArticle
from app.services.rag.workers import run_blocking


class PubMedError(Exception):
    """Upstream error without URL, identifiers, response body or credentials."""


_guard = threading.Lock()
_last = 0.0


async def _throttle(interval: float) -> None:
    global _last
    while True:
        with _guard:
            delay = _last + interval - time.monotonic()
            if delay <= 0:
                _last = time.monotonic()
                return
        await asyncio.sleep(delay)


def _xml(data: bytes) -> ET.Element:
    # PubMed sends a PUBLIC doctype. Reject internal subsets and non-UTF encodings.
    if (
        len(data) > 32_000_000
        or b"\0" in data
        or re.search(rb"<!ENTITY|<!DOCTYPE[^>]*\[", data, re.I)
    ):
        raise PubMedError()
    root = ET.fromstring(data.decode("utf-8-sig"))
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    if root.find(".//ERROR") is not None:
        raise PubMedError()
    return root


def _text(node: ET.Element, path: str = ".") -> str:
    child = node.find(path) if path != "." else node
    return " ".join("".join(child.itertext()).split()) if child is not None else ""


def _year(raw: str) -> int:
    match = re.search(r"\b(?:18|19|20)\d{2}\b", raw)
    return int(match[0]) if match else 0


def _articles(root: ET.Element) -> list[PubMedArticle]:
    articles = []
    for record in root.findall(".//PubmedArticle"):
        article = record.find("MedlineCitation/Article")
        if article is None:
            continue
        ids = {
            node.get("IdType"): _text(node)
            for node in record.findall("PubmedData/ArticleIdList/ArticleId")
        }
        abstract = []
        for part in article.findall("Abstract/AbstractText"):
            label = part.get("Label") or part.get("NlmCategory")
            if _text(part):
                abstract.append(
                    (f"{label}: " if label and label != "UNASSIGNED" else "") + _text(part)
                )
        authors = []
        for author in article.findall("AuthorList/Author"):
            name = _text(author, "CollectiveName") or " ".join(
                filter(
                    None,
                    (
                        _text(author, "ForeName") or _text(author, "Initials"),
                        _text(author, "LastName"),
                        _text(author, "Suffix"),
                    ),
                )
            )
            if name:
                authors.append(name)
        articles.append(
            PubMedArticle(
                pmid=_text(record, "MedlineCitation/PMID"),
                pmcid=ids.get("pmc"),
                doi_normalized=normalize_doi(
                    ids.get("doi") or _text(article, "ELocationID[@EIdType='doi']")
                ),
                title=_text(article, "ArticleTitle"),
                abstract="\n\n".join(abstract),
                authors=authors,
                journal=_text(article, "Journal/Title"),
                journal_abbr=_text(article, "Journal/ISOAbbreviation"),
                year=_year(
                    _text(article, "Journal/JournalIssue/PubDate/Year")
                    or _text(article, "Journal/JournalIssue/PubDate/MedlineDate")
                    or _text(article, "ArticleDate/Year")
                ),
                publication_types=[
                    _text(t) for t in article.findall("PublicationTypeList/PublicationType")
                ],
                mesh_terms=[
                    _text(t)
                    for t in record.findall(
                        "MedlineCitation/MeshHeadingList/MeshHeading/DescriptorName"
                    )
                ],
            )
        )
    return articles


def _license(node: ET.Element) -> str | None:
    href = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")
    value = " ".join([node.get("license-type", ""), _text(node)]).lower()
    if node.get("license-type", "").lower() in {"closed", "proprietary", "restricted"}:
        return None
    if re.search(
        r"all rights reserved|not (?:licensed|permitted)|no reuse|not available|not covered|"
        r"permission required|not granted|not (?:a |an )?(?:cc|creative commons)",
        value,
    ):
        return None
    if not href:
        link = node.find(".//ext-link")
        if link is not None:
            href = link.get("{http://www.w3.org/1999/xlink}href") or None
    if href:
        url = re.fullmatch(
            r"https?://(?:www\.)?creativecommons\.org/(?:licenses/(by(?:-nc)?(?:-sa|-nd)?)|publicdomain/(zero|mark))/[1-4]\.0/?(?:deed\.[a-z-]+)?",
            href.strip(),
            re.I,
        )
        if not url:
            return None
        label = (
            "CC " + url[1].upper()
            if url[1]
            else ("CC0" if url[2].lower() == "zero" else "Public Domain")
        )
        stated = re.search(r"\bcc[ -](by(?:[ -]nc)?(?:[ -](?:sa|nd))?)\b", value)
        if stated and label != "CC " + stated[1].upper().replace(" ", "-"):
            return None
        return label
    if re.search(r"\bcc0\b|creative commons zero", value):
        return "CC0"
    if re.fullmatch(r"\s*(?:public domain|public-domain)(?: dedication)?\s*", value):
        return "Public Domain"
    cc = re.search(r"\bcc[ -](by(?:[ -]nc)?(?:[ -](?:sa|nd))?)\b", value)
    if cc:
        return "CC " + cc[1].upper().replace(" ", "-")
    if re.search(
        r"creative commons attribution(?: [1-4]\.0)? (?:international )?licen[sc]e", value
    ):
        return "CC BY"
    return None


def _fulltext(root: ET.Element) -> tuple[str, str] | None:
    if root.find(".//error") is not None:
        return None
    article = root.find(".//metadata/article")
    if article is None:
        article = root if root.tag == "article" else root.find(".//article")
    if article is None:
        return None
    license_nodes = article.findall("front/article-meta/permissions/license") or article.findall(
        "permissions/license"
    )
    labels = {_license(n) for n in license_nodes}
    body = article.find("body")
    if len(labels) != 1 or None in labels or body is None:
        return None
    parts = []
    for n in body.iter():
        if n.tag in {"title", "p"} and _text(n):
            parts.append(("## " if n.tag == "title" else "") + _text(n))
    if not parts and body.text and body.text.strip():
        parts.append(body.text.strip())
    if not any(not p.startswith("## ") for p in parts):
        return None
    return "\n\n".join(parts), str(labels.pop())


def _pmids(ids: list[str]) -> str:
    if not ids or not all(re.fullmatch(r"[1-9][0-9]{0,8}", i) for i in ids):
        raise ValueError("PMID 无效")
    return ",".join(ids)


class PubMedClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    async def _request(self, endpoint: str, params: dict[str, Any], *, xml: bool = False) -> Any:
        s = self.settings
        eutils = endpoint.endswith(".fcgi")
        url = s.ncbi_eutils_base_url.rstrip("/") + "/" + endpoint if eutils else endpoint
        if eutils or endpoint == s.ncbi_idconv_base_url:
            params["tool"] = s.ncbi_tool
            if s.ncbi_email:
                params["email"] = s.ncbi_email
        # HTTPX logs request URLs. Put E-utilities credentials in the form body only.
        if eutils and s.ncbi_api_key:
            params["api_key"] = s.ncbi_api_key
        headers = {"User-Agent": s.ncbi_tool + (f" ({s.ncbi_email})" if s.ncbi_email else "")}
        async with httpx.AsyncClient(
            transport=self.transport,
            timeout=s.pubmed_timeout_seconds,
            headers=headers,
            trust_env=False,
        ) as client:
            for attempt in range(3):
                await _throttle(1 / (8 if s.ncbi_api_key else 3))
                try:
                    if "api_key" in params:
                        res = await client.post(url, data=params)
                    else:
                        res = await client.get(url, params=params)
                    if res.status_code != 429 and res.status_code < 500:
                        if not res.is_success:
                            raise PubMedError()
                        return await run_blocking(_xml, res.content) if xml else res.json()
                except httpx.TransportError:
                    pass
                except (ValueError, ET.ParseError):
                    raise PubMedError() from None
                if attempt < 2:
                    await asyncio.sleep(0.5 * 2**attempt)
        raise PubMedError()

    async def esearch(
        self,
        term: str,
        *,
        sort: str = "relevance",
        retstart: int = 0,
        retmax: int = 20,
        year_from: int | None = None,
        year_to: int | None = None,
        pub_types: list[str] | None = None,
        fulltext_only: bool = False,
    ) -> dict[str, Any]:
        if not identifier(term.removesuffix("[aid]")).get("doi"):
            validate_term(term)
        if pub_types:
            if not all(t in FILTERS for t in pub_types):
                raise ValueError("未知研究类型")
            term = f"({term}) AND (" + " OR ".join(FILTERS[t] for t in pub_types) + ")"
        if fulltext_only:
            term = f"({term}) AND free full text[sb]"
        params: dict[str, Any] = dict(
            db="pubmed", term=term, sort=sort, retstart=retstart, retmax=retmax, retmode="json"
        )
        if year_from or year_to:
            params.update(datetype="pdat", mindate=year_from or 1000, maxdate=year_to or 3000)
        data = (await self._request("esearch.fcgi", params))["esearchresult"]
        return dict(
            total=int(data["count"]),
            pmids=data["idlist"],
            translated_query=data.get("querytranslation", term),
        )

    async def esummary(self, pmids: list[str]) -> list[PubMedArticle]:
        data = (
            await self._request(
                "esummary.fcgi", dict(db="pubmed", id=_pmids(pmids), retmode="json")
            )
        )["result"]
        out = []
        for uid in pmids:
            if uid not in data or "error" in data[uid]:
                continue
            r = data[uid]
            ids = {i["idtype"]: i["value"] for i in r.get("articleids", [])}
            out.append(
                PubMedArticle(
                    pmid=uid,
                    title=r["title"],
                    authors=[a["name"] for a in r.get("authors", [])],
                    journal=r.get("fulljournalname") or r.get("source", ""),
                    journal_abbr=r.get("source", ""),
                    year=_year(r.get("pubdate", "")),
                    doi_normalized=normalize_doi(ids.get("doi") or r.get("elocationid")),
                    pmcid=ids.get("pmc"),
                    publication_types=r.get("pubtype", []),
                )
            )
        return out

    async def efetch_pubmed(self, pmids: list[str]) -> list[PubMedArticle]:
        root = await self._request(
            "efetch.fcgi", dict(db="pubmed", id=_pmids(pmids), retmode="xml"), xml=True
        )
        articles = await run_blocking(_articles, root)
        return [a for a in articles if a.pmid in pmids]

    async def elink_pmc(self, pmids: list[str]) -> dict[str, str]:
        _pmids(pmids)
        root = await self._request(
            "elink.fcgi",
            dict(dbfrom="pubmed", db="pmc", linkname="pubmed_pmc", id=pmids, retmode="xml"),
            xml=True,
        )
        result = {}
        for row in root.findall(".//LinkSet"):
            uid = _text(row, "IdList/Id")
            link = _text(row, "LinkSetDb/Link/Id")
            if uid in pmids and link.isdigit():
                result[uid] = "PMC" + link
        return result

    async def convert_ids(self, ids: list[str]) -> list[dict[str, str]]:
        if not ids or not all(identifier(item) for item in ids):
            raise ValueError("标识符无效")
        records: list[dict[str, str]] = (
            await self._request(
                self.settings.ncbi_idconv_base_url,
                dict(
                    ids=",".join(next(iter(identifier(item).values())) for item in ids),
                    format="json",
                ),
            )
        )["records"]
        return records

    async def resolve(self, ids: dict[str, str]) -> list[str]:
        if "pmid" in ids:
            return [ids["pmid"]]
        try:
            records = await self.convert_ids(list(ids.values()))
            matches = [str(r["pmid"]) for r in records if r.get("pmid")]
            if matches:
                return matches
        except PubMedError:
            if "doi" not in ids:
                raise
        if "doi" in ids:
            return list((await self.esearch(ids["doi"] + "[aid]"))["pmids"])
        return []

    async def fetch_pmc_fulltext(self, pmcid: str) -> tuple[str, str] | None:
        if not re.fullmatch(r"PMC[1-9][0-9]{0,11}", pmcid):
            return None
        try:
            root = await self._request(
                self.settings.ncbi_pmc_oai_base_url,
                dict(
                    verb="GetRecord",
                    metadataPrefix="pmc",
                    identifier="oai:pubmedcentral.nih.gov:" + pmcid[3:],
                ),
                xml=True,
            )
            expected = "oai:pubmedcentral.nih.gov:" + pmcid[3:]
            actual = _text(root, ".//record/header/identifier")
            if actual and actual != expected:
                return None
            return await run_blocking(_fulltext, root)
        except PubMedError:
            return None
