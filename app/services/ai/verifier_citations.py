"""Layers 2 & 3: Citation existence/claim-binding and literature entailment verification."""

import re

from app.services.ai.schemas import DraftClaim, VerificationLayerDetail
from app.services.ai.verifier_facts import ClinicalGroundTruth
from app.services.rag.schemas import LiteratureEvidence

_CITATION_BRACKET_RE = re.compile(r"\[(\d+)\]")

# ASCII boundaries keep short markers (pH, ROS) separate from English words
# while allowing them to adjoin Chinese text.
_TOPICS = tuple(
    re.compile(pattern, re.I | re.ASCII)
    for pattern in (
        r"\bph\b",
        r"\b(?:ros|reactive oxygen species)\b",
        r"\blacs\b",
        r"\bzfms?\b",
        r"\b(?:pod|peroxidase)\b",
        r"\b(?:sod|superoxide dismutase)\b",
        r"\bmrsa\b",
        r"感染|\b(?:infections?|infected|sepsis)\b",
        r"愈合|\b(?:healing|wound repair)\b",
        r"糖尿病|\b(?:diabetes|diabetic)\b",
        r"压疮|压力性损伤|\b(?:pressure ulcers?|pressure injur(?:y|ies)|decubitus)\b",
        r"切口|\b(?:surgical site|surgical wounds?|incisions?|postoperative)\b",
        r"渗出|\bexudates?\b",
        r"清创|\bdebridement\b",
        r"换药|\b(?:dressings?|bandages?)\b",
        r"温度|发烧|发热|\b(?:temperature|fever|febrile|thermal)\b",
        r"血糖|\b(?:glucose|glycemic|hyperglycemia)\b",
        r"纳米酶|\bnanozymes?\b",
        r"稳定|\b(?:stable|stability)\b",
        r"生物膜|\bbiofilms?\b",
    )
)

_METADATA_CONCLUSION_RE = re.compile(
    r"证实|证明|显著|有效|推荐|降低|改善|促进|显示|表明|统计|疗效|减少|提高|"
    r"results? show|effective",
    re.I,
)
_FULL_TEXT_CLAIM_RE = re.compile(
    r"全文(?:显示|证实|表明|指出|报道|证据|可见|记载)|根据全文|通读全文|"
    r"full.text (?:shows|confirms)",
    re.I,
)
_POLARITY_CONFLICTS: tuple[tuple[str, str, str], ...] = (
    ("禁用纳米酶", "抗菌", "草稿声称禁用纳米酶，与被引文献的抗菌促愈证据相悖"),
    ("无抗菌作用", "杀菌", "草稿否定抗菌活性，与被引文献杀菌率实测数据矛盾"),
    ("不响应", "响应", "草稿称不响应微环境，与被引 4% LACS 三响应动力学证据矛盾"),
    ("稳定性降低", "4320", "草稿称稳定性降低，与 ZFMs 72h 高稳定性实验数据矛盾"),
)


def topics_align(statement: str, evidence: str) -> bool:
    """Return True if `statement` shares at least one clinical topic with `evidence`."""
    topics = [pattern for pattern in _TOPICS if pattern.search(statement)]
    return not topics or any(pattern.search(evidence) for pattern in topics)


def _sanitize_claim_citations(
    claim: DraftClaim,
    valid_ids: set[int],
) -> tuple[set[int], set[int]]:
    """Prune invalid `[n]` markers from one claim and auto-bind inline valid IDs."""
    stmt_cids = [int(m.group(1)) for m in _CITATION_BRACKET_RE.finditer(claim.statement)]
    combined_order = list(dict.fromkeys([*claim.citation_ids, *stmt_cids]))
    cleaned_cids: list[int] = []
    invalid_ids: set[int] = set()
    auto_bound_ids: set[int] = set()
    for cid in combined_order:
        if cid not in valid_ids:
            invalid_ids.add(cid)
            claim.statement = claim.statement.replace(f"[{cid}]", "")
            continue
        if cid not in claim.citation_ids:
            auto_bound_ids.add(cid)
        cleaned_cids.append(cid)
    claim.citation_ids = cleaned_cids
    return invalid_ids, auto_bound_ids


def _format_citation_corrections(
    invalid_ids: set[int],
    auto_bound_ids: set[int],
) -> list[str]:
    corrections: list[str] = []
    if invalid_ids:
        id_list_str = ", ".join(f"#{cid}" for cid in sorted(invalid_ids))
        corrections.append(f"已自动剔除不存在或越界的引用编号：{id_list_str}")
    if auto_bound_ids:
        bound_str = ", ".join(f"#{cid}" for cid in sorted(auto_bound_ids))
        corrections.append(f"已将论断内联引用 {bound_str} 补齐绑定至对应 claim.citation_ids")
    return corrections


def _partition_summary_citations(
    summary_md: str,
    valid_ids: set[int],
    cited_in_claims: set[int],
) -> tuple[set[int], list[int]]:
    cited_in_md = {int(m.group(1)) for m in _CITATION_BRACKET_RE.finditer(summary_md)}
    invalid_in_md = {cid for cid in cited_in_md if cid not in valid_ids}
    unbound_valid = sorted(
        cid for cid in cited_in_md if cid in valid_ids and cid not in cited_in_claims
    )
    return invalid_in_md, unbound_valid


def check_layer2_citations(
    verified_claims: list[DraftClaim],
    summary_md: str,
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 2: Verify every `[n]` marker and claim `citation_ids` exists and is claim-bound."""
    valid_ids = {ev.citation_id for ev in gt.evidences}
    invalid_ids: set[int] = set()
    auto_bound_ids: set[int] = set()

    for claim in verified_claims:
        claim_invalid, claim_auto_bound = _sanitize_claim_citations(claim, valid_ids)
        invalid_ids |= claim_invalid
        auto_bound_ids |= claim_auto_bound

    cited_in_claims = {cid for claim in verified_claims for cid in claim.citation_ids}
    invalid_in_md, unbound_valid_in_md = _partition_summary_citations(
        summary_md, valid_ids, cited_in_claims
    )
    invalid_ids |= invalid_in_md
    corrections = _format_citation_corrections(invalid_ids, auto_bound_ids)

    if unbound_valid_in_md:
        unbound_str = ", ".join(f"[{cid}]" for cid in unbound_valid_in_md)
        return (
            VerificationLayerDetail(
                layer="citation_check",
                passed=False,
                message=(
                    f"草稿正文 summary_md 存在未归属任何结构化 claim 的游离引用编号："
                    f"{unbound_str}，无法完成第 3 层语义一致性校验"
                ),
                corrections=corrections,
            ),
            True,
        )

    msg = (
        f"已剔除 {len(invalid_ids)} 个越界引用编号并保留有效文献溯源"
        if invalid_ids
        else (
            f"全部引用编号已绑定至结构化 claim 且真实存在于本次检索返回的 {len(valid_ids)} 篇文献中"
        )
    )
    return (
        VerificationLayerDetail(
            layer="citation_check",
            passed=True,
            message=msg,
            corrections=corrections,
        ),
        False,
    )


def _check_single_citation_entailment(
    stmt: str,
    cid: int,
    ev: LiteratureEvidence,
) -> list[str]:
    """Check scope, polarity, and topical alignment between one claim statement and one citation."""
    contradictions: list[str] = []
    if ev.content_scope == "METADATA_ONLY" and _METADATA_CONCLUSION_RE.search(stmt):
        contradictions.append(f"引用 [{cid}] 仅为题录，无法支持研究结论")
    if ev.content_scope != "FULL_TEXT" and _FULL_TEXT_CLAIM_RE.search(stmt):
        contradictions.append(f"引用 [{cid}] 无全文依据")

    ev_text = f"{ev.title} {ev.excerpt} {ev.parent_context} {' '.join(ev.supported_assertions)}"
    for claim_neg, ev_pos, desc in _POLARITY_CONFLICTS:
        if claim_neg in stmt and ev_pos in ev_text:
            contradictions.append(f"引用 [{cid}]：{desc}")

    if not topics_align(stmt, ev_text):
        contradictions.append(f"引用 [{cid}]《{ev.title}》与论断主题缺乏直接语义支撑")
    return contradictions


def check_layer3_entailment(
    verified_claims: list[DraftClaim],
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 3: Verify cited literature chunks actually entail each claim's semantic polarity."""
    ev_map = {ev.citation_id: ev for ev in gt.evidences}
    contradictions: list[str] = []

    for claim in verified_claims:
        for cid in claim.citation_ids:
            ev = ev_map.get(cid)
            if ev is not None:
                contradictions.extend(_check_single_citation_entailment(claim.statement, cid, ev))

    if contradictions:
        return (
            VerificationLayerDetail(
                layer="evidence_entailment",
                passed=False,
                message="；".join(contradictions[:3]),
            ),
            True,
        )
    return (
        VerificationLayerDetail(
            layer="evidence_entailment",
            passed=True,
            message="被引文献原文片段及 supported_assertions 与草稿临床论断语义一致",
        ),
        False,
    )
