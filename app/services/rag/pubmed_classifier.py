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


_RULE_BY_CODE = {rule[0]: rule for rule in RULES}
_HUMANS_RE = re.compile(r"\bhumans?\b", re.I)

# Phrases that make a guideline/review term the object of a study rather than its design.
# They prevent "adherence to clinical guidelines" or "evaluation of systematic reviews"
# from being promoted to LEVEL_1A evidence for the paper being classified.
_OBJECT_CONTEXT_RE = re.compile(
    r"(?:discuss(?:ion|es|ed|ing)?|evaluat(?:e|es|ed|ing|ion)|"
    r"assess(?:e|es|ed|ing|ment)|compar(?:e|es|ed|ing|ison)|"
    r"adherence\s+(?:to|with)|adheren(?:t|ce)|adhere(?:s|d|nce)?\s+to|"
    r"complian(?:ce|t)\s+with|concordan(?:ce|t)\s+with|"
    r"implement(?:ation|ed|ing|s)?|uptake\s+of|use\s+of|using|based\s+on|"
    r"according\s+to|knowledge\s+of|awareness\s+of|attitudes?\s+(?:to|toward|towards)|"
    r"perceptions?\s+of|barriers?\s+to|facilitators?\s+of|"
    r"analysis\s+of|review\s+of|overview\s+of|summary\s+of|survey\s+of|"
    r"previous|prior|earlier|existing|reported|published|"
    r"following|followed|follows)",
    re.I,
)
_OBJECT_SUFFIX_RE = re.compile(
    r"^\s*(?:[-–—]\s*)?(?:adherence|compliance|concordance|concordant|implementation|"
    r"adoption|uptake|use|utilisation|utilization|knowledge|awareness|attitudes?|"
    r"perceptions?|barriers?|facilitators?|based|recommended|recommendations?|recommend|suggested|"
    r"directed)\b",
    re.I,
)
_NEGATED_REVIEW_RE = re.compile(
    r"^\s*(?:was|were|is|are)?\s*(?:not|never)\s+(?:performed|conducted|done)|"
    r"^\s*(?:was|were)\s+not\s+(?:a|an)\s+",
    re.I,
)


def _authoritative_rule(article: PubMedArticle) -> tuple[str, str, str, str, str] | None:
    """Use bibliographic publication types and MeSH before title/abstract wording."""
    mesh = " ".join(article.mesh_terms)
    has_humans = bool(_HUMANS_RE.search(mesh))
    for source in (" ".join(article.publication_types), mesh):
        for rule in RULES:
            if rule[0] == "ANIMAL_STUDY" and has_humans:
                continue
            if re.search(rule[2], source, re.I):
                return rule
    return None


def _mentions_review_subject(text: str, pattern: str) -> bool:
    for sentence in re.split(r"[.!?。！？\n]+", text):
        for match in re.finditer(pattern, sentence, re.I):
            prefix = sentence[max(0, match.start() - 100) : match.start()]
            suffix = sentence[match.end() : match.end() + 60]
            if _OBJECT_CONTEXT_RE.search(prefix) or _OBJECT_SUFFIX_RE.search(suffix):
                continue
            if _NEGATED_REVIEW_RE.search(suffix):
                continue
            return True
    return False


def _narrative_rule(article: PubMedArticle) -> tuple[str, str, str, str, str] | None:
    """Classify only when title/abstract wording can support the study design safely.

    An explicitly described review is identified before design words in its object
    ("meta-analysis of randomized trials"). Context guards keep guideline-adherence
    and guideline-evaluation papers from being promoted to guideline evidence.
    """
    text = article.title + "\n" + article.abstract
    for code in ("META_ANALYSIS", "SYSTEMATIC_REVIEW", "CLINICAL_GUIDELINE"):
        rule = _RULE_BY_CODE[code]
        if _mentions_review_subject(text, rule[2]):
            return rule
    has_humans = bool(_HUMANS_RE.search(" ".join(article.mesh_terms)))
    for rule in RULES:
        if rule[0] in {"CLINICAL_GUIDELINE", "META_ANALYSIS", "SYSTEMATIC_REVIEW"}:
            continue
        if rule[0] == "ANIMAL_STUDY" and has_humans:
            continue
        if re.search(rule[2], text, re.I):
            return rule
    return None


def classify(article: PubMedArticle) -> PubMedSuggestion:
    code, label, level = "OTHER", "其他", "LEVEL_2"
    hit = _authoritative_rule(article) or _narrative_rule(article)
    if hit:
        code, label, _, level, _ = hit
    text = "\n".join(
        (*article.publication_types, *article.mesh_terms, article.title, article.abstract)
    )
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
