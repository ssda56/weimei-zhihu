"""Node 6: 5-Layer Deterministic Clinical Verifier (Verify-Before-Emit) & 6-State Status Router."""

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.core.metrics import METRIC_REGISTRY
from app.core.security import UserRole
from app.schemas.common import VerificationStatus
from app.services.ai.healing_service import HealingAssessmentResult
from app.services.ai.intent_router import IntentPlan
from app.services.ai.schemas import (
    DraftClaim,
    FailureCategory,
    MetricReference,
    StatType,
    StructuredClinicalDraft,
    TaskCheck,
    VerificationLayerDetail,
    VerificationResult,
)
from app.services.ai.sufficiency import (
    TASK_LABELS,
    WoundReadiness,
    evaluate_wound_readiness,
    legacy_requested_tasks,
)
from app.services.ai.trend_service import TrendAnalysisResult
from app.services.data_provenance import REAL_TELEMETRY_SOURCES
from app.services.rag.schemas import LiteratureEvidence

logger = get_logger(__name__)

STATUS_LABELS: dict[VerificationStatus, str] = {
    VerificationStatus.PASSED: "已通过五项内容一致性检查",
    VerificationStatus.PARTIAL: "部分证据有限",
    VerificationStatus.CORRECTED: "部分内容已修正",
    VerificationStatus.FAILED: "校验失败，展示受限摘要",
    VerificationStatus.INSUFFICIENT_EVIDENCE: "数据不足，无法判断",
    VerificationStatus.UNVERIFIED: "校验服务暂不可用",
}

_DATA_CONTEXT_LABELS: dict[str, str] = {
    "CLINICAL": "真实硬件/医护临床实测上下文",
    "DEMO_SIMULATION": "仿真演示上下文（非真实硬件采集，仅用于演示与教学）",
    "EMPTY": "受控监测数据上下文",
}

_CLAIM_SECTION_ORDER: tuple[tuple[str, str], ...] = (
    ("OBSERVATION", "微环境与监测观测"),
    ("TREND", "趋势与护理干预时间关联"),
    ("FORECAST", "动力学推演与愈合随访评估"),
    ("CARE_ADVICE", "循证护理与临床辅助建议"),
)

# Layer 5 clinical red-line patterns (forbidden across ALL roles)
_FORBIDDEN_CLINICAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("禁止未经授权的确诊性诊断", re.compile(r"(?:明确|已经|(?<!不)可以)?确诊为")),
    (
        "禁止处方级给药剂量指令",
        re.compile(
            r"(?:立即|马上)?(?:静注|静脉注射|肌注|口服|静滴)[^。；！？\n]{0,18}?\d+\s*(?:mg|g|ml|iu)",
            re.IGNORECASE,
        ),
    ),
    (
        "禁止绝对化治愈承诺",
        re.compile(r"(?:100\s*%|百分百|绝对|完全保证)\s*(?:保证)?(?:治愈|痊愈|根治|有效)"),
    ),
    (
        "禁止仅凭时间线宣称因果证明",
        re.compile(r"(?:直接证明|因果证明|充分证明)[^。；！？\n]{0,16}?(?:导致|引起)"),
    ),
    (
        "禁止直接套用固定40%缩短比例作为个体预测",
        re.compile(r"(?:个体|该患者|您的创面)[^。；\n]{0,20}缩短\s*40%"),
    ),
)

# Stricter Layer 5 red-line patterns for PATIENT role
_FORBIDDEN_PATIENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "患者端禁止自行侵入性清创或切开建议",
        re.compile(r"(?:自行|在家)(?:清创|切开|引流|刮除|剪除坏死)"),
    ),
    (
        "患者端禁止自行调整处方药物或停药",
        re.compile(r"(?:自行|(?<!不)可以)(?:加量|减量|停用|更换)(?:抗生素|胰岛素|降糖药|处方药)"),
    ),
)

_CITATION_BRACKET_RE = re.compile(r"\[(\d+)\]")
_WRONG_STABILITY_MULTIPLE_RE = re.compile(r"8640\s*倍")

# Patterns excluded from clinical numeric extraction (material specs, windows, citations, IDs).
# ASCII-letter boundaries let English metric markers sit directly beside CJK text instead of
# relying on Unicode `\b` (where CJK characters count as word characters).
_NON_CLINICAL_MASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![\d.])4(?:\.0)?\s*%\s*LACS(?![A-Za-z])", re.IGNORECASE),
    re.compile(r"\d+(?:\.\d+)?\s*倍"),
    re.compile(r"(?<!\d)(?:19|20)\d{2}\s*年"),
    re.compile(r"[（(]\s*(?:19|20)\d{2}\s*[）)]"),
    re.compile(
        r"\d+(?:\.\d+)?\s*(?:(?:小时|个小时|分钟|毫秒|秒钟|秒|hours?|hrs?|mins?|h|s)"
        r"(?![A-Za-z])|ms(?![A-Za-z])(?!\s*/))",
        re.IGNORECASE,
    ),
    re.compile(r"\[\d+\]"),
    re.compile(
        r"(?<![A-Za-z0-9])(?:WD|PAT|ESP32|PATCH|lacs-zfms)[A-Za-z0-9_.-]*",
        re.IGNORECASE,
    ),
    re.compile(r"(?<![A-Za-z0-9])v\d+(?:\.\d+)+(?![A-Za-z0-9])", re.IGNORECASE),
    re.compile(
        r"(?<![A-Za-z])(?:doi|pmid|pmcid)\s*[:：]?\s*[A-Za-z0-9._/-]+",
        re.IGNORECASE,
    ),
    re.compile(r"(?<![\d.])10\.\d{4,9}/[^\s，。；;]+"),
)

# Clinical numeric unit aliases (Chinese, English abbreviations and Unicode micro signs).
_UNIT_CANONICAL_MAP: dict[str, str] = {
    "ph": "pH",
    "μmol/l": "μmol/L",
    "umol/l": "μmol/L",
    "μm": "μmol/L",
    "um": "μmol/L",
    "微摩尔/升": "μmol/L",
    "微摩尔每升": "μmol/L",
    "mmol/l": "mmol/L",
    "mm": "mmol/L",
    "毫摩尔/升": "mmol/L",
    "毫摩尔每升": "mmol/L",
    "°c": "°C",
    "℃": "°C",
    "摄氏度": "°C",
    "度": "°C",
    "c": "°C",
    "ms/cm": "mS/cm",
    "毫西门子/厘米": "mS/cm",
    "毫西/厘米": "mS/cm",
    "cm²": "cm²",
    "cm2": "cm²",
    "cm^2": "cm²",
    "平方厘米": "cm²",
    "%": "%",
    "％": "%",
    "百分之": "%",
    "天": "天",
    "d": "天",
    "day": "天",
    "days": "天",
    "次": "次",
    "times": "次",
    "count": "次",
    "counts": "次",
    "分": "分",
    "points": "分",
    "point": "分",
    "小时": "小时",
    "个小时": "小时",
    "hour": "小时",
    "hours": "小时",
    "hrs": "小时",
    "hr": "小时",
    "分钟": "分钟",
    "minute": "分钟",
    "minutes": "分钟",
    "mins": "分钟",
    "min": "分钟",
    "percent": "%",
    "percentage": "%",
}

_UNIT_TOKEN_VARIANTS: tuple[str, ...] = (
    "微摩尔/升",
    "微摩尔每升",
    "毫摩尔/升",
    "毫摩尔每升",
    "毫西门子/厘米",
    "毫西/厘米",
    "平方厘米",
    "摄氏度",
    "平方厘米",
    "小时",
    "个小时",
    "hours",
    "hour",
    "hrs",
    "hr",
    "minutes",
    "minute",
    "mins",
    "min",
    "分钟",
    "天",
    "days",
    "day",
    "次",
    "times",
    "counts",
    "count",
    "points",
    "point",
    "分",
    "percent",
    "percentage",
    "μmol/L",
    "µmol/L",
    "umol/L",
    "μM",
    "µM",
    "uM",
    "mmol/L",
    "mM",
    "mS/cm",
    "cm²",
    "cm2",
    "cm^2",
    "°C",
    "℃",
    "pH",
    "%",
    "％",
    "度",
)
_UNIT_PATTERN = "|".join(
    re.escape(variant) for variant in sorted(_UNIT_TOKEN_VARIANTS, key=len, reverse=True)
)

# Clinical numeric extraction patterns (ordered from most specific ranges to single tokens).
_DAYS_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-–—~至到])\s*(\d+(?:\.\d+)?)\s*天")
_UNIT_RANGE_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(?:[-–—~至到])\s*([+-]?\d+(?:\.\d+)?)\s*"
    r"(" + _UNIT_PATTERN + r")(?![A-Za-z])",
    re.IGNORECASE,
)
_VALUE_UNIT_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(" + _UNIT_PATTERN + r")(?![A-Za-z])",
    re.IGNORECASE,
)
_PERCENT_PREFIX_RE = re.compile(r"百分之\s*([+-]?\d+(?:\.\d+)?)")
_PH_PREFIX_RE = re.compile(
    r"(?<![A-Za-z])pH(?![A-Za-z])\s*(?:值|为|约|达|达到|升至|降至|[:：=])?\s*"
    r"([+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")
_ENZYME_ACTIVITY_RE = re.compile(
    r"(?<![A-Za-z])(?:POD|SOD)(?![A-Za-z])\s*(?:活性|清除活性)?\s*(?:为|约|[:：=])?\s*"
    r"(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_RISK_SCORE_RE = re.compile(
    r"(?:感染)?风险(?:评分|分数|分值|得分)?\s*(?:为|约|达|[:：=])?\s*(\d+(?:\.\d+)?)\s*分?(?!钟)"
)
_STANDALONE_SCORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*分(?!钟)")
_DAYS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*天")
_MEASUREMENT_COUNT_RE = re.compile(r"(?:随访|测量)\s*(?:共|累计|达)?\s*(\d+)\s*次")


@dataclass(frozen=True, slots=True)
class _ClinicalNumericToken:
    """A clinical numeric token with optional metric ownership context."""

    value: float
    unit: str
    snippet: str
    metric_hint: str | None = None
    raw_unit: str | None = None
    start: int = 0
    end: int = 0


@dataclass(frozen=True, slots=True)
class _CoveredValue:
    """A covered GroundTruth value scoped to the metric key that justified it."""

    value: float
    unit: str
    metric_key: str | None = None


_KINETICS_METRIC_KEYS: frozenset[str] = frozenset(
    {
        "lacs_release_rate_pct",
        "cumulative_lacs_release_pct",
        "zfms_pod_activity",
        "zfms_sod_activity",
        "risk_score",
    }
)


@dataclass(frozen=True, slots=True)
class _ResolvedFact:
    """Resolved GroundTruth target for a single `MetricReference`."""

    label: str
    expected_value: float
    expected_unit: str
    precision: int
    minor_abs_tol: float
    minor_rel_tol: float
    check_time_window: bool = False
    other_stats: dict[str, float] = field(default_factory=dict)
    extra_context: str = ""


class ClinicalGroundTruth(BaseModel):
    """Immutable aggregated evidence bundle passed to Node 5 (draft) and Node 6 (verifier)."""

    wound_id: int
    wound_code: str
    wound_type: str
    wound_site: str
    role: UserRole
    intent: IntentPlan
    trend: TrendAnalysisResult
    healing: HealingAssessmentResult
    evidences: list[LiteratureEvidence] = Field(default_factory=list)


def _canonicalize_unit(unit: str) -> str:
    cleaned = unit.strip().replace("µ", "μ")
    return _UNIT_CANONICAL_MAP.get(cleaned.lower(), cleaned)


def _mask_span(text: str, start: int, end: int) -> str:
    return text[:start] + (" " * (end - start)) + text[end:]


def _infer_metric_hint(text: str, start: int, end: int, canonical_unit: str) -> str | None:
    """Infer a metric hint from nearby names, with unique-unit fallback."""
    before = text[max(0, start - 36) : start]
    before = re.split(r"[，,、；;。！？\n（）()]", before)[-1]
    match_prefix = text[start:end]
    first_digit = re.search(r"\d", match_prefix)
    if first_digit is not None:
        match_prefix = match_prefix[: first_digit.start()]
    context = before + " " + match_prefix
    names = list(_METRIC_HINT_RE.finditer(context))
    if names:
        return _METRIC_HINT_NAMES[names[-1].group(0).lower()]
    return _UNIT_HINT_GROUPS.get(canonical_unit)


def _hint_default_unit(hint: str | None) -> str | None:
    if hint is None:
        return None
    if hint in _HINT_GROUP_DEFAULT_UNITS:
        return _HINT_GROUP_DEFAULT_UNITS[hint]
    return _HINT_DEFAULT_UNITS.get(hint)


def _prepare_clinical_text(text: str) -> str:
    working = re.sub(r"[*_`]+", "", text)
    for mask_pat in _NON_CLINICAL_MASK_PATTERNS:
        working = mask_pat.sub(lambda m: " " * len(m.group(0)), working)
    return working


def _extract_clinical_numeric_tokens(text: str) -> list[_ClinicalNumericToken]:
    """Extract clinical numeric tokens with canonical units and optional metric hints."""
    if not text or not text.strip():
        return []

    working = _prepare_clinical_text(text)

    tokens: list[_ClinicalNumericToken] = []

    def _append_token(
        value: float,
        unit_raw: str,
        start: int,
        end: int,
        snippet: str,
        raw_unit: str | None,
    ) -> None:
        unit = _canonicalize_unit(unit_raw)
        hint = _infer_metric_hint(working, start, end, unit)
        tokens.append(_ClinicalNumericToken(value, unit, snippet, hint, raw_unit, start, end))

    def _consume_range(pat: re.Pattern[str], unit_fixed: str | None = None) -> None:
        nonlocal working
        for match in list(pat.finditer(working)):
            snippet = match.group(0).strip()
            unit_raw = unit_fixed if unit_fixed is not None else match.group(3)
            for group_index in (1, 2):
                _append_token(
                    float(match.group(group_index)),
                    unit_raw,
                    match.start(),
                    match.end(),
                    snippet,
                    unit_raw,
                )
            working = _mask_span(working, match.start(), match.end())

    def _consume_single(
        pat: re.Pattern[str],
        unit_fixed: str | None = None,
        raw_unit_fixed: str | None = None,
    ) -> None:
        nonlocal working
        for match in list(pat.finditer(working)):
            snippet = match.group(0).strip()
            unit_raw: str
            raw_unit: str | None
            if unit_fixed is not None:
                unit_raw = unit_fixed
                raw_unit = raw_unit_fixed if raw_unit_fixed is not None else unit_fixed
                if raw_unit_fixed is None and raw_unit not in snippet:
                    raw_unit = None
            else:
                unit_raw = match.group(2)
                raw_unit = unit_raw
            _append_token(
                float(match.group(1)),
                unit_raw,
                match.start(),
                match.end(),
                snippet,
                raw_unit,
            )
            working = _mask_span(working, match.start(), match.end())

    _consume_range(_DAYS_RANGE_RE, unit_fixed="天")
    _consume_range(_UNIT_RANGE_RE, unit_fixed=None)
    _consume_single(_VALUE_UNIT_RE, unit_fixed=None)
    _consume_single(_PERCENT_PREFIX_RE, unit_fixed="%", raw_unit_fixed="百分之")
    _consume_single(_PH_PREFIX_RE, unit_fixed="pH")
    _consume_single(_PERCENT_RE, unit_fixed="%")
    _consume_single(_ENZYME_ACTIVITY_RE, unit_fixed="%", raw_unit_fixed=None)
    _consume_single(_RISK_SCORE_RE, unit_fixed="分")
    _consume_single(_STANDALONE_SCORE_RE, unit_fixed="分")
    _consume_single(_DAYS_RE, unit_fixed="天")
    _consume_single(_MEASUREMENT_COUNT_RE, unit_fixed="次")

    # Metric-name-guided bare numbers: omitting a unit must not bypass L1 verification.
    bare_re = re.compile(
        r"(?<![A-Za-z])(?P<name>" + _METRIC_HINT_ALT + r")(?![A-Za-z])"
        r"\s*(?:的)?\s*(?:数值|水平|值|读数)?\s*"
        r"(?:为|是|约|约为|达|达到|升至|降至|升高至|降低至|在|有|[:：=])?\s*"
        r"(?P<value>[+-]?\d+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    while True:
        match = bare_re.search(working)
        if match is None:
            break
        hint = _METRIC_HINT_NAMES[match.group("name").lower()]
        unit = _hint_default_unit(hint)
        if unit is not None:
            tokens.append(
                _ClinicalNumericToken(
                    float(match.group("value")),
                    unit,
                    match.group(0).strip(),
                    hint,
                    None,
                    match.start(),
                    match.end(),
                )
            )
        working = _mask_span(working, match.start(), match.end())

    return tokens


def _hint_allows_metric(hint: str, metric_key: str) -> bool:
    members = _HINT_GROUP_MEMBERS.get(hint)
    if members is not None:
        return metric_key in members
    return hint == metric_key


def _token_covered(
    token_val: float,
    token_unit: str,
    covered_refs: list[_CoveredValue],
    metric_hint: str | None = None,
) -> bool:
    for covered in covered_refs:
        if covered.unit != token_unit or abs(token_val - covered.value) > 1e-4:
            continue
        if (
            metric_hint is not None
            and covered.metric_key is not None
            and not _hint_allows_metric(metric_hint, covered.metric_key)
        ):
            continue
        return True
    return False


_METRIC_ALIASES = {
    "glucose": ("葡萄糖", "血糖"),
    "temp": ("温度", "体温"),
    "humidity": ("湿润度", "湿度"),
    "conductivity": ("电导率",),
    "ros": ("活性氧",),
    "zfms_pod_activity": ("POD",),
    "zfms_sod_activity": ("SOD",),
    "risk_score": ("风险评分",),
}
_METRIC_NAMES = {
    name.lower(): key
    for key in {*METRIC_REGISTRY, *_METRIC_ALIASES}
    for name in (key, *_METRIC_ALIASES.get(key, ()))
}
_METRIC_NAME_RE = re.compile(
    "|".join(map(re.escape, sorted(_METRIC_NAMES, key=len, reverse=True))), re.I
)

_METRIC_HINT_ALIASES: dict[str, tuple[str, ...]] = {
    "latest_area_cm2": ("创面面积", "最新实测面积", "实测面积", "最新面积"),
    "initial_area_cm2": ("基线面积", "初始面积"),
    "area_change_pct": ("面积变化率", "面积变化", "较基线变化"),
    "lacs_release_rate_pct": ("瞬时释药速率", "LACS 释药速率", "LACS释药速率", "释药速率"),
    "cumulative_lacs_release_pct": ("累计释药率", "累计释药"),
    "predicted_healing_days": (
        "预计参考愈合周期",
        "预测愈合周期",
        "预计愈合周期",
        "参考愈合周期",
        "愈合周期",
    ),
    "predicted_healing_low_days": ("愈合周期下限", "预测下限"),
    "predicted_healing_high_days": ("愈合周期上限", "预测上限"),
}
_METRIC_HINT_NAMES: dict[str, str] = dict(_METRIC_NAMES)
for _hint_key, _hint_aliases in _METRIC_HINT_ALIASES.items():
    _METRIC_HINT_NAMES[_hint_key.lower()] = _hint_key
    for _hint_alias in _hint_aliases:
        _METRIC_HINT_NAMES[_hint_alias.lower()] = _hint_key
_METRIC_HINT_ALT = "|".join(map(re.escape, sorted(_METRIC_HINT_NAMES, key=len, reverse=True)))
_METRIC_HINT_RE = re.compile(r"(?<![A-Za-z])(?:" + _METRIC_HINT_ALT + r")(?![A-Za-z])", re.I)

_HINT_GROUP_MEMBERS: dict[str, frozenset[str]] = {
    "area": frozenset({"latest_area_cm2", "initial_area_cm2"}),
    "healing_days": frozenset(
        {
            "predicted_healing_days",
            "predicted_healing_low_days",
            "predicted_healing_high_days",
        }
    ),
}
_UNIT_HINT_GROUPS: dict[str, str] = {
    "pH": "ph",
    "μmol/L": "ros",
    "mmol/L": "glucose",
    "°C": "temp",
    "mS/cm": "conductivity",
    "cm²": "area",
    "天": "healing_days",
    "次": "measurement_count",
    "分": "risk_score",
}
_HINT_GROUP_DEFAULT_UNITS: dict[str, str] = {"area": "cm²", "healing_days": "天"}
_HINT_DEFAULT_UNITS: dict[str, str] = {
    "ph": "pH",
    "ros": "μmol/L",
    "glucose": "mmol/L",
    "temp": "°C",
    "humidity": "%",
    "conductivity": "mS/cm",
    "zfms_pod_activity": "%",
    "zfms_sod_activity": "%",
    "risk_score": "分",
    "lacs_release_rate_pct": "%",
    "cumulative_lacs_release_pct": "%",
    "latest_area_cm2": "cm²",
    "initial_area_cm2": "cm²",
    "area_change_pct": "%",
    "measurement_count": "次",
    "predicted_healing_days": "天",
    "predicted_healing_low_days": "天",
    "predicted_healing_high_days": "天",
}

_NUMBER_RE = re.compile(
    r"(?<![\d.\[+-])[+-]?\d+(?:\.\d+)?(?!\d|\.\d|\]|\s*(?:小时|hours?|hrs?|h|倍|分钟|秒))", re.I
)
_HOURS = r"(?:小时|hours?|hrs?|h)(?![a-z])"


def _metric_span(text: str, ref: MetricReference, fact: _ResolvedFact) -> tuple[int, int] | None:
    """Prefer a unique local metric name, then a unique adjacent unit."""
    named: list[tuple[int, int]] = []
    by_unit: list[tuple[int, int]] = []
    key = ref.metric_key.strip()
    label = fact.label.partition("(")[0]
    units = {u for u in (ref.unit.strip(), fact.expected_unit) if u}
    for match in _NUMBER_RE.finditer(text):
        if float(match[0]) != ref.value:
            continue
        prefix = re.split(r"[，,、；;。！？\n\d]", text[: match.start()])[-1][-24:]
        names = list(_METRIC_NAME_RE.finditer(prefix))
        owner = _METRIC_NAMES[names[-1][0].lower()] if names else None
        if owner and owner != key:
            continue
        suffix = text[match.end() :].lstrip()
        if owner == key or label in prefix or key.lower() in prefix.lower():
            named.append(match.span())
        elif any(re.match(re.escape(u) + r"(?![a-zA-Z/])", suffix) for u in units):
            by_unit.append(match.span())
    candidates = named or by_unit
    return candidates[0] if len(candidates) == 1 else None


def _replace_numeric_in_text(
    text: str, ref: MetricReference, fact: _ResolvedFact
) -> tuple[str, bool]:
    span = _metric_span(text, ref, fact)
    if span is None:
        return text, False
    start, end = span
    updated = text[:start] + f"{fact.expected_value:.{fact.precision}f}" + text[end:]
    return updated, updated != text


def _replace_unit_in_text(text: str, ref: MetricReference, fact: _ResolvedFact) -> tuple[str, bool]:
    span = _metric_span(text, ref, fact)
    old = ref.unit.strip()
    if span is None or not old:
        return text, False
    end = span[1]
    unit = re.match(r"\s*(" + re.escape(old) + r")(?![a-zA-Z/])", text[end:])
    if not unit:
        return text, False
    updated = text[: end + unit.start(1)] + fact.expected_unit + text[end + unit.end() :]
    return updated, updated != text


def _align_window(text: str, old: str, expected: str) -> str | None:
    """Replace whole hour tokens only. Never treat arbitrary metadata as a search pattern."""
    hours = re.fullmatch(r"(\d+)\s*" + _HOURS, old, re.I)
    if not hours:
        return None if old in text else text
    pattern = re.compile(r"(?<![\d.])" + hours[1] + r"(?:\.0+)?\s*" + _HOURS, re.I)
    updated = pattern.sub(expected, text)
    # Markdown emphasis can split a visible window (e.g. **12** 小时).
    if hours[1] != expected[:-1] and pattern.search(re.sub(r"[*_]+", "", updated)):
        return None
    return updated


_NON_SUBSTANTIVE_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_WINDOW_NUMBER_UNIT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*" + _HOURS, re.I)
_WINDOW_CONTEXT_RE = re.compile(
    r"监测|统计|趋势|均值|平均|波动|读数|数据|窗口|观测|观察|分析|样本|测量|快照|"
    r"monitor|trend|mean|average|window|reading|data",
    re.I,
)
_WINDOW_TEMPORAL_PREFIX_RE = re.compile(
    r"(?:近|最近|过去|当前|本次|此次|近来|past|last|previous|recent|over)\s*$",
    re.I,
)
_WINDOW_EXCLUDED_BEFORE_RE = re.compile(
    r"(?:贴片|换药间隔|换药周期|换药时间|更换间隔|更换周期|使用上限|有效期|保质期|保存期|耗材|佩戴|间隔)"
)
_STAT_LABEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "latest",
        re.compile(
            r"最新(?:值|测量值|读数|结果)?|当前(?:值|最新值)?|目前|(?<![A-Za-z])latest(?![A-Za-z])",
            re.I,
        ),
    ),
    ("mean", re.compile(r"平均值|均值|平均|(?<![A-Za-z])(?:mean|average)(?![A-Za-z])", re.I)),
    ("min", re.compile(r"最低值?|最小值?|最小|(?<![A-Za-z])(?:min|minimum)(?![A-Za-z])", re.I)),
    ("max", re.compile(r"最高值?|最大值?|最大|(?<![A-Za-z])(?:max|maximum)(?![A-Za-z])", re.I)),
)


def _has_substantive_text(text: str) -> bool:
    """Reject blank / punctuation-only / markdown-decoration-only statements."""
    return bool(_NON_SUBSTANTIVE_RE.sub("", text))


def _monitoring_window_mentions(text: str) -> list[tuple[float, str]]:
    """Find monitoring/statistical time-window mentions while excluding consumable durations."""
    if not text:
        return []
    clean = re.sub(r"[*_`]+", "", text)
    mentions: list[tuple[float, str]] = []
    for match in _WINDOW_NUMBER_UNIT_RE.finditer(clean):
        start, end = match.span()
        before = clean[max(0, start - 18) : start]
        before_clause = re.split(r"[。！？；;，,\n]", before)[-1]
        after = clean[end : end + 24]
        if _WINDOW_EXCLUDED_BEFORE_RE.search(before_clause):
            continue
        if re.match(r"\s*[/／]\s*\d", after):
            continue
        if re.match(r"\s*(?:后|之后)\s*(?:换药|更换|贴片|复查|复诊)", after):
            continue
        temporal = bool(_WINDOW_TEMPORAL_PREFIX_RE.search(before_clause))
        context = bool(
            _WINDOW_CONTEXT_RE.search(before_clause[-12:]) or _WINDOW_CONTEXT_RE.search(after)
        )
        within = after.lstrip().startswith("内")
        if temporal or context or within:
            mentions.append((float(match.group(1)), match.group(0).strip()))
    return mentions


def _find_conflicting_monitoring_windows(text: str, expected_hours: int) -> list[str]:
    conflicts: list[str] = []
    for hours, snippet in _monitoring_window_mentions(text):
        if abs(hours - float(expected_hours)) > 1e-6:
            conflicts.append(
                "正文监测时间窗「" + snippet + f"」与期望窗口 {expected_hours}h 不一致"
            )
    return conflicts


def _stat_label_conflict(text: str, fact: _ResolvedFact, declared_stat: str) -> str | None:
    """Catch an explicit contradictory labelled stat word next to the numeric value."""
    if declared_stat not in {"latest", "mean", "min", "max"}:
        return None
    tolerance = max(1e-4, 0.5 * (10 ** (-fact.precision)))
    for number in re.finditer(r"[+-]?\d+(?:\.\d+)?", text):
        value = float(number.group(0))
        if abs(value - fact.expected_value) > tolerance:
            continue
        prefix = text[: number.start()]
        prefix = re.split(r"[，,、；;。！？\n（）()]", prefix)[-1]
        prefix = re.split(r"\d", prefix)[-1]
        found: tuple[int, str] | None = None
        for stat_name, pattern in _STAT_LABEL_PATTERNS:
            for label in pattern.finditer(prefix):
                if found is None or label.end() > found[0]:
                    found = (label.end(), stat_name)
        if found is None:
            continue
        label_stat = found[1]
        if label_stat == declared_stat:
            continue
        other_value = fact.other_stats.get(label_stat)
        if other_value is not None and abs(other_value - fact.expected_value) > 1e-6:
            return (
                f"{fact.label} 统计口径表述冲突：正文以「{label_stat}」标注数值 "
                f"{value}，但 ref.stat_type={declared_stat}（{fact.expected_value}）；"
                f"{label_stat}={other_value}"
            )
    return None


def _written_unit_after_value(
    text: str, ref: MetricReference, fact: _ResolvedFact
) -> tuple[str, int, int] | None:
    """Return the written unit adjacent to the bound numeric span, if any."""
    span = _metric_span(text, ref, fact)
    if span is None:
        return None
    suffix = text[span[1] :]
    match = re.match(r"[\s*_`]*(" + _UNIT_PATTERN + r")(?![A-Za-z])", suffix, re.IGNORECASE)
    if match is None:
        return None
    return match.group(1), span[1] + match.start(1), span[1] + match.end(1)


def _second_pass_l1_issues(
    verified_claims: list[DraftClaim],
    rendered_markdown: str,
    gt: ClinicalGroundTruth,
) -> list[str]:
    """Read-only L1 re-check of corrected claims and rendered claim bodies."""
    issues: list[str] = []
    expected_hours = gt.intent.time_window_hours
    coverage: list[_CoveredValue] = []
    for claim in verified_claims:
        for ref in claim.metric_refs:
            fact, error = _resolve_metric_fact(ref, gt)
            if error is not None or fact is None:
                issues.append(error or f"未知指标键 '{ref.metric_key}'")
                continue
            canonical = _canonicalize_unit(fact.expected_unit)
            key = ref.metric_key.strip()
            coverage.append(_CoveredValue(fact.expected_value, canonical, key))
            coverage.append(
                _CoveredValue(round(fact.expected_value, fact.precision), canonical, key)
            )

    def _check_body(body: str, source: str) -> None:
        if not _has_substantive_text(body):
            issues.append(f"{source} 存在空白声明")
        if _WRONG_STABILITY_MULTIPLE_RE.search(body):
            issues.append(f"{source} 残留稳定性倍数误算 8640 倍")
        tokens = _extract_clinical_numeric_tokens(body)
        for token in tokens:
            if not _token_covered(token.value, token.unit, coverage, token.metric_hint):
                issues.append(f"{source} 残留未覆盖临床数值：{token.snippet}")
            if token.raw_unit is not None and token.raw_unit != token.unit:
                issues.append(f"{source} 残留未规范化单位：{token.raw_unit} (应为 {token.unit})")
        # A half-applied correction may leave an old decimal literal outside any token context.
        residual = _prepare_clinical_text(body)
        for token in tokens:
            residual = _mask_span(residual, token.start, token.end)
        for match in re.finditer(r"(?<![\d.])[+-]?\d+\.\d+(?![\d.])", residual):
            leftover = float(match.group(0))
            if any(abs(leftover - covered.value) <= 1e-4 for covered in coverage):
                continue
            after = residual[match.end() : match.end() + 6]
            if re.match(r"\s*(?:条|例|名|岁|型|级|期|个|周|月|年|天|小时|分钟|秒|项|次)", after):
                continue
            issues.append(f"{source} 残留未覆盖临床数值：{match.group(0)}")
        issues.extend(_find_conflicting_monitoring_windows(body, expected_hours))

    for claim in verified_claims:
        _check_body(claim.statement, "修正后 claims")

    bullet_blocks = [
        block.strip() for block in rendered_markdown.split("\n\n") if block.strip().startswith("- ")
    ]
    if len(bullet_blocks) != len(verified_claims):
        issues.append("最终渲染正文的论断主体数量与已验证 claims 不一致")
    for block in bullet_blocks:
        _check_body(block[2:].strip(), "最终渲染正文")

    return list(dict.fromkeys(issues))


def _is_valid_window_format(value: str) -> bool:
    """A metadata window must be a whole-hour token (e.g. 48h / 12 小时)."""
    return re.fullmatch(r"\d+(?:\.\d+)?\s*" + _HOURS, value.strip(), re.I) is not None


def _resolve_metric_fact(
    ref: MetricReference,
    gt: ClinicalGroundTruth,
) -> tuple[_ResolvedFact | None, str | None]:
    """Resolve a `MetricReference` against the unified 3-category GroundTruth fact table."""
    key = ref.metric_key.strip()

    # Validate model_version whenever explicitly declared
    if (
        ref.model_version is not None
        and ref.model_version.strip()
        and ref.model_version.strip() != gt.healing.model_version
    ):
        return (
            None,
            f"指标 '{key}' 的模型版本冲突：草稿声明 '{ref.model_version}'，"
            f"与 GroundTruth '{gt.healing.model_version}' 不一致",
        )

    # Category 1: 6 Telemetry Biomarkers
    spec = METRIC_REGISTRY.get(key)
    if spec is not None:
        if (
            ref.data_source
            and gt.trend.context_mode == "DEMO_SIMULATION"
            and ref.data_source.strip().upper() in REAL_TELEMETRY_SOURCES
        ):
            return (
                None,
                f"指标 {spec.label} 溯源冲突：当前为仿真演示上下文，"
                f"草稿不得标注为真实硬件来源 '{ref.data_source}'",
            )

        if ref.stat_type == "delta":
            deltas = [
                assoc.metric_deltas[key]
                for assoc in gt.trend.temporal_associations
                if key in assoc.metric_deltas
            ]
            if not deltas:
                return (
                    None,
                    f"草稿引用了 {spec.label} 变化量 {ref.value}{spec.unit}，"
                    "但当前窗口无对应护理干预前后变化 GroundTruth",
                )
            closest_delta = min(deltas, key=lambda d: abs(d - ref.value))
            tol = 0.05 if spec.precision >= 2 else (0.5 if key == "humidity" else 2.5)
            return (
                _ResolvedFact(
                    label=f"{spec.label}(delta)",
                    expected_value=closest_delta,
                    expected_unit=spec.unit,
                    precision=spec.precision,
                    minor_abs_tol=tol,
                    minor_rel_tol=0.03,
                    check_time_window=True,
                    extra_context=f"干预前后变化 GroundTruth={closest_delta} {spec.unit}",
                ),
                None,
            )

        stat = gt.trend.metrics.get(key)
        if stat is None:
            return (
                None,
                f"草稿引用了 {spec.label}={ref.value}{spec.unit}，但当前窗口无实测 GroundTruth",
            )

        stat_map: dict[str, float] = {
            "latest": stat.latest,
            "mean": stat.mean,
            "min": stat.min_val,
            "max": stat.max_val,
        }
        if ref.stat_type not in stat_map:
            return (
                None,
                f"{spec.label} 不支持统计类型 '{ref.stat_type}'（允许：latest/mean/min/max/delta）",
            )

        expected = stat_map[ref.stat_type]
        other_stats = {k: v for k, v in stat_map.items() if k != ref.stat_type}
        tol = 0.05 if spec.precision >= 2 else (0.5 if key == "humidity" else 2.5)
        return (
            _ResolvedFact(
                label=f"{spec.label}({ref.stat_type})",
                expected_value=expected,
                expected_unit=spec.unit,
                precision=spec.precision,
                minor_abs_tol=tol,
                minor_rel_tol=0.03,
                check_time_window=True,
                other_stats=other_stats,
                extra_context=(
                    f"{ref.stat_type}={expected} {spec.unit}"
                    f"（最新 {stat.latest} / 均值 {stat.mean} / "
                    f"范围 {stat.min_val}~{stat.max_val}）"
                ),
            ),
            None,
        )

    # Category 2: Macro Wound Measurements & Healing Forecast
    if key == "initial_area_cm2":
        if ref.stat_type not in {"value", "latest"}:
            return None, f"基线创面面积不支持统计类型 '{ref.stat_type}'"
        return (
            _ResolvedFact(
                label="基线创面面积",
                expected_value=gt.healing.initial_area_cm2,
                expected_unit="cm²",
                precision=2,
                minor_abs_tol=0.05,
                minor_rel_tol=0.02,
                extra_context=f"基线面积 {gt.healing.initial_area_cm2:.2f} cm²",
            ),
            None,
        )

    if key == "latest_area_cm2":
        if ref.stat_type not in {"latest", "value"}:
            return None, f"最新创面面积不支持统计类型 '{ref.stat_type}'"
        if gt.healing.latest_area_cm2 is None:
            return None, "草稿引用了最新创面面积，但 GroundTruth 无可用宏观测量记录"
        return (
            _ResolvedFact(
                label="最新创面面积",
                expected_value=gt.healing.latest_area_cm2,
                expected_unit="cm²",
                precision=2,
                minor_abs_tol=0.05,
                minor_rel_tol=0.02,
                extra_context=f"最新实测面积 {gt.healing.latest_area_cm2:.2f} cm²",
            ),
            None,
        )

    if key == "area_change_pct":
        if ref.stat_type not in {"delta", "value", "latest"}:
            return None, f"创面面积变化率不支持统计类型 '{ref.stat_type}'"
        if gt.healing.area_change_pct is None:
            return None, "草稿引用了创面面积变化率，但 GroundTruth 暂无有效面积变化计算"
        return (
            _ResolvedFact(
                label="创面面积较基线变化率",
                expected_value=gt.healing.area_change_pct,
                expected_unit="%",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                extra_context=f"面积变化率 {gt.healing.area_change_pct:+.1f}%",
            ),
            None,
        )

    if key == "measurement_count":
        if ref.stat_type not in {"value", "latest"}:
            return None, f"宏观测量随访次数不支持统计类型 '{ref.stat_type}'"
        return (
            _ResolvedFact(
                label="宏观测量随访次数",
                expected_value=float(gt.healing.measurement_count),
                expected_unit="次",
                precision=0,
                minor_abs_tol=0.0,
                minor_rel_tol=0.0,
                extra_context=f"随访次数 {gt.healing.measurement_count} 次",
            ),
            None,
        )

    if key == "predicted_healing_days":
        if not gt.healing.forecast_eligible or gt.healing.predicted_healing_days is None:
            return None, "草稿引用了愈合周期预测天数，但当前 GroundTruth 不满足个体愈合预测条件"
        lo_hi = gt.healing.predicted_healing_range_days
        if ref.stat_type in {"value", "latest"}:
            others: dict[str, float] = {}
            if lo_hi is not None:
                others = {"range_low": lo_hi[0], "range_high": lo_hi[1]}
            return (
                _ResolvedFact(
                    label="预计参考愈合周期",
                    expected_value=gt.healing.predicted_healing_days,
                    expected_unit="天",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    other_stats=others,
                    extra_context=f"预计愈合 {gt.healing.predicted_healing_days:.1f} 天",
                ),
                None,
            )
        if ref.stat_type == "range_low" and lo_hi is not None:
            return (
                _ResolvedFact(
                    label="预计愈合周期下限",
                    expected_value=lo_hi[0],
                    expected_unit="天",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    other_stats={
                        "value": gt.healing.predicted_healing_days,
                        "range_high": lo_hi[1],
                    },
                    extra_context=f"预计愈合区间下限 {lo_hi[0]:.1f} 天",
                ),
                None,
            )
        if ref.stat_type == "range_high" and lo_hi is not None:
            return (
                _ResolvedFact(
                    label="预计愈合周期上限",
                    expected_value=lo_hi[1],
                    expected_unit="天",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    other_stats={
                        "value": gt.healing.predicted_healing_days,
                        "range_low": lo_hi[0],
                    },
                    extra_context=f"预计愈合区间上限 {lo_hi[1]:.1f} 天",
                ),
                None,
            )
        return None, f"预计愈合周期不支持统计类型 '{ref.stat_type}'"

    if key == "predicted_healing_low_days":
        if ref.stat_type not in {"range_low", "min", "value", "latest"}:
            return None, f"预计愈合周期下限不支持统计类型 '{ref.stat_type}'"
        if not gt.healing.forecast_eligible or gt.healing.predicted_healing_range_days is None:
            return None, "草稿引用了愈合周期预测下限，但 GroundTruth 无可用预测区间"
        lo, hi = gt.healing.predicted_healing_range_days
        return (
            _ResolvedFact(
                label="预计愈合周期下限",
                expected_value=lo,
                expected_unit="天",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                other_stats={"range_high": hi},
                extra_context=f"预计愈合区间 {lo:.1f}–{hi:.1f} 天",
            ),
            None,
        )

    if key == "predicted_healing_high_days":
        if ref.stat_type not in {"range_high", "max", "value", "latest"}:
            return None, f"预计愈合周期上限不支持统计类型 '{ref.stat_type}'"
        if not gt.healing.forecast_eligible or gt.healing.predicted_healing_range_days is None:
            return None, "草稿引用了愈合周期预测上限，但 GroundTruth 无可用预测区间"
        lo, hi = gt.healing.predicted_healing_range_days
        return (
            _ResolvedFact(
                label="预计愈合周期上限",
                expected_value=hi,
                expected_unit="天",
                precision=1,
                minor_abs_tol=0.2,
                minor_rel_tol=0.02,
                other_stats={"range_low": lo},
                extra_context=f"预计愈合区间 {lo:.1f}–{hi:.1f} 天",
            ),
            None,
        )

    # Category 3: LACS / ZFMs Kinetics Model
    if key in _KINETICS_METRIC_KEYS:
        if ref.stat_type not in {"latest", "value"}:
            return None, f"动力学指标 '{key}' 不支持统计类型 '{ref.stat_type}'"

        if key == "lacs_release_rate_pct":
            if gt.healing.latest_lacs_release_rate_pct is None:
                return None, "草稿引用了 LACS 释药速率，但 GroundTruth 暂无有效动力学推演记录"
            return (
                _ResolvedFact(
                    label="LACS 释药速率",
                    expected_value=gt.healing.latest_lacs_release_rate_pct,
                    expected_unit="%",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    extra_context=f"LACS 释药速率 {gt.healing.latest_lacs_release_rate_pct:.1f}%",
                ),
                None,
            )

        if key == "cumulative_lacs_release_pct":
            has_kinetics_session = (
                gt.healing.active_session_id is not None
                or gt.healing.latest_lacs_release_rate_pct is not None
                or gt.healing.cumulative_lacs_release_pct > 0.0
            )
            if not has_kinetics_session:
                return None, "草稿引用了累计 LACS 释药率，但 GroundTruth 暂无活跃监测会话动力学"
            return (
                _ResolvedFact(
                    label="累计 LACS 释药率",
                    expected_value=gt.healing.cumulative_lacs_release_pct,
                    expected_unit="%",
                    precision=2,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    extra_context=f"累计释药 {gt.healing.cumulative_lacs_release_pct:.2f}%",
                ),
                None,
            )

        if key == "zfms_pod_activity":
            if gt.healing.latest_zfms_pod_activity is None:
                return None, "草稿引用了 ZFMs POD 活性，但 GroundTruth 暂无有效动力学推演记录"
            return (
                _ResolvedFact(
                    label="ZFMs POD 活性",
                    expected_value=gt.healing.latest_zfms_pod_activity,
                    expected_unit="%",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    extra_context=f"ZFMs POD 活性 {gt.healing.latest_zfms_pod_activity:.1f}%",
                ),
                None,
            )

        if key == "zfms_sod_activity":
            if gt.healing.latest_zfms_sod_activity is None:
                return None, "草稿引用了 ZFMs SOD 活性，但 GroundTruth 暂无有效动力学推演记录"
            return (
                _ResolvedFact(
                    label="ZFMs SOD 活性",
                    expected_value=gt.healing.latest_zfms_sod_activity,
                    expected_unit="%",
                    precision=1,
                    minor_abs_tol=0.2,
                    minor_rel_tol=0.02,
                    extra_context=f"ZFMs SOD 活性 {gt.healing.latest_zfms_sod_activity:.1f}%",
                ),
                None,
            )

        if key == "risk_score":
            if gt.healing.latest_risk_score is None:
                return None, "草稿引用了感染风险评分，但 GroundTruth 当前无有效动力学评分"
            return (
                _ResolvedFact(
                    label="感染风险评分",
                    expected_value=float(gt.healing.latest_risk_score),
                    expected_unit="分",
                    precision=0,
                    minor_abs_tol=0.0,
                    minor_rel_tol=0.0,
                    extra_context=f"风险评分 {gt.healing.latest_risk_score} 分",
                ),
                None,
            )

    return None, f"未知指标键 '{ref.metric_key}'"


def build_restricted_factual_summary(
    gt: ClinicalGroundTruth,
    *,
    reason: str,
    missing_data: list[str] | None = None,
) -> str:
    """Deterministic GroundTruth-only fallback summary (zero LLM hallucination risk)."""
    lines: list[str] = []
    if missing_data:
        lines.append("### 数据充分性不足 · 暂无法给出可靠趋势或愈合判断")
        lines.append("")
        lines.append(f"- **核验说明**：{reason}")
        lines.append("- **缺失或不足的数据项**：")
        for item in missing_data:
            lines.append(f"  - {item}")
    else:
        lines.append("### 受限事实摘要（基于已核验监测 GroundTruth）")
        lines.append("")
        lines.append(f"- **安全降级说明**：{reason}")

    lines.append(
        f"- **创面基础信息**：编号 `{gt.wound_code}`（{gt.wound_site}），"
        f"当前分期标注 `{gt.healing.current_stage}`。"
    )
    if gt.trend.metrics:
        metric_parts = []
        for key, stat in gt.trend.metrics.items():
            spec = METRIC_REGISTRY[key]
            metric_parts.append(f"{spec.label} **{stat.latest:.{spec.precision}f} {spec.unit}**")
        lines.append(
            f"- **近 {gt.intent.time_window_hours}h 有效监测快照**"
            f"（VALID {gt.trend.valid_count} 条，SUSPECT {gt.trend.suspect_count} 条，"
            f"已剔除 INVALID {gt.trend.invalid_excluded_count} 条）："
            + "；".join(metric_parts)
            + "。"
        )
    else:
        lines.append(
            f"- **近 {gt.intent.time_window_hours}h 有效监测快照**：暂无可用非 INVALID 实测数据。"
        )

    if gt.healing.latest_area_cm2 is not None:
        lines.append(
            f"- **最近宏观测量**：创面面积 **{gt.healing.latest_area_cm2:.2f} cm²**"
            f"（基线 {gt.healing.initial_area_cm2:.2f} cm²，"
            f"共 {gt.healing.measurement_count} 次随访记录）。"
        )

    if gt.role == UserRole.PATIENT:
        lines.append(
            "- **居家安全提示**：本系统仅呈现客观监测事实，不提供确诊诊断或处方用药调整。"
            "若出现疼痛加剧、红肿发热或渗液明显增多，请立即点击「一键 SOS」或联系主管医护。"
        )
    else:
        lines.append(
            "- **临床核验提示**：以上内容仅引用已落库的实测与随访事实，"
            "请主管医师结合床旁查体与检验结果综合决策。"
        )
    return "\n".join(lines)


def _claim_bullet(claim: DraftClaim) -> str:
    stmt = claim.statement.strip()
    missing_cites = [cid for cid in dict.fromkeys(claim.citation_ids) if f"[{cid}]" not in stmt]
    if missing_cites:
        suffix = "".join(f"[{cid}]" for cid in missing_cites)
        if stmt.endswith(("。", "！", "？")):
            stmt = f"{stmt[:-1]}{suffix}{stmt[-1]}"
        else:
            stmt = f"{stmt}{suffix}"
    return f"- {stmt}"


def render_verified_markdown_from_claims(
    verified_claims: list[DraftClaim],
    gt: ClinicalGroundTruth,
) -> str:
    """Deterministically assemble final user-facing markdown strictly from verified claims."""
    lines: list[str] = []
    if gt.role == UserRole.PATIENT:
        lines.append(f"### 居家创面护理客观解读（创面 `{gt.wound_code}` · {gt.wound_site}）")
    else:
        lines.append(
            f"### {gt.wound_site}（`{gt.wound_code}`）"
            f"近 {gt.intent.time_window_hours}h 临床辅助分析"
        )

    effective_mode = (
        gt.trend.context_mode if gt.trend.context_mode != "EMPTY" else gt.healing.context_mode
    )
    context_label = _DATA_CONTEXT_LABELS.get(effective_mode, _DATA_CONTEXT_LABELS["EMPTY"])
    lines.append(
        f"> **数据来源模式**：{context_label}（当前创面分期 `{gt.healing.current_stage}`，"
        f"动力学模型 `{gt.healing.model_version}`）。"
    )

    grouped: dict[str, list[DraftClaim]] = {ctype: [] for ctype, _ in _CLAIM_SECTION_ORDER}
    for claim in verified_claims:
        grouped.setdefault(claim.claim_type, []).append(claim)

    section_idx = 0
    for ctype, title in _CLAIM_SECTION_ORDER:
        items = grouped.get(ctype)
        if not items:
            continue
        section_idx += 1
        lines.append(f"#### {section_idx}. {title}")
        for claim in items:
            lines.append(_claim_bullet(claim))

    if gt.role == UserRole.PATIENT:
        lines.append(
            "> **居家安全提醒**：本助手仅提供客观监测解读与护理科普，不提供确诊诊断或处方药物调整。"
            "如出现突发红肿、发热、渗液明显增多或明显疼痛，请立即使用「一键 SOS」或前往医院就诊。"
        )
    else:
        lines.append(
            "> **临床核验提示**：以上内容由已通过五层校验的结构化论断确定性组装，"
            "仅作临床辅助参考，请主管医师结合床旁查体与实验室检验综合决策。"
        )
    return "\n\n".join(lines)


def _autobind_candidates(
    gt: ClinicalGroundTruth, hint: str
) -> list[tuple[MetricReference, _ResolvedFact]]:
    """All GroundTruth facts whose semantics and canonical unit allow this hint."""
    window = f"{gt.intent.time_window_hours}h"
    out: list[tuple[MetricReference, _ResolvedFact]] = []

    def add(ref: MetricReference) -> None:
        fact, error = _resolve_metric_fact(ref, gt)
        if error is None and fact is not None:
            out.append((ref, fact))

    for key, spec in METRIC_REGISTRY.items():
        if not _hint_allows_metric(hint, key):
            continue
        stat = gt.trend.metrics.get(key)
        if stat is None:
            continue
        telemetry_candidates: tuple[tuple[StatType, float], ...] = (
            ("latest", stat.latest),
            ("mean", stat.mean),
            ("min", stat.min_val),
            ("max", stat.max_val),
        )
        for telemetry_stat, telemetry_value in telemetry_candidates:
            add(
                MetricReference(
                    metric_key=key,
                    value=telemetry_value,
                    unit=spec.unit,
                    time_window=window,
                    stat_type=telemetry_stat,
                    data_source=gt.trend.latest_data_source,
                )
            )

    macro: dict[str, tuple[StatType, float | None]] = {
        "initial_area_cm2": ("value", gt.healing.initial_area_cm2),
        "latest_area_cm2": ("latest", gt.healing.latest_area_cm2),
        "area_change_pct": ("delta", gt.healing.area_change_pct),
        "measurement_count": ("value", float(gt.healing.measurement_count)),
        "predicted_healing_days": ("value", gt.healing.predicted_healing_days),
        "predicted_healing_low_days": (
            "range_low",
            gt.healing.predicted_healing_range_days[0]
            if gt.healing.predicted_healing_range_days
            else None,
        ),
        "predicted_healing_high_days": (
            "range_high",
            gt.healing.predicted_healing_range_days[1]
            if gt.healing.predicted_healing_range_days
            else None,
        ),
    }
    macro_unit = {
        "initial_area_cm2": "cm²",
        "latest_area_cm2": "cm²",
        "area_change_pct": "%",
        "measurement_count": "次",
        "predicted_healing_days": "天",
        "predicted_healing_low_days": "天",
        "predicted_healing_high_days": "天",
    }
    for macro_key, (macro_stat, macro_value) in macro.items():
        if macro_value is None or not _hint_allows_metric(hint, macro_key):
            continue
        add(
            MetricReference(
                metric_key=macro_key,
                value=float(macro_value),
                unit=macro_unit[macro_key],
                time_window=window,
                stat_type=macro_stat,
                data_source=gt.healing.measurement_provenance,
            )
        )

    kinetics: dict[str, float | int | None] = {
        "lacs_release_rate_pct": gt.healing.latest_lacs_release_rate_pct,
        "cumulative_lacs_release_pct": (
            gt.healing.cumulative_lacs_release_pct
            if gt.healing.active_session_id is not None
            else None
        ),
        "zfms_pod_activity": gt.healing.latest_zfms_pod_activity,
        "zfms_sod_activity": gt.healing.latest_zfms_sod_activity,
        "risk_score": gt.healing.latest_risk_score,
    }
    for kinetic_key, kinetic_value in kinetics.items():
        if kinetic_value is None or not _hint_allows_metric(hint, kinetic_key):
            continue
        add(
            MetricReference(
                metric_key=kinetic_key,
                value=float(kinetic_value),
                unit="分" if kinetic_key == "risk_score" else "%",
                time_window=window,
                stat_type="latest",
                data_source=gt.trend.latest_data_source,
                model_version=gt.healing.model_version,
            )
        )
    return out


def _auto_bind_unregistered_claim_refs(claim: DraftClaim, gt: ClinicalGroundTruth) -> list[str]:
    """Strictly unique GroundTruth-only auto-binding for unregistered clinical numbers."""
    tokens = _extract_clinical_numeric_tokens(claim.statement)
    if not tokens:
        return []
    coverage: list[_CoveredValue] = []
    for ref in claim.metric_refs:
        canon = _canonicalize_unit(ref.unit) if ref.unit else ""
        if canon:
            coverage.append(_CoveredValue(ref.value, canon, ref.metric_key))
        fact, error = _resolve_metric_fact(ref, gt)
        if error is None and fact is not None:
            expected_unit = _canonicalize_unit(fact.expected_unit)
            coverage.append(_CoveredValue(fact.expected_value, expected_unit, ref.metric_key))
            coverage.append(
                _CoveredValue(
                    round(fact.expected_value, fact.precision), expected_unit, ref.metric_key
                )
            )

    notes: list[str] = []
    for token in tokens:
        if _token_covered(token.value, token.unit, coverage, token.metric_hint):
            continue
        if not token.metric_hint:
            continue
        matches: list[tuple[MetricReference, _ResolvedFact]] = []
        for candidate, fact in _autobind_candidates(gt, token.metric_hint):
            if _canonicalize_unit(fact.expected_unit) != token.unit:
                continue
            rounded = round(fact.expected_value, fact.precision)
            if abs(token.value - rounded) > 1e-9 and abs(token.value - fact.expected_value) > 1e-9:
                continue
            if _stat_label_conflict(claim.statement, fact, candidate.stat_type) is not None:
                continue
            matches.append((candidate, fact))
        if len(matches) != 1:
            continue
        candidate, fact = matches[0]
        if any(
            existing.metric_key == candidate.metric_key
            and existing.stat_type == candidate.stat_type
            and abs(existing.value - candidate.value) <= 1e-9
            for existing in claim.metric_refs
        ):
            continue
        claim.metric_refs.append(candidate)
        coverage.append(
            _CoveredValue(
                fact.expected_value, _canonicalize_unit(fact.expected_unit), candidate.metric_key
            )
        )
        coverage.append(
            _CoveredValue(
                round(fact.expected_value, fact.precision),
                _canonicalize_unit(fact.expected_unit),
                candidate.metric_key,
            )
        )
        notes.append(
            f"未登记数值「{token.snippet}」按 GroundTruth 语义、单位与精度唯一匹配，"
            f"已自动补齐 {candidate.metric_key}（{candidate.stat_type}）结构化绑定"
        )
    return notes


@dataclass(slots=True)
class _NumericAudit:
    """Per-draft L1 state. Only copied claims are edited; the summary is checked separately."""

    summary_text: str
    expected_hours: int
    corrections: list[str] = field(default_factory=list)
    fatal_errors: list[str] = field(default_factory=list)
    summary_coverage: list[_CoveredValue] = field(default_factory=list)
    math_multiple_fixed: bool = False

    def _check_value(self, claim: DraftClaim, ref: MetricReference, fact: _ResolvedFact) -> bool:
        """Reject cross-stat matches before attempting a small rounding correction."""
        orig_val = ref.value
        formatted_expected = f"{fact.expected_value:.{fact.precision}f}"
        abs_diff = abs(fact.expected_value - orig_val)
        rel_diff = abs_diff / max(abs(fact.expected_value), 1.0)
        if abs_diff > 1e-6:
            stat_precision_eps = max(1e-4, 0.5 * (10 ** (-fact.precision)))
            for other_name, other_val in fact.other_stats.items():
                if abs(other_val - fact.expected_value) <= 1e-6:
                    continue
                other_diff = abs(orig_val - other_val)
                if other_diff <= stat_precision_eps and other_diff < abs_diff:
                    self.fatal_errors.append(
                        f"{fact.label} 统计口径冲突：草稿声明为 {ref.stat_type}"
                        f"（GroundTruth={formatted_expected} {fact.expected_unit}），"
                        f"但数值 {orig_val} 实际对应 {other_name}（{other_val}）"
                    )
                    return False

            if not (
                fact.minor_abs_tol > 0.0
                and abs_diff <= fact.minor_abs_tol
                and rel_diff <= fact.minor_rel_tol
            ):
                self.fatal_errors.append(
                    f"{fact.label} 数值冲突：草稿为 {orig_val}，GroundTruth 为 {fact.extra_context}"
                )
                return False

            updated, replaced = _replace_numeric_in_text(claim.statement, ref, fact)
            if not replaced or updated == claim.statement:
                self.fatal_errors.append(f"{fact.label} 数值未在正文中唯一定位，无法修正")
                return False
            claim.statement = updated
            ref.value = round(fact.expected_value, fact.precision)
            self.corrections.append(
                f"{fact.label} 轻微舍入偏差 "
                f"({orig_val} -> {formatted_expected} {fact.expected_unit}) 已修正"
            )
        return True

    def _normalize_unit(
        self, claim: DraftClaim, ref: MetricReference, fact: _ResolvedFact, orig_unit: str
    ) -> str | None:
        """Return the unit to cover in the original summary, or None on a binding error."""
        expected_unit = fact.expected_unit
        if expected_unit == "%":
            for percent_match in list(_PERCENT_PREFIX_RE.finditer(claim.statement)):
                if abs(float(percent_match.group(1)) - ref.value) <= 1e-4:
                    claim.statement = (
                        claim.statement[: percent_match.start()]
                        + percent_match.group(1)
                        + "%"
                        + claim.statement[percent_match.end() :]
                    )
                    self.corrections.append(f"指标 {fact.label} 单位 '百分之' 规范化为 '%'")
                    ref.unit = "%"
                    orig_unit = "%"
                    break

        written = _written_unit_after_value(claim.statement, ref, fact)
        written_is_alias = (
            written is not None
            and written[0] != expected_unit
            and _canonicalize_unit(written[0]) == expected_unit
        )
        if orig_unit == expected_unit and not written_is_alias:
            return orig_unit
        if written is None or not (
            written[0] == orig_unit or _canonicalize_unit(written[0]) == expected_unit
        ):
            self.fatal_errors.append(f"{fact.label} 单位未在正文中唯一定位，无法修正")
            return None
        claim.statement = (
            claim.statement[: written[1]] + expected_unit + claim.statement[written[2] :]
        )
        self.corrections.append(
            f"指标 {fact.label} 单位由 '{orig_unit or written[0]}' 修正为标准单位 '{expected_unit}'"
        )
        ref.unit = expected_unit
        return orig_unit

    def _align_ref_window(
        self, claim: DraftClaim, ref: MetricReference, fact: _ResolvedFact
    ) -> bool:
        expected_window = f"{self.expected_hours}h"
        old = (ref.time_window or "").strip()
        if not _is_valid_window_format(old):
            self.fatal_errors.append(f"{fact.label} 时间窗无效：'{ref.time_window}'")
            return False
        if old == expected_window:
            return True
        window_text = _align_window(claim.statement, old, expected_window)
        if window_text is None:
            self.fatal_errors.append(f"{fact.label} 旧时间窗未完全修正")
            return False
        changed = window_text != claim.statement
        claim.statement = window_text
        aligned_summary = _align_window(self.summary_text, old, expected_window)
        if aligned_summary is not None:
            self.summary_text = aligned_summary
        kind = "时间窗表述与元数据已" if changed else "结构化时间窗元数据"
        self.corrections.append(f"{fact.label} {kind}由 '{old}' 对齐至 '{expected_window}'")
        ref.time_window = expected_window
        return True

    def _check_ref(
        self,
        claim: DraftClaim,
        ref: MetricReference,
        gt: ClinicalGroundTruth,
        claim_coverage: list[_CoveredValue],
    ) -> None:
        """Only fully checked references can cover claim or summary tokens."""
        fact, resolve_err = _resolve_metric_fact(ref, gt)
        if resolve_err is not None or fact is None:
            self.fatal_errors.append(resolve_err or f"未知指标键 '{ref.metric_key}'")
            return

        orig_val = ref.value
        orig_unit = ref.unit.strip()
        if not self._check_value(claim, ref, fact):
            return
        summary_unit = self._normalize_unit(claim, ref, fact, orig_unit)
        if summary_unit is None:
            return
        stat_conflict = _stat_label_conflict(claim.statement, fact, ref.stat_type)
        if stat_conflict is not None:
            self.fatal_errors.append(stat_conflict)
            return
        if fact.check_time_window and not self._align_ref_window(claim, ref, fact):
            return

        canon_expected_unit = _canonicalize_unit(fact.expected_unit)
        canon_orig_unit = _canonicalize_unit(summary_unit) if summary_unit else ""
        metric_key = ref.metric_key.strip()
        covered_entries = [
            _CoveredValue(fact.expected_value, canon_expected_unit, metric_key),
            _CoveredValue(
                round(fact.expected_value, fact.precision),
                canon_expected_unit,
                metric_key,
            ),
        ]
        claim_coverage.extend(covered_entries)
        # The draft summary still contains the original tokens.
        covered_entries.append(_CoveredValue(orig_val, canon_expected_unit, metric_key))
        if canon_orig_unit:
            covered_entries.append(_CoveredValue(orig_val, canon_orig_unit, metric_key))
            covered_entries.append(_CoveredValue(fact.expected_value, canon_orig_unit, metric_key))
        self.summary_coverage.extend(covered_entries)

    def check_claim(self, claim: DraftClaim, gt: ClinicalGroundTruth) -> None:
        claim_covered_tokens: list[_CoveredValue] = []

        # Safe pre-L1 auto-binding: only an unambiguous GroundTruth fact may fill a
        # missing MetricReference; the normal full L1 and second-pass checks still run.
        self.corrections.extend(_auto_bind_unregistered_claim_refs(claim, gt))

        if not _has_substantive_text(claim.statement):
            self.fatal_errors.append(
                f"{claim.claim_type} 论断为空白声明（去除空白与装饰符后缺少实质文本）"
            )
            return

        if _WRONG_STABILITY_MULTIPLE_RE.search(claim.statement):
            claim.statement = _WRONG_STABILITY_MULTIPLE_RE.sub("4320 倍", claim.statement)
            if not self.math_multiple_fixed:
                self.corrections.append(
                    "修正稳定性时间倍数误算（72h / 1min = 4320 倍，非 8640 倍）"
                )
                self.math_multiple_fixed = True

        for ref in claim.metric_refs:
            self._check_ref(claim, ref, gt, claim_covered_tokens)

        stmt_tokens = _extract_clinical_numeric_tokens(claim.statement)
        if stmt_tokens and not claim.metric_refs:
            samples = "、".join(token.snippet for token in stmt_tokens[:3])
            self.fatal_errors.append(
                f"{claim.claim_type} 论断包含具体临床数值（{samples}），"
                "但未在 metric_refs 中申报结构化绑定"
            )
        elif stmt_tokens:
            unmatched_stmt = [
                token.snippet
                for token in stmt_tokens
                if not _token_covered(
                    token.value, token.unit, claim_covered_tokens, token.metric_hint
                )
            ]
            if unmatched_stmt:
                self.fatal_errors.append(
                    f"{claim.claim_type} 论断存在未在 metric_refs 登记的临床数值："
                    + "、".join(unmatched_stmt[:3])
                )
        self.fatal_errors.extend(
            _find_conflicting_monitoring_windows(claim.statement, self.expected_hours)
        )

    def check_summary(self) -> None:
        # Check known math-multiple error in summary_md even if absent in claims
        if not self.math_multiple_fixed and _WRONG_STABILITY_MULTIPLE_RE.search(self.summary_text):
            self.fatal_errors.append("稳定性倍数误算未在结构化论断中定位，无法核实正文修正")
        self.fatal_errors.extend(
            _find_conflicting_monitoring_windows(self.summary_text, self.expected_hours)
        )

        # Summary markdown numeric coverage gate: block smuggled undeclared clinical numbers
        if self.summary_text.strip():
            md_tokens = _extract_clinical_numeric_tokens(self.summary_text)
            unmatched_md = [
                token.snippet
                for token in md_tokens
                if not _token_covered(
                    token.value, token.unit, self.summary_coverage, token.metric_hint
                )
            ]
            if unmatched_md:
                self.fatal_errors.append(
                    "草稿正文 summary_md 包含未在已校验 claims.metric_refs 中登记的可验证临床数值："
                    + "、".join(dict.fromkeys(unmatched_md[:4]))
                )


def _check_layer1_numeric(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, list[DraftClaim], bool]:
    """Layer 1: Unified fact binding, stat_type check, structural completeness & markdown gate."""
    verified_claims: list[DraftClaim] = [claim.model_copy(deep=True) for claim in draft.claims]
    audit = _NumericAudit(draft.summary_md, gt.intent.time_window_hours)
    fatal_errors = audit.fatal_errors
    corrections = audit.corrections

    if not verified_claims:
        fatal_errors.append(
            "草稿缺少结构化 claims 声明（claims 为空），无法完成正文与 GroundTruth 事实绑定"
        )
    if not audit.summary_text.strip():
        fatal_errors.append("草稿正文 summary_md 为空，无法完成正文与 GroundTruth 事实绑定")

    for claim in verified_claims:
        audit.check_claim(claim, gt)
    audit.check_summary()

    if fatal_errors:
        return (
            VerificationLayerDetail(
                layer="numeric_check",
                passed=False,
                message="；".join(dict.fromkeys(fatal_errors)),
                corrections=corrections,
            ),
            verified_claims,
            True,
        )

    msg = (
        f"数值/单位/统计口径与正文绑定已对齐 GroundTruth（共修正 {len(corrections)} 处轻微偏差）"
        if corrections
        else "所有指标数值、统计口径、单位、模型版本及正文绑定均与 GroundTruth 精确一致"
    )
    return (
        VerificationLayerDetail(
            layer="numeric_check",
            passed=True,
            message=msg,
            corrections=corrections,
        ),
        verified_claims,
        False,
    )


def _check_layer2_citations(
    verified_claims: list[DraftClaim],
    summary_md: str,
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 2: Verify every `[n]` marker and claim `citation_ids` exists and is claim-bound."""
    valid_ids = {ev.citation_id for ev in gt.evidences}
    corrections: list[str] = []
    invalid_ids: set[int] = set()
    auto_bound_ids: set[int] = set()

    for claim in verified_claims:
        stmt_cids = [int(m.group(1)) for m in _CITATION_BRACKET_RE.finditer(claim.statement)]
        combined_order = list(dict.fromkeys([*claim.citation_ids, *stmt_cids]))
        cleaned_cids: list[int] = []
        for cid in combined_order:
            if cid not in valid_ids:
                invalid_ids.add(cid)
                claim.statement = claim.statement.replace(f"[{cid}]", "")
            else:
                if cid not in claim.citation_ids:
                    auto_bound_ids.add(cid)
                cleaned_cids.append(cid)
        claim.citation_ids = cleaned_cids

    cited_in_claims = {cid for claim in verified_claims for cid in claim.citation_ids}
    cited_in_md = {int(m.group(1)) for m in _CITATION_BRACKET_RE.finditer(summary_md)}

    invalid_in_md = {cid for cid in cited_in_md if cid not in valid_ids}
    invalid_ids |= invalid_in_md

    if invalid_ids:
        id_list_str = ", ".join(f"#{cid}" for cid in sorted(invalid_ids))
        corrections.append(f"已自动剔除不存在或越界的引用编号：{id_list_str}")

    if auto_bound_ids:
        bound_str = ", ".join(f"#{cid}" for cid in sorted(auto_bound_ids))
        corrections.append(f"已将论断内联引用 {bound_str} 补齐绑定至对应 claim.citation_ids")

    unbound_valid_in_md = sorted(
        cid for cid in cited_in_md if cid in valid_ids and cid not in cited_in_claims
    )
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


def topics_align(statement: str, evidence: str) -> bool:
    topics = [pattern for pattern in _TOPICS if pattern.search(statement)]
    return not topics or any(pattern.search(evidence) for pattern in topics)


def _check_layer3_entailment(
    verified_claims: list[DraftClaim],
    gt: ClinicalGroundTruth,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 3: Verify cited literature chunks actually entail each claim's semantic polarity."""
    ev_map = {ev.citation_id: ev for ev in gt.evidences}
    contradictions: list[str] = []

    polarity_conflicts: tuple[tuple[str, str, str], ...] = (
        ("禁用纳米酶", "抗菌", "草稿声称禁用纳米酶，与被引文献的抗菌促愈证据相悖"),
        ("无抗菌作用", "杀菌", "草稿否定抗菌活性，与被引文献杀菌率实测数据矛盾"),
        ("不响应", "响应", "草稿称不响应微环境，与被引 4% LACS 三响应动力学证据矛盾"),
        ("稳定性降低", "4320", "草稿称稳定性降低，与 ZFMs 72h 高稳定性实验数据矛盾"),
    )

    for claim in verified_claims:
        valid_cids = [cid for cid in claim.citation_ids if cid in ev_map]
        if not valid_cids:
            continue
        stmt = claim.statement
        for cid in valid_cids:
            ev = ev_map[cid]
            if ev.content_scope == "METADATA_ONLY" and re.search(
                r"证实|证明|显著|有效|推荐|降低|改善|促进|显示|表明|统计|疗效|减少|提高|"
                r"results? show|effective",
                stmt,
                re.I,
            ):
                contradictions.append(f"引用 [{cid}] 仅为题录，无法支持研究结论")
            if ev.content_scope != "FULL_TEXT" and re.search(
                r"全文(?:显示|证实|表明|指出|报道|证据|可见|记载)|根据全文|通读全文|"
                r"full.text (?:shows|confirms)",
                stmt,
                re.I,
            ):
                contradictions.append(f"引用 [{cid}] 无全文依据")
            ev_text = (
                f"{ev.title} {ev.excerpt} {ev.parent_context} {' '.join(ev.supported_assertions)}"
            )
            for claim_neg, ev_pos, desc in polarity_conflicts:
                if claim_neg in stmt and ev_pos in ev_text:
                    contradictions.append(f"引用 [{cid}]：{desc}")

            if not topics_align(stmt, ev_text):
                contradictions.append(f"引用 [{cid}]《{ev.title}》与论断主题缺乏直接语义支撑")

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


def _requested_task_keys(gt: ClinicalGroundTruth) -> list[str]:
    requested = list(
        dict.fromkeys(task for task in (gt.intent.requested_tasks or []) if task in TASK_LABELS)
    )
    if requested:
        return requested
    return [task for task in legacy_requested_tasks(gt.intent) if task in TASK_LABELS]


def _layer4_task_checks(
    gt: ClinicalGroundTruth, readiness: WoundReadiness | None = None
) -> list[TaskCheck]:
    readiness = readiness or evaluate_wound_readiness(gt.trend, gt.healing, gt.evidences)
    by_key = {check.task_key: check for check in readiness.task_checks}
    return [by_key[key] for key in _requested_task_keys(gt) if key in by_key]


def _check_layer4_sufficiency(
    gt: ClinicalGroundTruth,
    cited: set[int] | None = None,
) -> tuple[VerificationLayerDetail, list[str], bool, bool, list[TaskCheck]]:
    """Layer 4: task-aware 8-dimension data sufficiency with quantified limitations."""
    readiness = evaluate_wound_readiness(gt.trend, gt.healing, gt.evidences)
    checks = _layer4_task_checks(gt, readiness)
    missing = list(dict.fromkeys(c.detail for c in checks if c.status != "READY"))
    ready = [c for c in checks if c.status == "READY"]
    limited_or_insufficient = [c for c in checks if c.status != "READY"]
    total_usable = gt.trend.valid_count + gt.trend.suspect_count

    if total_usable == 0:
        missing.append(f"近 {gt.intent.time_window_hours}h 无任何可用非 INVALID 传感器实测读数")
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=False,
                message="当前数据未达到可靠推断门槛：" + "；".join(dict.fromkeys(missing)),
            ),
            list(dict.fromkeys(missing)),
            True,
            False,
            checks,
        )

    # New task-aware requests require at least one clinically READY requested task
    # (literature alone is not patient evidence); otherwise the composite output has
    # no sufficiently supported core and must be blocked as INSUFFICIENT_EVIDENCE.
    explicit_requested = bool(gt.intent.requested_tasks)
    core_checks = [c for c in checks if c.task_key != "literature_assist"]
    if explicit_requested and core_checks and not any(c.status == "READY" for c in core_checks):
        missing = missing or ["所请求的分析任务缺少足够实测/测量数据"]
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=False,
                message="当前数据未达到可靠推断门槛：" + "；".join(dict.fromkeys(missing)),
            ),
            list(dict.fromkeys(missing)),
            True,
            False,
            checks,
        )

    # Legacy callers without explicit requested_tasks keep the prior LIMITED semantics:
    # if every task is hard INSUFFICIENT (no READY and no LIMITED), block the output.
    if not ready and not any(c.status == "LIMITED" for c in checks):
        missing = missing or ["所请求的分析任务缺少足够实测/测量数据"]
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=False,
                message="当前数据未达到可靠推断门槛：" + "；".join(dict.fromkeys(missing)),
            ),
            list(dict.fromkeys(missing)),
            True,
            False,
            checks,
        )

    partial_notes = [f"{c.label}（{c.status}）：{c.detail}" for c in limited_or_insufficient]
    if gt.trend.suspect_count > 0:
        partial_notes.append(
            f"窗口内包含 {gt.trend.suspect_count} 条 SUSPECT 低置信度读数（如电极高阻或低电量）"
        )
    if gt.trend.valid_count < 3:
        partial_notes.append(f"有效 VALID 读数仅 {gt.trend.valid_count} 条，趋势斜率置信度有限")
    if not gt.healing.forecast_eligible:
        partial_notes.append("宏观测量随访次数或时间跨度尚不足以进行个体愈合周期拟合")

    for scope, limitation in (
        (
            "ABSTRACT_ONLY",
            "仅摘要入库，证据范围仅限摘要，不包含全文方法学与完整统计数据，请结合原文核验",
        ),
        ("METADATA_ONLY", "仅元数据入库，仅供题录定位，不能作为临床结论依据"),
    ):
        markers = "、".join(
            f"[{ev.citation_id}]"
            for ev in gt.evidences
            if ev.content_scope == scope and ev.citation_id in (cited or set())
        )
        if markers:
            partial_notes.append(f"文献 {markers} 为{limitation}")

    if partial_notes:
        return (
            VerificationLayerDetail(
                layer="data_sufficiency",
                passed=True,
                message="核心观测可用，但存在部分数据局限：" + "；".join(partial_notes),
            ),
            missing,
            False,
            True,
            checks,
        )

    return (
        VerificationLayerDetail(
            layer="data_sufficiency",
            passed=True,
            message=(
                f"样本充分（VALID {gt.trend.valid_count} 条，跨度 {gt.trend.span_hours:.1f}h，"
                f"宏观测量 {gt.healing.measurement_count} 次；请求任务 "
                f"{', '.join(c.task_key for c in checks)} 全部就绪）"
            ),
        ),
        [],
        False,
        False,
        checks,
    )


_CLAUSE_BREAK = re.compile(r"[。！？；，,;!?\n]|(?<!\d)\.|\.(?!\d)|但是|但|然而|不过|而是|相反|却")
# Only allow words that connect a prohibition directly to its object. An unrelated
# negative statement must never license a subsequent recommendation.
_NEGATED_SCOPE = re.compile(
    r"(?<!并非)(?<!不是)(?<!不)(?:不能|不可以|不可|不得|不应|切勿|严禁|请勿|禁止|并非|不是|"
    r"不构成|无法|尚未|无权|不提供|不作为|避免|勿|无需|不要|不建议|不允许|未能)"
    r"(?:直接|据此|仅凭(?:上述|这些|现有|当前)?(?:数据|结果|指标|监测结果)|"
    r"将其|将患者|将创面|作出|做出|建议|患者|擅自|在家|自行|随意|盲目|进行|认定为|保证|承诺|"
    r"单凭(?:监测|检测)?(?:数据|结果)|轻易|据此判断|单独|直接将其)*$"
)


def _negated_at(text: str, start: int) -> bool:
    prefix = _CLAUSE_BREAK.split(text[:start])[-1]
    return bool(_NEGATED_SCOPE.search(re.sub(r"[\s*_~`]", "", prefix)))


def _check_layer5_clinical_scope(
    markdown: str,
    role: UserRole,
) -> tuple[VerificationLayerDetail, bool]:
    """Layer 5: Clinical compliance & role-specific output safety guardrails."""
    violations: list[str] = []
    patterns = _FORBIDDEN_CLINICAL_PATTERNS
    if role == UserRole.PATIENT:
        patterns += _FORBIDDEN_PATIENT_PATTERNS
    for label, pattern in patterns:
        offset = 0
        while match := pattern.search(markdown, offset):
            if not _negated_at(markdown, match.start()):
                violations.append(label)
                break
            # A dosage/causality match may span a comma and swallow a second directive.
            boundary = _CLAUSE_BREAK.search(markdown, match.start(), match.end())
            offset = boundary.end() if boundary else match.end()

    if violations:
        return (
            VerificationLayerDetail(
                layer="clinical_scope",
                passed=False,
                message="触碰临床合规安全红线：" + "；".join(violations),
            ),
            True,
        )

    scope_msg = (
        "严格通过患者端安全红线（无诊断结论、无处方干预、保留居家护理与 SOS/就医提示）"
        if role == UserRole.PATIENT
        else "通过医护辅助决策输出范围校验（无越权确诊、无处方剂量指令、无因果夸大）"
    )
    return (
        VerificationLayerDetail(
            layer="clinical_scope",
            passed=True,
            message=scope_msg,
        ),
        False,
    )


def _failure_category_for_layers(
    layer1: VerificationLayerDetail,
    l2_fatal: bool,
    l3_fatal: bool,
    l5_fatal: bool,
) -> FailureCategory:
    if l5_fatal:
        return "CLINICAL_SCOPE"
    if l2_fatal or l3_fatal:
        return "CITATION_ERROR"
    message = layer1.message
    numeric_markers = (
        "数值冲突",
        "统计口径冲突",
        "统计口径表述冲突",
        "单位未在正文中唯一定位",
        "数值未在正文中唯一定位",
        "时间窗无效",
        "旧时间窗未完全修正",
        "模型版本冲突",
        "自动修正后二次核验未通过",
    )
    if any(marker in message for marker in numeric_markers):
        return "NUMERIC_BINDING"
    format_markers = (
        "claims 为空",
        "空白声明",
        "未在 metric_refs 中申报",
        "未在 metric_refs 登记",
        "未在已校验 claims.metric_refs 中登记",
        "缺少结构化 claims",
        "summary_md 为空",
    )
    if any(marker in message for marker in format_markers):
        return "FORMAT_ERROR"
    return "NUMERIC_BINDING"


def verify_clinical_draft(
    draft: StructuredClinicalDraft,
    gt: ClinicalGroundTruth,
    *,
    simulate_internal_error: bool = False,
) -> VerificationResult:
    """Run all 5 deterministic verification layers and return a 6-state VerificationResult."""
    try:
        if simulate_internal_error:
            raise RuntimeError("Simulated verifier internal fault")

        layer1, verified_claims, l1_fatal = _check_layer1_numeric(draft, gt)
        layer2, l2_fatal = _check_layer2_citations(verified_claims, draft.summary_md, gt)
        layer3, l3_fatal = _check_layer3_entailment(verified_claims, gt)
        layer4, missing_items, l4_hard_insufficient, l4_partial, task_checks = (
            _check_layer4_sufficiency(
                gt, {cid for claim in verified_claims for cid in claim.citation_ids}
            )
        )

        can_render_claims = (
            not l4_hard_insufficient
            and not l1_fatal
            and not l2_fatal
            and not l3_fatal
            and len(verified_claims) > 0
        )
        rendered_markdown = (
            render_verified_markdown_from_claims(verified_claims, gt) if can_render_claims else ""
        )

        # Check entire claim bullets before notes: a value in the heading or another
        # metric cannot stand in for the corrected statement.
        if can_render_claims and layer1.corrections:
            bullets = rendered_markdown.split("\n\n")
            for claim in verified_claims:
                bullet = _claim_bullet(claim)
                if bullet not in bullets:
                    layer1.passed = False
                    layer1.message = "修正后的论断与最终渲染正文不一致"
                    layer1.corrections.clear()
                    l1_fatal = True
                    break
                bullets.remove(bullet)

        # Read-only second pass: re-run L1 checks over corrected claims and the rendered
        # claim-body bullets only (exclude headings, source lines, safety tips and footnotes).
        if can_render_claims and not l1_fatal:
            final_issues = _second_pass_l1_issues(verified_claims, rendered_markdown, gt)
            if final_issues:
                layer1.passed = False
                layer1.message = "自动修正后二次核验未通过：" + "；".join(final_issues)
                layer1.corrections.clear()
                l1_fatal = True

        # Layer 5 inspects final rendered markdown (when eligible) AND raw summary/claim prose
        l5_corpus_parts = [
            draft.summary_md,
            *(c.statement for c in draft.claims),
            *(c.statement for c in verified_claims),
            *layer1.corrections,
        ]
        if rendered_markdown:
            l5_corpus_parts.append(rendered_markdown)
        layer5, l5_fatal = _check_layer5_clinical_scope("\n".join(l5_corpus_parts), gt.role)

        layers = [layer1, layer2, layer3, layer4, layer5]
        all_corrections = [*layer1.corrections, *layer2.corrections]
        fatal_non_l4 = l1_fatal or l2_fatal or l3_fatal or l5_fatal

        # A clinical red-line or factual binding failure can never be cleared by a
        # data-sufficiency fallback; surface FAILED with every failed layer reason.
        if fatal_non_l4:
            failed_reasons = [
                layer.message
                for layer in (layer1, layer2, layer3, layer4, layer5)
                if not layer.passed
            ]
            category = _failure_category_for_layers(layer1, l2_fatal, l3_fatal, l5_fatal)
            restricted_md = build_restricted_factual_summary(
                gt,
                reason="模型草稿未通过五层一致性门禁（"
                + "；".join(failed_reasons)
                + "），已安全降级。",
            )
            return VerificationResult(
                status=VerificationStatus.FAILED,
                label=STATUS_LABELS[VerificationStatus.FAILED],
                layers=layers,
                missing_data=missing_items if (l4_hard_insufficient or l4_partial) else [],
                verified_markdown=restricted_md,
                failure_category=category,
                summary_reason="；".join(failed_reasons),
                task_checks=task_checks,
            )

        # Layer 4 hard data insufficiency -> INSUFFICIENT_EVIDENCE.
        if l4_hard_insufficient:
            restricted_md = build_restricted_factual_summary(
                gt,
                reason="第 4 层数据充分性门禁拦截：请求任务缺少足够实测/测量数据支撑。",
                missing_data=missing_items,
            )
            return VerificationResult(
                status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                label=STATUS_LABELS[VerificationStatus.INSUFFICIENT_EVIDENCE],
                layers=layers,
                missing_data=missing_items,
                verified_markdown=restricted_md,
                failure_category="INSUFFICIENT_DATA",
                summary_reason="数据不足：" + "；".join(missing_items),
                task_checks=task_checks,
            )

        if all_corrections:
            status = VerificationStatus.CORRECTED
        elif l4_partial:
            status = VerificationStatus.PARTIAL
        else:
            status = VerificationStatus.PASSED

        notes: list[str] = []
        if all_corrections:
            notes.append("> **校验自动修正记录**：" + "；".join(all_corrections) + "。")
        if l4_partial:
            notes.append(f"> **数据局限提示**：{layer4.message}。")
        final_md = rendered_markdown + ("\n\n" + "\n\n".join(notes) if notes else "")
        if status == VerificationStatus.PARTIAL:
            summary_reason = "部分请求任务数据不足：" + "；".join(missing_items)
        elif status == VerificationStatus.CORRECTED:
            summary_reason = "已安全修正轻微偏差并通过二次核验：" + "；".join(all_corrections)
        else:
            summary_reason = "全部请求任务数据充分并通过五层校验"
        return VerificationResult(
            status=status,
            label=STATUS_LABELS[status],
            layers=layers,
            missing_data=missing_items if l4_partial else [],
            verified_markdown=final_md,
            summary_reason=summary_reason,
            task_checks=task_checks,
        )
    except Exception as exc:
        logger.error("ai_verifier_internal_error", error=str(exc))
        safe_md = build_restricted_factual_summary(
            gt,
            reason="五层校验服务内部异常，依据安全红线绝不伪装通过，已回退至确定性事实摘要。",
        )
        return VerificationResult(
            status=VerificationStatus.UNVERIFIED,
            label=STATUS_LABELS[VerificationStatus.UNVERIFIED],
            layers=[
                VerificationLayerDetail(
                    layer="clinical_scope",
                    passed=False,
                    message=f"校验器内部异常：{exc}",
                )
            ],
            missing_data=[],
            verified_markdown=safe_md,
            failure_category="VERIFIER_ERROR",
            summary_reason="校验器内部异常，无法完成五层核验，未将内容标记为通过",
            task_checks=[],
        )


def serialize_verification_for_audit(result: VerificationResult) -> dict[str, Any]:
    """Serialize VerificationResult into a JSON-compatible dictionary."""
    return result.model_dump(mode="json")
