"""Conservative publication type suggestions for clinician review."""

import re

from app.services.rag.schemas import PubMedArticle, PubMedSuggestion

RULES = [
    (
        "CLINICAL_GUIDELINE",
        "临床实践指南",
        r"\bguidelines?\b",
        "LEVEL_1A",
        "Guideline[pt] OR Practice Guideline[pt]",
    ),
    (
        "META_ANALYSIS",
        "Meta 分析",
        r"\bmeta[- ]?analys(?:is|es)\b",
        "LEVEL_1A",
        "Meta-Analysis[pt]",
    ),
    (
        "SYSTEMATIC_REVIEW",
        "系统综述",
        r"\bsystematic[- ]reviews?\b",
        "LEVEL_1A",
        "Systematic Review[pt]",
    ),
    (
        "ANIMAL_STUDY",
        "动物实验",
        r"\b(animals?|mice|mouse|rats?|murine|rabbits?)\b",
        "PRECLINICAL",
        "Animals[Mesh]",
    ),
    (
        "IN_VITRO_STUDY",
        "体外实验",
        r"\b(?:in[- ]vitro|cell cultures?)\b",
        "PRECLINICAL",
        "In Vitro Techniques[Mesh]",
    ),
    (
        "RCT",
        "随机对照试验",
        r"\b(?:randomi[sz]ed (?:controlled )?(?:clinical )?trials?|rcts?)\b",
        "LEVEL_2",
        "Randomized Controlled Trial[pt]",
    ),
    (
        "OBSERVATIONAL_STUDY",
        "观察性研究",
        r"\b(?:observational|cohorts?|case[- ]control|cross[- ]sectional|"
        r"retrospective|prospective)\b",
        "LEVEL_2",
        "Observational Study[pt]",
    ),
]
FILTERS = {rule[0]: rule[-1] for rule in RULES}
TAGS = {
    "DIABETIC_FOOT": (
        r"\b(?:diabetic[- ](?:foot|feet|ulcers?)|dfus?|"
        r"foot ulcers? in (?:patients with )?diabetes)\b"
        r"|糖尿病足"
    ),
    "POST_OP_SSI": (
        r"\b(?:surgical[- ](?:site[- ]infections?|wounds?|incisions?)|incisional infections?|"
        r"post[- ]?operative[- ](?:wounds?|incisions?|infections?|dehiscence|healing))\b"
        r"|术后(?:切口|创面|伤口|感染)|手术部位感染|切口感染"
    ),
    "PRESSURE_ULCER": (
        r"\b(?:pressure[- ](?:ulcers?|injur(?:y|ies)|sores?)|decubitus ulcers?|bedsores?)\b"
        r"|压疮|褥疮|压力性损伤"
    ),
    "DRUG_RESISTANT": (
        r"\b(?:MRSA|MRSE|VRE|VRSA|ESBL|CRE|"
        r"(?:methicillin|vancomycin|carbapenem|antimicrobial|antibiotic)[- ]resistan(?:t|ce)|"
        r"(?:drug resistance,? (?:bacterial|microbial)|(?:bacterial|microbial) drug resistance)|"
        r"multi[- ]?drug[- ]resistant (?:bacteria|pathogens?|infections?|wounds?))\b"
        r"|耐药菌|细菌耐药|抗菌药物耐药|抗生素耐药|耐甲氧西林|耐碳青霉烯|耐万古霉素"
    ),
    "ZFMs": r"\b(?:zfms?|nanozymes?)\b|纳米酶",
    "LACS": r"\bchitosan\b|壳聚糖",
}
_LACS_CONTEXT = re.compile(
    r"\b(?:wounds?|hydrogels?|dressings?|graft(?:s|ing|ed)?)\b|创面|伤口|水凝胶|敷料|接枝", re.I
)


def _lacs(text: str) -> bool:
    return any(
        re.search(r"\blacs\b", part, re.I)
        and _LACS_CONTEXT.search(part)
        and not re.search(r"\b(?:lacunar|stroke|cataract)\b", part, re.I)
        for part in re.split(r"[.!?。！？;\n]", text)
    )


def classify(article: PubMedArticle) -> PubMedSuggestion:
    types = " ".join(article.publication_types)
    topics = " ".join(article.mesh_terms)
    text = "\n".join(
        (*article.publication_types, *article.mesh_terms, article.title, article.abstract)
    )
    code, label, level = "OTHER", "其他", "LEVEL_2"
    for source in (types, article.title, topics, article.abstract):
        hit = next((r for r in RULES if re.search(r[2], source, re.I)), None)
        if hit:
            code, label, _, level, _ = hit
            break
    return PubMedSuggestion(
        study_type_code=code,
        study_type_label=label,
        suggested_source_type="GUIDELINE" if code == "CLINICAL_GUIDELINE" else "SCI_PAPER",
        suggested_evidence_level=level,
        suggested_wound_tags=[
            tag
            for tag, pattern in TAGS.items()
            if re.search(pattern, text, re.I) or (tag == "LACS" and _lacs(text))
        ],
    )
