"""NCBI-only literature client with no clinical dependencies."""

import asyncio
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Literal
from xml.etree import ElementTree as ET

import httpx

from app.core.config import Settings
from app.services.rag.ingestion import normalize_doi
from app.services.rag.pubmed_classifier import FILTERS
from app.services.rag.pubmed_query import identifier, validate_term
from app.services.rag.schemas import FulltextChannel, FulltextReasonCode, PubMedArticle
from app.services.rag.schemas import FulltextStatus as FulltextStatus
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


_LicenseReason = Literal[
    "OK",
    "NO_PMCID",
    "OAI_UNAVAILABLE",
    "LICENSE_MISSING",
    "LICENSE_RESTRICTED",
    "LICENSE_CONFLICT",
    "LICENSE_UNRECOGNIZED",
    "BODY_MISSING",
    "NETWORK_ERROR",
]
_MESSAGES = {
    "OK": "已核验开放许可及全文",
    "NO_PMCID": "无有效 PMC 编号",
    "OAI_UNAVAILABLE": "PMC 未提供匹配的全文记录",
    "LICENSE_MISSING": "缺少文章主体许可",
    "LICENSE_RESTRICTED": "文章许可限制全文使用",
    "LICENSE_CONFLICT": "文章许可声明不一致",
    "LICENSE_UNRECOGNIZED": "无法确认文章的开放许可",
    "BODY_MISSING": "未获取到有效正文段落",
    "NETWORK_ERROR": "全文服务连接超时或异常，请稍后重试",
    "RATE_LIMITED": "全文服务请求受限，请稍后重试",
    "SOURCE_UNAVAILABLE": "未找到可用的开放全文来源",
    "LICENSE_ERROR": "无法确认开放许可",
    "PARSE_ERROR": "全文格式异常或无法安全解析",
    "INCOMPLETE_CONTENT": "未获取到完整正文",
}


def fulltext_reason_message(code: str) -> str:
    return _MESSAGES[code]


@dataclass(frozen=True)
class FulltextFetchResult:
    available: bool
    text: str
    license: str
    reason_code: FulltextReasonCode
    reason_message: str

    source_channel: FulltextChannel = ""
    source_url: str = ""
    license_blocked: bool = False

    @property
    def retryable(self) -> bool:
        return self.reason_code in {"NETWORK_ERROR", "RATE_LIMITED"}


def _result(
    code: _LicenseReason | FulltextReasonCode, text: str = "", label: str = ""
) -> FulltextFetchResult:
    public: FulltextReasonCode
    if code in {
        "LICENSE_MISSING",
        "LICENSE_RESTRICTED",
        "LICENSE_CONFLICT",
        "LICENSE_UNRECOGNIZED",
    }:
        public = "LICENSE_ERROR"
    elif code in {"NO_PMCID", "OAI_UNAVAILABLE"}:
        public = "SOURCE_UNAVAILABLE"
    elif code == "BODY_MISSING":
        public = "INCOMPLETE_CONTENT"
    else:
        public = code
    return FulltextFetchResult(
        code == "OK",
        text,
        label,
        public,
        fulltext_reason_message(code),
        license_blocked=code in {"LICENSE_RESTRICTED", "LICENSE_CONFLICT", "LICENSE_UNRECOGNIZED"},
    )


class _Oversize(PubMedError):
    pass


async def bounded_body(response: httpx.Response, maximum: int) -> bytes:
    if (
        response.headers.get("content-encoding", "identity").lower() != "identity"
        or int(response.headers.get("content-length", "0")) > maximum
    ):
        raise _Oversize()
    data = bytearray()
    async for block in response.aiter_bytes():
        if len(data) + len(block) > maximum:
            raise _Oversize()
        data.extend(block)
    return bytes(data)


class _ParseError(PubMedError):
    pass


class _RateLimited(PubMedError):
    pass


class _NetworkError(PubMedError):
    pass


_Key = tuple[str, ...]
_cache_lock = threading.Lock()
_metadata: OrderedDict[_Key, tuple[float, FulltextFetchResult]] = OrderedDict()
_hot: OrderedDict[_Key, tuple[float, str, int]] = OrderedDict()
_clock = time.monotonic


def clear_fulltext_cache() -> None:
    with _cache_lock:
        _metadata.clear()
        _hot.clear()


def _cached(key: _Key, *, require_body: bool = False) -> FulltextFetchResult | None:
    with _cache_lock:
        now = _clock()
        entry = _metadata.get(key)
        if not entry or entry[0] <= now:
            _metadata.pop(key, None)
            _hot.pop(key, None)
            return None
        _metadata.move_to_end(key)
        meta = entry[1]
        if not require_body or not meta.available:
            return meta
        body = _hot.get(key)
        if not body or body[0] <= now:
            _hot.pop(key, None)
            return None
        _hot.move_to_end(key)
        return replace(meta, text=body[1])


def _remember(key: _Key, result: FulltextFetchResult) -> None:
    if result.retryable:
        return
    size = len(result.text.encode())
    with _cache_lock:
        now = _clock()
        _metadata[key] = (now + 1800, replace(result, text=""))
        _metadata.move_to_end(key)
        if len(_metadata) > 512:
            oldest, _ = _metadata.popitem(last=False)
            _hot.pop(oldest, None)
        _hot.pop(key, None)
        if 0 < size <= 1_900_000:
            _hot[key] = (now + 180, result.text, size)
            while len(_hot) > 16 or sum(v[2] for v in _hot.values()) > 1_900_000:
                _hot.popitem(last=False)


_CC_URL = re.compile(
    r"https?://(?:www\.)?creativecommons\.org/(licenses/by(?:-nc)?(?:-sa|-nd)?|publicdomain/(?:zero|mark))/([1-4]\.0)/?",
    re.I | re.ASCII,
)
_RESTRICTED = re.compile(
    r"\b(?:all rights (?:are )?reserved|not (?:licensed|permitted|available|covered|granted|"
    r"(?:an? )?(?:cc|creative commons))|no re-?use|permission (?:is )?required|"
    r"protected by copyright|proprietary|closed(?:[ -]access)?|restricted(?:[ -]use)?|"
    r"not (?:an? )?open[ -]access|(?:article|work|paper) (?:itself )?is (?:restricted|closed)|"
    r"(?:not|no)\b[^.!?]*\bpublic[ -]domain)\b"
)
_CC_BY = re.compile(r"\bcc[ -](by(?:[ -]nc)?(?:[ -](?:sa|nd))?)\b")
_ATTRIBUTION = re.compile(
    r"\bcreative commons attribution(?:[ -](non[ -]?commercial))?"
    r"(?:[ -](share[ -]?alike|no[ -]?deriv(?:ative)?s?))?\b"
)


def _href(node: ET.Element) -> str:
    return (node.get("{http://www.w3.org/1999/xlink}href") or node.get("href") or "").strip()


def _material_notice(sentence: str) -> bool:
    # Scope the exception to a material subject. A separate article claim always wins.
    if not re.match(
        r"^(?:if )?(?:the )?(?:images?|figures?|tables?|illustrations?|"
        r"(?:other )?third[ -]party (?:materials?|images?)|material is not included)\b",
        sentence,
    ):
        return False
    remaining = sentence.replace("not permitted by statutory regulation", "")
    remaining = re.sub(
        r"^((?:the )?(?:third[ -]party materials?|figures?|images?) (?:is|are) )not covered",
        r"\1excluded",
        remaining,
    )
    if _RESTRICTED.search(remaining):
        return False
    if re.search(
        r"\b(?:article|paper|work|publication) (?:itself |as a whole )?"
        r"(?:is|are|has|may|can|requires?|remains?|must|and)\b|"
        r"non[ -]commercial (?:use|purposes?) only",
        sentence,
    ):
        return False
    return bool(
        re.search(r"\b(?:included|excluded|credit line|permission|not covered)\b", sentence)
    )


def _license_prose(node: ET.Element) -> tuple[str, list[str]]:
    # Keep links attached to their sentences while separating inline tags and ALI URLs.
    links: list[str] = []

    def inline(part: ET.Element, in_paragraph: bool = False) -> str:
        if part.tag == "license_ref":
            return ""
        if part.tag == "ext-link" and in_paragraph:
            links.append(_href(part) or _text(part))
            return f" \0{len(links) - 1}\0 " + re.sub(r"https?://\S+", "", _text(part))
        pieces = [part.text or ""]
        for child in part:
            pieces.extend(
                [inline(child, in_paragraph or part.tag == "license-p"), child.tail or ""]
            )
        return " ".join(pieces)

    prose = " ".join(inline(node).lower().split())
    retained = []
    urls: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", prose):
        if _material_notice(sentence):
            continue
        if not _RESTRICTED.search(sentence) and re.search(
            r"\b(?:cc0|public domain dedication)\b.*\bwaiver\b.*\bapplies to (?:the )?data\b",
            sentence,
        ):
            continue
        retained.append(sentence)
        urls.extend(links[int(i)] for i in re.findall(r"\0(\d+)\0", sentence))
    return " ".join(retained), urls


def _license(node: ET.Element) -> tuple[_LicenseReason, str, str]:
    kind = re.sub(r"[\s_]+", "-", node.get("license-type", "").strip().lower())
    if kind in {
        "closed",
        "proprietary",
        "restricted",
        "closed-access",
        "restricted-use",
        "no-reuse",
        "rights-reserved",
        "subscription",
        "paywall",
    }:
        return "LICENSE_RESTRICTED", "", ""
    if kind not in {
        "",
        "open-access",
        "openaccess",
        "cc0",
        "public-domain",
        "publicdomain",
    } and not _CC_BY.fullmatch(kind):
        return "LICENSE_UNRECOGNIZED", "", ""
    prose, links = _license_prose(node)
    if _RESTRICTED.search(prose):
        return "LICENSE_RESTRICTED", "", ""
    href = _href(node)
    refs = [_text(ref) for ref in node.iter("license_ref")]
    urls = ([href] if href else []) + refs
    labels: set[str] = set()
    versions: set[str] = set()
    for url in urls or links:
        match = _CC_URL.fullmatch(url)
        if not match:
            return "LICENSE_UNRECOGNIZED", "", ""
        path = match[1].lower()
        labels.add(
            "CC " + path.split("/")[1].upper()
            if path.startswith("licenses/")
            else "CC0"
            if path.endswith("zero")
            else "Public Domain"
        )
        versions.add(match[2])

    for match in _CC_BY.finditer(kind + " " + prose):
        labels.add("CC " + match[1].upper().replace(" ", "-"))
    for match in _ATTRIBUTION.finditer(prose):
        suffix = "-NC" if match[1] else ""
        if match[2]:
            suffix += "-SA" if match[2].startswith("share") else "-ND"
        labels.add("CC BY" + suffix)
    if kind == "cc0" or re.search(r"\bcc0\b|creative commons zero", prose):
        labels.add("CC0")
    if kind in {"publicdomain", "public-domain"} or re.fullmatch(
        r"public[ -]domain(?: dedication)?\.?", prose
    ):
        labels.add("Public Domain")
    if len(labels) > 1 or len(versions) > 1:
        return "LICENSE_CONFLICT", "", ""
    label = next(iter(labels), "")
    if re.search(r"\bnon[ -]?commercial (?:use|purposes?) only\b", prose) and "-NC" not in label:
        return "LICENSE_CONFLICT" if label else "LICENSE_RESTRICTED", "", ""
    if not label:
        return "LICENSE_UNRECOGNIZED", "", ""
    return "OK", label, next(iter(versions), "")


def _fulltext(root: ET.Element) -> FulltextFetchResult:
    if root.tag == "error" or root.find(".//error") is not None:
        return _result("OAI_UNAVAILABLE")
    article = root if root.tag == "article" else root.find(".//metadata/article")
    if article is None:
        return _result("OAI_UNAVAILABLE")
    nodes = article.findall("front/article-meta/permissions/license") or article.findall(
        "permissions/license"
    )
    if not nodes:
        for permissions in article.findall("front/article-meta/permissions") + article.findall(
            "permissions"
        ):
            if _RESTRICTED.search(_text(permissions).lower()):
                return _result("LICENSE_RESTRICTED")
        return _result("LICENSE_MISSING")
    label = version = ""
    for node in nodes:
        code, current, v = _license(node)
        if code != "OK":
            return _result(code)
        if (label and current != label) or (version and v and version != v):
            return _result("LICENSE_CONFLICT")
        label, version = current, v or version
    parts = []
    has_paragraph = False
    body = article.find("body")
    if body is not None:
        for n in body.iter():
            if n.tag in {"title", "p"} and (text := _text(n)):
                has_paragraph |= n.tag == "p"
                parts.append(("## " if n.tag == "title" else "") + text)
    if not has_paragraph:
        return _result("BODY_MISSING")
    return _result("OK", "\n\n".join(parts), label)


def _pmids(ids: list[str]) -> str:
    if not ids or not all(re.fullmatch(r"[1-9][0-9]{0,8}", i) for i in ids):
        raise ValueError("PMID 无效")
    return ",".join(ids)


def _redirect_url(response: httpx.Response, api_key: str | None) -> httpx.URL:
    location = response.headers.get("location")
    if not location or response.url.scheme != "https":
        raise PubMedError()
    target = response.url.join(location)
    if not target.query and response.url.query:
        target = target.copy_with(query=response.url.query)
    if (
        target.scheme != "https"
        or target.userinfo
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)*ncbi\.nlm\.nih\.gov", target.host)
        or any(name.lower() == "api_key" for name in target.params)
        or (
            api_key
            and any(
                api_key in name or api_key in value for name, value in target.params.multi_items()
            )
        )
    ):
        raise PubMedError()
    return target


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
            post = "api_key" in params
            target = httpx.URL(url) if post else httpx.URL(url, params=params)
            redirects = 0
            limited = False
            for attempt in range(3):
                try:
                    while True:
                        await _throttle(1 / (8 if s.ncbi_api_key else 3))
                        # Preserve the form body even on 301/302. Never move credentials to GET.
                        async with client.stream(
                            "POST" if post else "GET",
                            target,
                            data=params if post else None,
                            headers={"Accept-Encoding": "identity"},
                        ) as res:
                            limited = res.status_code == 429
                            if limited or res.status_code >= 500:
                                break
                            if res.status_code in {301, 302, 307, 308} and redirects < 2:
                                target = _redirect_url(res, s.ncbi_api_key)
                                redirects += 1
                                continue
                            if not res.is_success:
                                raise PubMedError()
                            if xml:
                                data = await bounded_body(
                                    res,
                                    s.fulltext_max_download_bytes
                                    if endpoint == s.ncbi_pmc_oai_base_url
                                    else 32_000_000,
                                )
                                return await run_blocking(_xml, data)
                            await res.aread()
                            return res.json()
                except (ValueError, ET.ParseError, httpx.InvalidURL):
                    raise _ParseError() from None
                except httpx.TransportError:
                    limited = False
                if attempt < 2:
                    await asyncio.sleep(0.5 * 2**attempt)
        if limited:
            raise _RateLimited()
        raise _NetworkError()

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

    async def elink_fulltext_links(self, pmids: list[str]) -> dict[str, list[str]]:
        _pmids(pmids)
        root = await self._request(
            "elink.fcgi", dict(dbfrom="pubmed", id=pmids, cmd="llinks", retmode="xml"), xml=True
        )
        results: dict[str, list[str]] = {}
        for group in root.findall(".//IdUrlSet"):
            uid = _text(group, "Id")
            if uid in pmids:
                results[uid] = [
                    _text(u) for u in group.findall("ObjUrl/Url") if _text(u).startswith("https://")
                ]
        return results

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

    def cached_fulltext(self, pmcid: str | None) -> FulltextFetchResult | None:
        if not pmcid:
            return None
        return _cached((self.settings.ncbi_pmc_oai_base_url, pmcid))

    async def inspect_pmc_fulltext(self, pmcid: str | None) -> FulltextFetchResult:
        if not pmcid or not re.fullmatch(r"PMC[1-9][0-9]{0,11}", pmcid):
            return _result("NO_PMCID")
        key = (self.settings.ncbi_pmc_oai_base_url, pmcid)
        if cached := _cached(key, require_body=True):
            return cached
        expected = "oai:pubmedcentral.nih.gov:" + pmcid[3:]
        try:
            root = await self._request(
                key[0], dict(verb="GetRecord", metadataPrefix="pmc", identifier=expected), xml=True
            )
            actual = _text(root, ".//record/header/identifier")
            if actual and actual != expected:
                result = _result("OAI_UNAVAILABLE")
            else:
                result = await run_blocking(_fulltext, root)
                if result.available:
                    result = replace(
                        result,
                        source_channel="PMC",
                        source_url=f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/",
                    )
        except _RateLimited:
            return _result("RATE_LIMITED")
        except _Oversize:
            result = _result("INCOMPLETE_CONTENT")
        except _ParseError:
            result = _result("PARSE_ERROR")
        except _NetworkError:
            return _result("NETWORK_ERROR")
        except PubMedError:
            result = _result("OAI_UNAVAILABLE")
        _remember(key, result)
        return result

    async def fetch_pmc_fulltext(self, pmcid: str) -> tuple[str, str] | None:
        result = await self.inspect_pmc_fulltext(pmcid)
        return (result.text, result.license) if result.available else None
