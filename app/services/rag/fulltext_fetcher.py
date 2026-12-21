"""Bounded acquisition of openly licensed articles. No clinical context or credentials."""

import asyncio
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin
from xml.etree import ElementTree as ET

import httpx

from app.services.rag.ingestion import normalize_doi
from app.services.rag.pubmed_client import FulltextFetchResult as Result
from app.services.rag.pubmed_client import (
    PubMedClient,
    PubMedError,
    _cached,
    _fulltext,
    _license,
    _NetworkError,
    _Oversize,
    _RateLimited,
    _remember,
    _result,
    _xml,
    bounded_body,
)
from app.services.rag.schemas import FulltextReasonCode, VerifyStrategy
from app.services.rag.schemas import PubMedVerifyItem as Item
from app.services.rag.workers import run_blocking


class _Failure(Exception):
    def __init__(self, code: FulltextReasonCode):
        self.code = code


async def _pin(url: httpx.URL, mock: bool) -> httpx.URL:
    """Resolve once per hop. Connect to the checked IP, retaining TLS SNI and Host."""
    host = url.host
    if (
        url.scheme != "https"
        or url.userinfo
        or url.port not in (None, 443)
        or not host
        or host.rstrip(".").endswith(("localhost", ".local", ".internal"))
        or len(str(url)) > 2048
    ):
        raise _Failure("SOURCE_UNAVAILABLE")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host):
            raise _Failure("SOURCE_UNAVAILABLE") from None
        if mock:  # MockTransport has no socket and must not resolve external names.
            return url
        rows = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(str(row[4][0])) for row in rows]
    if not addresses or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or (isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))
        for ip in addresses
    ):
        raise _Failure("SOURCE_UNAVAILABLE")
    return url.copy_with(host=str(addresses[0]))


async def _download(client: PubMedClient, url: str) -> tuple[str, bytes]:
    maximum = client.settings.fulltext_max_download_bytes
    target = httpx.URL(url)
    for hop in range(6):
        pinned = await _pin(target, isinstance(client.transport, httpx.MockTransport))
        # A separate pool prevents TLS connection reuse across pinned virtual hosts.
        async with (
            httpx.AsyncClient(transport=client.transport, trust_env=False, timeout=None) as http,
            http.stream(
                "GET",
                pinned,
                headers={"Host": target.netloc.decode(), "Accept-Encoding": "identity"},
                extensions={"sni_hostname": target.host},
            ) as response,
        ):
            if (
                response.status_code in {301, 302, 303, 307, 308}
                and hop < 5
                and response.headers.get("location")
            ):
                target = target.join(response.headers["location"])
                continue
            if response.status_code == 429:
                raise _Failure("RATE_LIMITED")
            if response.status_code >= 500:
                raise _Failure("NETWORK_ERROR")
            if response.status_code != 200:
                raise _Failure("SOURCE_UNAVAILABLE")
            try:
                return str(target), await bounded_body(response, maximum)
            except _Oversize:
                raise _Failure("INCOMPLETE_CONTENT") from None
    raise _Failure("SOURCE_UNAVAILABLE")


def _source(url: str) -> str:
    # Do not persist signed query parameters or fragments.
    return str(httpx.URL(url).copy_with(query=None, fragment=None))[:512]


async def _europe(client: PubMedClient, item: Item) -> Result:
    base = client.settings.europe_pmc_base_url.rstrip("/")
    pmcid = item.pmcid
    if not pmcid or not re.fullmatch(r"PMC[1-9]\d{0,11}", pmcid):
        query = httpx.QueryParams(query=f"EXT_ID:{item.pmid} AND SRC:MED", format="json")
        _, raw = await _download(client, f"{base}/search?{query}")
        records = json.loads(raw)["resultList"]["result"]
        pmcid = next(
            (
                row.get("pmcid")
                for row in records
                if row.get("isOpenAccess") == "Y"
                and str(row.get("pmid", row.get("id", item.pmid))) == item.pmid
            ),
            None,
        )
        if not pmcid or not re.fullmatch(r"PMC[1-9]\d{0,11}", pmcid):
            return _result("SOURCE_UNAVAILABLE")
    url, xml = await _download(client, f"{base}/{pmcid}/fullTextXML")
    root = await run_blocking(_xml, xml)
    for node in root.findall("front/article-meta/article-id"):
        if node.get("pub-id-type") == "pmid" and (node.text or "").strip() != item.pmid:
            return _result("SOURCE_UNAVAILABLE")
    res = await run_blocking(_fulltext, root)
    return (
        replace(res, source_channel="EUROPE_PMC", source_url=_source(url)) if res.available else res
    )


_SKIP = {"nav", "header", "footer", "aside", "script", "style", "form", "noscript", "iframe", "svg"}
_VOID = {
    "meta",
    "link",
    "img",
    "input",
    "br",
    "hr",
    "source",
    "area",
    "base",
    "col",
    "embed",
    "param",
    "track",
    "wbr",
}
_GATE = re.compile(
    r"\b(?:captcha|access denied|sign in to (?:read|access)|login required|"
    r"log in to access|subscribe to (?:read|access)|purchase (?:this article|access)|"
    r"paywall|page not found|404 not found|verify you are human|internal server error)\b",
    re.I,
)


class _ArticlePage(HTMLParser):
    def __init__(self, data: bytes):
        super().__init__()
        self.meta: dict[str, list[str]] = {}
        self.pdfs: list[str] = []
        self.html: list[str] = []
        self.rights: list[str] = []
        self.parts: list[tuple[str, str]] = []
        self.hidden: list[str] = []
        self.tag = ""
        self.buf: list[str] = []
        self.blocked = False
        self.restricted = False
        self.feed(data.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        cls = (a.get("class", "") + " " + a.get("id", "")).lower()
        if (
            tag == "input"
            and a.get("type") == "password"
            or re.search(r"captcha|paywall|login-form|access-denied", cls)
        ):
            self.blocked = True
        if (
            self.hidden
            or tag in _SKIP
            or re.search(r"\b(?:advertisement|ads?|sidebar|navigation|references|abstract)\b", cls)
        ):
            if tag not in _VOID:
                self.hidden.append(tag)
            return
        if tag == "meta":
            key = a.get("name", a.get("property", "")).lower()
            value = a.get("content", "").strip()
            if value:
                self.meta.setdefault(key, []).append(value)
                if key in {
                    "dc.rights",
                    "dcterms.rights",
                    "citation_license",
                    "dc.rights.uri",
                    "dcterms.license",
                }:
                    self.rights.append(value)
                elif key == "citation_pdf_url":
                    self.pdfs.insert(0, value)
                elif key == "citation_fulltext_html_url":
                    self.html.append(value)
        href = a.get("href", "")
        if href and tag in {"link", "a"}:
            if "license" in a.get("rel", "").lower().split():
                self.rights.append(href)
            elif (
                re.search(r"\.pdf(?:$|[?#])|/article/download/|/pdf/", href, re.I)
                or "pdf" in cls
                or a.get("type") == "application/pdf"
            ):
                self.pdfs.append(href)
        if tag in {"title", "h1", "h2", "h3", "h4", "p"}:
            self.tag = tag
            self.buf = []

    def handle_data(self, data: str) -> None:
        if not self.hidden and _GATE.search(data):
            self.blocked = True
        if not self.hidden and re.search(
            r"all rights (?:are )?reserved|not licensed under", data, re.I
        ):
            self.restricted = True
        if not self.hidden and self.tag:
            self.buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == self.tag:
            text = " ".join("".join(self.buf).split())
            if text:
                self.parts.append((tag, text))
                if _GATE.search(text) or (
                    tag == "title" and re.search(r"\b(?:error|login|sign in|404)\b", text, re.I)
                ):
                    self.blocked = True
            self.tag = ""

    def identity(self, item: Item) -> bool:
        doi = normalize_doi(item.doi_normalized)
        ids = self.meta.get("citation_doi", []) + self.meta.get("dc.identifier.doi", [])
        titles = self.meta.get("citation_title", []) + self.meta.get("dc.title", [])

        def clean(s: str) -> str:
            return re.sub(r"[\W_]+", "", s.casefold())

        if ids and doi and any(normalize_doi(d) != doi for d in ids):
            return False
        if titles and item.title and any(clean(t) != clean(item.title) for t in titles):
            return False
        return bool((ids and doi) or (titles and clean(item.title)))

    def license_result(self) -> Result:
        if self.restricted:
            return _result("LICENSE_RESTRICTED")
        if not self.rights:
            return _result("LICENSE_MISSING")
        node = ET.Element("license")
        for value in self.rights:
            if value.startswith(("http:", "https:")):
                ET.SubElement(node, "license_ref").text = value
            else:
                ET.SubElement(node, "license-p").text = value
        code, label, _ = _license(node)
        return _result(code, label=label)

    def body(self) -> str:
        started = False
        abstract = False
        out = []
        count = 0
        for tag, text in self.parts:
            if tag.startswith("h"):
                abstract = bool(re.match(r"^(?:abstract|summary|keywords|摘要)\b", text, re.I))
                if re.search(
                    r"\b(?:introduction|methods|materials|results|discussion|"
                    r"conclusions?|case report|full text|background)\b|引言|方法|结果|讨论",
                    text,
                    re.I,
                ):
                    started = True
                if started and not abstract:
                    out.append("## " + text)
            elif tag == "p" and started and not abstract:
                out.append(text)
                count += 1
        return "\n\n".join(out) if count else ""


def _pdf(raw: bytes, pages: int, timeout: float) -> str:
    if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
        raise _Failure("PARSE_ERROR")
    try:
        run = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("_pdf_worker.py")), str(pages)],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise _Failure("NETWORK_ERROR") from None
    if run.returncode == 2:
        raise _Failure("INCOMPLETE_CONTENT")
    if run.returncode:
        raise _Failure("PARSE_ERROR")
    return run.stdout.decode()


async def _landing(client: PubMedClient, item: Item, start: str, deadline: float) -> Result:
    url, data = await _download(client, start)
    page = await run_blocking(_ArticlePage, data)
    if not page.identity(item):
        return _result("SOURCE_UNAVAILABLE")
    license_result = page.license_result()
    if page.blocked and not license_result.license_blocked:
        return _result("SOURCE_UNAVAILABLE")
    if not license_result.available:
        return license_result
    label = license_result.license
    failure = _result("INCOMPLETE_CONTENT")
    for link in list(dict.fromkeys(page.pdfs))[:2]:
        try:
            pdf, raw = await _download(client, urljoin(url, link))
            text = await run_blocking(
                _pdf,
                raw,
                client.settings.fulltext_max_pdf_pages,
                max(0.01, deadline - time.monotonic()),
            )
            if re.search(r"all rights (?:are )?reserved|not licensed under", text[:1500], re.I):
                return _result("LICENSE_RESTRICTED")
            if (
                text
                and not _GATE.search(text)
                and not (
                    re.match(r"abstract\b", text.strip(), re.I)
                    and not re.search(r"\b(?:introduction|methods|discussion)\b", text, re.I)
                )
            ):
                return replace(
                    _result("OK", text, label),
                    source_channel="PUBLISHER_PDF",
                    source_url=_source(pdf),
                )
        except _Failure as exc:
            failure = _result(exc.code)
    if body := page.body():
        return replace(
            _result("OK", body, label), source_channel="PUBLISHER_HTML", source_url=_source(url)
        )
    if page.html:
        other = urljoin(url, page.html[0])
        if other != url:
            url, data = await _download(client, other)
            page = await run_blocking(_ArticlePage, data)
            if page.blocked or not page.identity(item):
                return _result("SOURCE_UNAVAILABLE")
            if (page.rights or page.restricted) and page.license_result().license != label:
                return _result("LICENSE_CONFLICT")
            if body := page.body():
                return replace(
                    _result("OK", body, label),
                    source_channel="PUBLISHER_HTML",
                    source_url=_source(url),
                )
    return failure


async def _publisher(client: PubMedClient, item: Item, deadline: float) -> Result:
    doi = normalize_doi(item.doi_normalized)
    if doi:
        try:
            result = await _landing(
                client, item, "https://doi.org/" + quote(doi, safe="/"), deadline
            )
        except _Failure as exc:
            result = _result(exc.code)
        if result.reason_code != "SOURCE_UNAVAILABLE":
            return result
    try:
        links = await client.elink_fulltext_links([item.pmid])
    except _RateLimited:
        return _result("RATE_LIMITED")
    except _NetworkError:
        return _result("NETWORK_ERROR")
    for url in links.get(item.pmid, [])[:2]:
        result = await _landing(client, item, url, deadline)
        if result.reason_code != "SOURCE_UNAVAILABLE":
            return result
    return _result("SOURCE_UNAVAILABLE")


def _key(client: PubMedClient, item: Item) -> tuple[str, ...]:
    s = client.settings
    return (
        "ALL_CHANNELS",
        s.ncbi_pmc_oai_base_url,
        s.europe_pmc_base_url,
        item.pmid,
        item.pmcid or "",
        normalize_doi(item.doi_normalized) or "",
        item.title.casefold(),
    )


def _cached_pmc(client: PubMedClient, pmcid: str | None) -> Result | None:
    """Return only a body-bearing PMC cache entry; metadata alone is not VERIFIED."""
    if not pmcid:
        return None
    return _cached((client.settings.ncbi_pmc_oai_base_url, pmcid), require_body=True)


def cached(client: PubMedClient, item: Item) -> tuple[Result | None, bool]:
    pmc = _cached_pmc(client, item.pmcid)
    if pmc and (pmc.available or pmc.license_blocked):
        return pmc, True
    all_channels = _cached(_key(client, item), require_body=True)
    return (all_channels, True) if all_channels else (pmc, False)


async def _attempt(seconds: float, fn: Callable[[], Awaitable[Result]]) -> Result:
    try:
        async with asyncio.timeout(seconds):
            return await fn()
    except _Failure as exc:
        return _result(exc.code)
    except (OSError, TimeoutError, httpx.TransportError):
        return _result("NETWORK_ERROR")
    except (
        PubMedError,
        ET.ParseError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        httpx.InvalidURL,
        RecursionError,
    ):
        return _result("PARSE_ERROR")


async def _acquire(client: PubMedClient, item: Item, strategy: VerifyStrategy) -> Result:
    s = client.settings
    end = time.monotonic() + s.fulltext_total_budget_seconds
    key = _key(client, item)
    pmc = _cached_pmc(client, item.pmcid)
    if pmc and pmc.license_blocked:
        return pmc
    # A Verdict that was VERIFIED must carry its body into import. Metadata-only cache
    # entries (hot body evicted) are not enough: continue to the real PMC fetch instead.
    if strategy == "ALL_CHANNELS" and (hit := _cached(key, require_body=True)):
        return hit
    first = await _attempt(
        s.fulltext_pmc_timeout_seconds, lambda: client.inspect_pmc_fulltext(item.pmcid)
    )
    if strategy == "PMC_ONLY" or first.available or first.license_blocked:
        return first
    second = await _attempt(s.fulltext_europe_pmc_timeout_seconds, lambda: _europe(client, item))
    if second.available or second.license_blocked:
        result = second
    else:
        deadline = min(end, time.monotonic() + s.fulltext_publisher_timeout_seconds)
        third = await _attempt(
            s.fulltext_publisher_timeout_seconds, lambda: _publisher(client, item, deadline)
        )
        result = third
        if not third.available and not third.license_blocked:
            failures = [third, second, first]
            priority = [
                "SOURCE_UNAVAILABLE",
                "INCOMPLETE_CONTENT",
                "PARSE_ERROR",
                "LICENSE_ERROR",
                "NETWORK_ERROR",
                "RATE_LIMITED",
            ]
            result = max(failures, key=lambda r: priority.index(r.reason_code))
    _remember(key, result)
    return result


_flights: dict[tuple[asyncio.AbstractEventLoop, tuple[str, ...]], asyncio.Task[Result]] = {}


async def acquire(
    client: PubMedClient, item: Item, strategy: VerifyStrategy = "ALL_CHANNELS"
) -> Result:
    key = (
        asyncio.get_running_loop(),
        _key(client, item)
        if strategy == "ALL_CHANNELS"
        else ("PMC_ONLY", client.settings.ncbi_pmc_oai_base_url, item.pmcid or ""),
    )
    task = _flights.get(key)
    if task is None:

        async def work() -> Result:
            try:
                return await _attempt(
                    client.settings.fulltext_total_budget_seconds,
                    lambda: _acquire(client, item, strategy),
                )
            finally:
                _flights.pop(key, None)

        task = asyncio.create_task(work())
        _flights[key] = task
    return await asyncio.shield(task)
