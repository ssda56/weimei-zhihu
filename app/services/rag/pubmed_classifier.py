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
    ("META_ANALYSIS", "Meta 分析", r"meta[ -]?analys", "LEVEL_1A", "Meta-Analysis[pt]"),
    ("SYSTEMATIC_REVIEW", "系统综述", r"systematic review", "LEVEL_1A", "Systematic Review[pt]"),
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
        r"in[ -]vitro|cell culture",
        "PRECLINICAL",
        "In Vitro Techniques[Mesh]",
    ),
    (
        "RCT",
        "随机对照试验",
        r"randomi[sz]ed (?:controlled |clinical )?trial|\brct\b",
        "LEVEL_2",
        "Randomized Controlled Trial[pt]",
    ),
    (
        "OBSERVATIONAL_STUDY",
        "观察性研究",
        r"observational|cohort|case.control|cross.sectional|retrospective|prospective",
        "LEVEL_2",
        "Observational Study[pt]",
    ),
]
FILTERS = {rule[0]: rule[-1] for rule in RULES}
TAGS = {
    "DIABETIC_FOOT": "diabetic foot|diabetic ulcer|糖尿病足",
    "POST_OP_SSI": "surgical (site|wound)|postoperative|术后切口",
    "PRESSURE_ULCER": "pressure (ulcer|injury)|压疮",
    "DRUG_RESISTANT": "resistan|mrsa|esbl|耐药",
    "ZFMs": "zfms?|nanozyme|纳米酶",
    "LACS": "lacs|chitosan|壳聚糖",
}


def classify(article: PubMedArticle) -> PubMedSuggestion:
    types = " ".join(article.publication_types)
    topics = " ".join(article.mesh_terms)
    text = " ".join((types, topics, article.title, article.abstract))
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
            tag for tag, pattern in TAGS.items() if re.search(pattern, text, re.I)
        ],
    )
