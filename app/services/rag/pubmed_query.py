"""Translate only explicit literature keywords. Never attach application or patient context."""

import re
from typing import TypedDict

import httpx
import jieba

from app.core.config import Settings
from app.services.rag.ingestion import normalize_doi
from app.services.rag.schemas import PubMedTranslation
from app.services.rag.workers import run_blocking


class Links(TypedDict):
    pubmed_url: str | None
    pmc_url: str | None
    doi_url: str | None


def links(pmid: str | None, pmcid: str | None, doi: str | None) -> Links:
    return Links(
        pubmed_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        if pmid and re.fullmatch(r"[1-9][0-9]{0,8}", pmid)
        else None,
        pmc_url=f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
        if pmcid and re.fullmatch(r"PMC[1-9][0-9]{0,11}", pmcid)
        else None,
        doi_url=f"https://doi.org/{doi}"
        if doi and re.fullmatch(r"10\.[0-9]{4,9}/[-._;()/:a-zA-Z0-9]+", doi) and ".." not in doi
        else None,
    )


def identifier(q: str) -> dict[str, str]:
    for key, pattern in (
        ("pmid", r"(?:PMID:\s*|https?://pubmed\.ncbi\.nlm\.nih\.gov/)?([1-9][0-9]{0,8})/?"),
        (
            "pmcid",
            r"(?:PMCID:\s*|https?://pmc\.ncbi\.nlm\.nih\.gov/articles/)?(PMC[1-9][0-9]{0,11})/?",
        ),
    ):
        match = re.fullmatch(pattern, q.strip(), re.I)
        if match:
            return {key: match[1].upper()}
    doi = normalize_doi(q)
    return {"doi": doi} if doi and links(None, None, doi)["doi_url"] else {}


# Aliases, MeSH descriptor, title/abstract alternatives
_TERMS = [
    ("糖尿病足溃疡|糖尿病足", "Diabetic Foot", "Diabetic Foot Ulcer"),
    ("慢性创面|慢性溃疡", "Skin Ulcer", "Chronic Wound"),
    ("压疮|压力性损伤|褥疮", "Pressure Ulcer", "Pressure Injury"),
    ("术后切口感染|术后切口|手术部位感染", "Surgical Wound Infection", "Surgical Site Infection"),
    ("耐药菌", "Drug Resistance, Bacterial", "Multidrug Resistant"),
    ("MRSA", "Methicillin-Resistant Staphylococcus aureus", "MRSA"),
    ("ESBL", "", "ESBL"),
    ("生物膜", "Biofilms", "Biofilm"),
    ("纳米酶", "", "Nanozyme|Nanozymes"),
    ("金属有机框架", "Metal-Organic Frameworks", "MOF"),
    ("壳聚糖", "Chitosan", "Chitosan"),
    ("水凝胶", "Hydrogels", "Hydrogel"),
    ("抗菌促愈", "Wound Healing", "Antibacterial"),
    ("抗菌", "Anti-Bacterial Agents", "Antibacterial"),
    ("促进创面愈合|创面愈合|促愈", "Wound Healing", "Wound Repair"),
    ("活性氧|ROS", "Reactive Oxygen Species", "ROS"),
    ("氧化应激", "Oxidative Stress", "Oxidative Stress"),
    ("pH", "Hydrogen-Ion Concentration", "pH"),
    ("高血糖", "Hyperglycemia", "Hyperglycemia"),
    ("血糖", "Blood Glucose", "Blood Glucose"),
    ("渗出液", "Exudates and Transudates", "Exudate"),
    ("电导率", "", "Electrical Conductivity"),
    ("清创", "Debridement", "Debridement"),
    ("换药", "Bandages", "Dressing Change"),
    ("肉芽组织", "Granulation Tissue", "Granulation"),
    ("成纤维细胞", "Fibroblasts", "Fibroblast"),
    ("血管新生|血管生成|VEGF", "Neovascularization, Physiologic", "VEGF"),
    ("随机对照试验", "", "Randomized Controlled Trial"),
    ("系统综述", "", "Systematic Review"),
    (r"Meta\s*分析|荟萃分析", "", "Meta-Analysis"),
    ("指南", "", "Practice Guideline"),
    ("感染", "Infections", "Infection"),
    ("创面|伤口", "Wounds and Injuries", "Wound"),
]
_PATTERN = re.compile(
    "|".join(f"(?P<t{i}>{aliases})" for i, (aliases, _, _) in enumerate(_TERMS)), re.I
)
_PRIVATE = re.compile(
    r"姓名|病人|患者|住院|病历|门诊号|就诊|床号|身份证|手机|电话|地址|先生|女士|出生|岁|@|"
    r"(?:patient|wound|session|device|doctor|user)[ _-]?(?:code|id|name)|"
    r"\b(?:pt|pat|w|p|mrn|pid)[-_]?\d{3,}|\b(?:mr|mrs|ms|dr)\.\s|"
    r"\d{7,}|\b(?:patient|name|dob|mrn|phone|address|ssn|id|hospital|wound_id|patient_id|aged)\b|[0-9]{4}[-/]\d{1,2}[-/]\d",
    re.I,
)


def validate_term(q: str) -> str:
    if (
        not re.fullmatch(r"""[a-zA-Z0-9 (),.:;/'"\[\]*+_%\-]+""", q)
        or not re.search("[A-Za-z]", q)
        or _PRIVATE.search(q)
    ):
        raise ValueError("请仅输入医学检索词")
    depth = 0
    for c in q:
        depth += int(c == "(") - int(c == ")")
        if depth < 0:
            raise ValueError("括号不匹配")
    if depth or q.count('"') % 2 or q.count("[") != q.count("]"):
        raise ValueError("表达式不完整")
    return q


def _dictionary(q: str) -> tuple[list[str], str, list[str]]:
    matches = []
    clauses = []
    for match in _PATTERN.finditer(q):
        _, mesh, synonyms = _TERMS[int((match.lastgroup or "t0")[1:])]
        parts = [f'"{mesh}"[Mesh]'] if mesh else []
        parts.extend(f'"{t}"[tiab]' for t in synonyms.split("|"))
        matches.append(match[0])
        clauses.append("(" + " OR ".join(parts) + ")")
    rest = _PATTERN.sub(" ", q)
    residual = [
        x
        for x in jieba.lcut(rest)
        if re.search(r"[\u4e00-\u9fff]", x) and x not in {"的", "及", "与", "和", "研究"}
    ]
    for word in re.findall(r"[A-Za-z][A-Za-z0-9-]*", rest):
        if word.upper() not in {"AND", "OR", "NOT"}:
            clauses.append(f'"{word}"[tiab]')
    return matches, " AND ".join(dict.fromkeys(clauses)), residual


async def translate_query(
    query: str,
    settings: Settings,
    *,
    use_ai: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> PubMedTranslation:
    q = query.strip()
    ids = identifier(q)
    if ids:
        return PubMedTranslation(
            original_query=query,
            translated_query=next(iter(ids.values())),
            translation_mode="direct_identifier",
            direct_identifiers=ids,
        )
    if _PRIVATE.search(q) or not q:
        raise ValueError("请仅输入医学检索词")
    if not re.search(r"[\u4e00-\u9fff]", q):
        return PubMedTranslation(
            original_query=query,
            translated_query=validate_term(q),
            translation_mode="passthrough_english",
        )
    matches, term, unknown = await run_blocking(_dictionary, q)
    result = PubMedTranslation(
        original_query=query,
        translated_query=term,
        matched_terms=matches,
        translation_mode="dictionary_mesh",
    )
    if unknown:
        result.warnings.append("部分术语未覆盖，请核对检索式")
        if use_ai and settings.ai_llm_enabled and settings.ai_base_url:
            try:
                async with httpx.AsyncClient(
                    transport=transport, timeout=4, trust_env=False
                ) as client:
                    response = await client.post(
                        settings.ai_base_url.rstrip("/") + "/chat/completions",
                        headers={"Authorization": f"Bearer {settings.ai_api_key}"},
                        json={
                            "model": settings.ai_model,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": "English PubMed Boolean query only.",
                                },
                                {"role": "user", "content": " ".join(matches + unknown)},
                            ],
                            "max_tokens": 300,
                        },
                    )
                    response.raise_for_status()
                    output = response.json()["choices"][0]["message"]["content"].strip()
                    if len(output) > 2000 or not output.isascii():
                        raise ValueError("无效的检索式")
                    result.translated_query = validate_term(output)
                    result.translation_mode = "ai_assisted"
                    result.warnings.clear()
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError):
                pass
    return result
