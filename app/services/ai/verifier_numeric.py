"""Layer 1: Numeric/unit extraction, fact binding, auto-binding, and read-only second-pass check."""

import re
from dataclasses import dataclass, field

from app.core.metrics import METRIC_REGISTRY
from app.services.ai.schemas import (
    DraftClaim,
    MetricReference,
    StatType,
    StructuredClinicalDraft,
    VerificationLayerDetail,
)
from app.services.ai.verifier_facts import ClinicalGroundTruth, ResolvedFact, resolve_metric_fact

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


@dataclass(frozen=True, slots=True)
class ClinicalNumericToken:
    """A clinical numeric token with optional metric ownership context."""

    value: float
    unit: str
    snippet: str
    metric_hint: str | None = None
    raw_unit: str | None = None
    start: int = 0
    end: int = 0


@dataclass(frozen=True, slots=True)
class CoveredValue:
    """A covered GroundTruth value scoped to the metric key that justified it."""

    value: float
    unit: str
    metric_key: str | None = None


def canonicalize_unit(unit: str) -> str:
    """Normalize Chinese/ASCII/Unicode unit aliases to canonical clinical display units."""
    cleaned = unit.strip().replace("µ", "μ")
    return _UNIT_CANONICAL_MAP.get(cleaned.lower(), cleaned)


def mask_span(text: str, start: int, end: int) -> str:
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


def prepare_clinical_text(text: str) -> str:
    working = re.sub(r"[*_`]+", "", text)
    for mask_pat in _NON_CLINICAL_MASK_PATTERNS:
        working = mask_pat.sub(lambda m: " " * len(m.group(0)), working)
    return working


def extract_clinical_numeric_tokens(text: str) -> list[ClinicalNumericToken]:
    """Extract clinical numeric tokens with canonical units and optional metric hints."""
    if not text or not text.strip():
        return []

    working = prepare_clinical_text(text)
    tokens: list[ClinicalNumericToken] = []

    def _append_token(
        value: float,
        unit_raw: str,
        start: int,
        end: int,
        snippet: str,
        raw_unit: str | None,
    ) -> None:
        unit = canonicalize_unit(unit_raw)
        hint = _infer_metric_hint(working, start, end, unit)
        tokens.append(ClinicalNumericToken(value, unit, snippet, hint, raw_unit, start, end))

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
            working = mask_span(working, match.start(), match.end())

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
            working = mask_span(working, match.start(), match.end())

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
                ClinicalNumericToken(
                    float(match.group("value")),
                    unit,
                    match.group(0).strip(),
                    hint,
                    None,
                    match.start(),
                    match.end(),
                )
            )
        working = mask_span(working, match.start(), match.end())

    return tokens


def hint_allows_metric(hint: str, metric_key: str) -> bool:
    members = _HINT_GROUP_MEMBERS.get(hint)
    if members is not None:
        return metric_key in members
    return hint == metric_key


def token_covered(
    token_val: float,
    token_unit: str,
    covered_refs: list[CoveredValue],
    metric_hint: str | None = None,
) -> bool:
    for covered in covered_refs:
        if covered.unit != token_unit or abs(token_val - covered.value) > 1e-4:
            continue
        if (
            metric_hint is not None
            and covered.metric_key is not None
            and not hint_allows_metric(metric_hint, covered.metric_key)
        ):
            continue
        return True
    return False


def _classify_metric_match(
    text: str,
    match: re.Match[str],
    key: str,
    label: str,
    units: set[str],
) -> str | None:
    """Classify one numeric match as `'named'`, `'unit'`, or `None` (not owned by `key`)."""
    prefix = re.split(r"[，,、；;。！？\n\d]", text[: match.start()])[-1][-24:]
    names = list(_METRIC_NAME_RE.finditer(prefix))
    owner = _METRIC_NAMES[names[-1][0].lower()] if names else None
    if owner and owner != key:
        return None
    if owner == key or label in prefix or key.lower() in prefix.lower():
        return "named"
    suffix = text[match.end() :].lstrip()
    if any(re.match(re.escape(u) + r"(?![a-zA-Z/])", suffix) for u in units):
        return "unit"
    return None


def metric_span(text: str, ref: MetricReference, fact: ResolvedFact) -> tuple[int, int] | None:
    """Prefer a unique local metric name, then a unique adjacent unit."""
    named: list[tuple[int, int]] = []
    by_unit: list[tuple[int, int]] = []
    key = ref.metric_key.strip()
    label = fact.label.partition("(")[0]
    units = {u for u in (ref.unit.strip(), fact.expected_unit) if u}
    for match in _NUMBER_RE.finditer(text):
        if float(match[0]) != ref.value:
            continue
        bucket = _classify_metric_match(text, match, key, label, units)
        if bucket == "named":
            named.append(match.span())
        elif bucket == "unit":
            by_unit.append(match.span())
    candidates = named or by_unit
    return candidates[0] if len(candidates) == 1 else None


def replace_numeric_in_text(
    text: str,
    ref: MetricReference,
    fact: ResolvedFact,
) -> tuple[str, bool]:
    span = metric_span(text, ref, fact)
    if span is None:
        return text, False
    start, end = span
    updated = text[:start] + f"{fact.expected_value:.{fact.precision}f}" + text[end:]
    return updated, updated != text


def replace_unit_in_text(text: str, ref: MetricReference, fact: ResolvedFact) -> tuple[str, bool]:
    span = metric_span(text, ref, fact)
    old = ref.unit.strip()
    if span is None or not old:
        return text, False
    end = span[1]
    unit = re.match(r"\s*(" + re.escape(old) + r")(?![a-zA-Z/])", text[end:])
    if not unit:
        return text, False
    updated = text[: end + unit.start(1)] + fact.expected_unit + text[end + unit.end() :]
    return updated, updated != text


def align_window(text: str, old: str, expected: str) -> str | None:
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


def has_substantive_text(text: str) -> bool:
    """Reject blank / punctuation-only / markdown-decoration-only statements."""
    return bool(_NON_SUBSTANTIVE_RE.sub("", text))


def is_valid_window_format(value: str) -> bool:
    """A metadata window must be a whole-hour token (e.g. 48h / 12 小时)."""
    return re.fullmatch(r"\d+(?:\.\d+)?\s*" + _HOURS, value.strip(), re.I) is not None


def monitoring_window_mentions(text: str) -> list[tuple[float, str]]:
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


def find_conflicting_monitoring_windows(text: str, expected_hours: int) -> list[str]:
    conflicts: list[str] = []
    for hours, snippet in monitoring_window_mentions(text):
        if abs(hours - float(expected_hours)) > 1e-6:
            conflicts.append(
                "正文监测时间窗「" + snippet + f"」与期望窗口 {expected_hours}h 不一致"
            )
    return conflicts


def _number_belongs_to_metric(
    text: str,
    start: int,
    end: int,
    expected_unit: str,
    metric_key: str | None,
) -> bool:
    """Ensure a numeric occurrence is not owned by a different unit or metric clause."""
    suffix = text[end:]
    unit_match = re.match(r"[\s*_`]*(" + _UNIT_PATTERN + r")(?![A-Za-z])", suffix, re.IGNORECASE)
    if unit_match is not None:
        matched_unit = canonicalize_unit(unit_match.group(1))
        if matched_unit != expected_unit:
            return False
        if matched_unit and matched_unit != "%":
            return True
    if metric_key is not None:
        clause_before = re.split(r"[，,、；;。！？\n]", text[:start])[-1]
        names = list(_METRIC_HINT_RE.finditer(clause_before))
        if names:
            owner = _METRIC_HINT_NAMES[names[-1].group(0).lower()]
            if not hint_allows_metric(owner, metric_key):
                return False
    return True


def stat_label_conflict(
    text: str,
    fact: ResolvedFact,
    declared_stat: str,
    *,
    metric_key: str | None = None,
) -> str | None:
    """Catch an explicit contradictory labelled stat word next to the numeric value."""
    if declared_stat not in {"latest", "mean", "min", "max"}:
        return None
    tolerance = max(1e-4, 0.5 * (10 ** (-fact.precision)))
    expected_unit = canonicalize_unit(fact.expected_unit)
    for number in re.finditer(r"[+-]?\d+(?:\.\d+)?", text):
        value = float(number.group(0))
        if abs(value - fact.expected_value) > tolerance:
            continue
        if not _number_belongs_to_metric(
            text, number.start(), number.end(), expected_unit, metric_key
        ):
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
            if abs(value - other_value) < abs(value - fact.expected_value) - 1e-9:
                continue
            return (
                f"{fact.label} 统计口径表述冲突：正文以「{label_stat}」标注数值 "
                f"{value}，但 ref.stat_type={declared_stat}（{fact.expected_value}）；"
                f"{label_stat}={other_value}"
            )
    return None


def written_unit_after_value(
    text: str,
    ref: MetricReference,
    fact: ResolvedFact,
) -> tuple[str, int, int] | None:
    """Return the written unit adjacent to the bound numeric span, if any."""
    span = metric_span(text, ref, fact)
    if span is None:
        return None
    suffix = text[span[1] :]
    match = re.match(r"[\s*_`]*(" + _UNIT_PATTERN + r")(?![A-Za-z])", suffix, re.IGNORECASE)
    if match is None:
        return None
    return match.group(1), span[1] + match.start(1), span[1] + match.end(1)


def _collect_verified_coverage(
    verified_claims: list[DraftClaim],
    gt: ClinicalGroundTruth,
) -> tuple[list[CoveredValue], list[str]]:
    coverage: list[CoveredValue] = []
    issues: list[str] = []
    for claim in verified_claims:
        for ref in claim.metric_refs:
            fact, error = resolve_metric_fact(ref, gt)
            if error is not None or fact is None:
                issues.append(error or f"未知指标键 '{ref.metric_key}'")
                continue
            canonical = canonicalize_unit(fact.expected_unit)
            key = ref.metric_key.strip()
            coverage.append(CoveredValue(fact.expected_value, canonical, key))
            coverage.append(
                CoveredValue(round(fact.expected_value, fact.precision), canonical, key)
            )
    return coverage, issues


def _check_body_second_pass(
    body: str,
    source: str,
    coverage: list[CoveredValue],
    expected_hours: int,
) -> list[str]:
    issues: list[str] = []
    if not has_substantive_text(body):
        issues.append(f"{source} 存在空白声明")
    if _WRONG_STABILITY_MULTIPLE_RE.search(body):
        issues.append(f"{source} 残留稳定性倍数误算 8640 倍")
    tokens = extract_clinical_numeric_tokens(body)
    for token in tokens:
        if not token_covered(token.value, token.unit, coverage, token.metric_hint):
            issues.append(f"{source} 残留未覆盖临床数值：{token.snippet}")
        if token.raw_unit is not None and token.raw_unit != token.unit:
            issues.append(f"{source} 残留未规范化单位：{token.raw_unit} (应为 {token.unit})")
    # A half-applied correction may leave an old decimal literal outside any token context.
    residual = prepare_clinical_text(body)
    for token in tokens:
        residual = mask_span(residual, token.start, token.end)
    for match in re.finditer(r"(?<![\d.])[+-]?\d+\.\d+(?![\d.])", residual):
        leftover = float(match.group(0))
        if any(abs(leftover - covered.value) <= 1e-4 for covered in coverage):
            continue
        after = residual[match.end() : match.end() + 6]
        if re.match(r"\s*(?:条|例|名|岁|型|级|期|个|周|月|年|天|小时|分钟|秒|项|次)", after):
            continue
        issues.append(f"{source} 残留未覆盖临床数值：{match.group(0)}")
    issues.extend(find_conflicting_monitoring_windows(body, expected_hours))
    return issues


def second_pass_l1_issues(
    verified_claims: list[DraftClaim],
    rendered_markdown: str,
    gt: ClinicalGroundTruth,
) -> list[str]:
    """Read-only L1 re-check of corrected claims and rendered claim bodies."""
    expected_hours = gt.intent.time_window_hours
    coverage, issues = _collect_verified_coverage(verified_claims, gt)

    for claim in verified_claims:
        issues.extend(
            _check_body_second_pass(claim.statement, "修正后 claims", coverage, expected_hours)
        )

    bullet_blocks = [
        block.strip() for block in rendered_markdown.split("\n\n") if block.strip().startswith("- ")
    ]
    if len(bullet_blocks) != len(verified_claims):
        issues.append("最终渲染正文的论断主体数量与已验证 claims 不一致")
    for block in bullet_blocks:
        issues.extend(
            _check_body_second_pass(block[2:].strip(), "最终渲染正文", coverage, expected_hours)
        )

    return list(dict.fromkeys(issues))


def _telemetry_autobind_refs(
    gt: ClinicalGroundTruth,
    hint: str,
    window: str,
) -> list[MetricReference]:
    refs: list[MetricReference] = []
    for key, spec in METRIC_REGISTRY.items():
        if not hint_allows_metric(hint, key):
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
            refs.append(
                MetricReference(
                    metric_key=key,
                    value=telemetry_value,
                    unit=spec.unit,
                    time_window=window,
                    stat_type=telemetry_stat,
                    data_source=gt.trend.latest_data_source,
                )
            )
    return refs


def _macro_autobind_refs(
    gt: ClinicalGroundTruth,
    hint: str,
    window: str,
) -> list[MetricReference]:
    lo_hi = gt.healing.predicted_healing_range_days
    macro_specs: tuple[tuple[str, StatType, float | None, str], ...] = (
        ("initial_area_cm2", "value", gt.healing.initial_area_cm2, "cm²"),
        ("latest_area_cm2", "latest", gt.healing.latest_area_cm2, "cm²"),
        ("area_change_pct", "delta", gt.healing.area_change_pct, "%"),
        ("measurement_count", "value", float(gt.healing.measurement_count), "次"),
        ("predicted_healing_days", "value", gt.healing.predicted_healing_days, "天"),
        ("predicted_healing_low_days", "range_low", lo_hi[0] if lo_hi else None, "天"),
        ("predicted_healing_high_days", "range_high", lo_hi[1] if lo_hi else None, "天"),
    )
    return [
        MetricReference(
            metric_key=macro_key,
            value=float(macro_value),
            unit=unit,
            time_window=window,
            stat_type=macro_stat,
            data_source=gt.healing.measurement_provenance,
        )
        for macro_key, macro_stat, macro_value, unit in macro_specs
        if macro_value is not None and hint_allows_metric(hint, macro_key)
    ]


def _kinetics_autobind_refs(
    gt: ClinicalGroundTruth,
    hint: str,
    window: str,
) -> list[MetricReference]:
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
    return [
        MetricReference(
            metric_key=kinetic_key,
            value=float(kinetic_value),
            unit="分" if kinetic_key == "risk_score" else "%",
            time_window=window,
            stat_type="latest",
            data_source=gt.trend.latest_data_source,
            model_version=gt.healing.model_version,
        )
        for kinetic_key, kinetic_value in kinetics.items()
        if kinetic_value is not None and hint_allows_metric(hint, kinetic_key)
    ]


def autobind_candidates(
    gt: ClinicalGroundTruth,
    hint: str,
) -> list[tuple[MetricReference, ResolvedFact]]:
    """All GroundTruth facts whose semantics and canonical unit allow this hint."""
    window = f"{gt.intent.time_window_hours}h"
    raw_refs = [
        *_telemetry_autobind_refs(gt, hint, window),
        *_macro_autobind_refs(gt, hint, window),
        *_kinetics_autobind_refs(gt, hint, window),
    ]
    out: list[tuple[MetricReference, ResolvedFact]] = []
    for ref in raw_refs:
        fact, error = resolve_metric_fact(ref, gt)
        if error is None and fact is not None:
            out.append((ref, fact))
    return out


def _build_initial_claim_coverage(
    claim: DraftClaim,
    gt: ClinicalGroundTruth,
) -> list[CoveredValue]:
    coverage: list[CoveredValue] = []
    for ref in claim.metric_refs:
        canon = canonicalize_unit(ref.unit) if ref.unit else ""
        if canon:
            coverage.append(CoveredValue(ref.value, canon, ref.metric_key))
        fact, error = resolve_metric_fact(ref, gt)
        if error is None and fact is not None:
            expected_unit = canonicalize_unit(fact.expected_unit)
            coverage.append(CoveredValue(fact.expected_value, expected_unit, ref.metric_key))
            coverage.append(
                CoveredValue(
                    round(fact.expected_value, fact.precision), expected_unit, ref.metric_key
                )
            )
    return coverage


def _find_unique_autobind_match(
    statement: str,
    token: ClinicalNumericToken,
    gt: ClinicalGroundTruth,
) -> tuple[MetricReference, ResolvedFact] | None:
    if not token.metric_hint:
        return None
    matches: list[tuple[MetricReference, ResolvedFact]] = []
    for candidate, fact in autobind_candidates(gt, token.metric_hint):
        if canonicalize_unit(fact.expected_unit) != token.unit:
            continue
        rounded = round(fact.expected_value, fact.precision)
        if abs(token.value - rounded) > 1e-9 and abs(token.value - fact.expected_value) > 1e-9:
            continue
        if (
            stat_label_conflict(
                statement,
                fact,
                candidate.stat_type,
                metric_key=candidate.metric_key,
            )
            is not None
        ):
            continue
        matches.append((candidate, fact))
    return matches[0] if len(matches) == 1 else None


def _ref_already_present(claim: DraftClaim, candidate: MetricReference) -> bool:
    return any(
        existing.metric_key == candidate.metric_key
        and existing.stat_type == candidate.stat_type
        and abs(existing.value - candidate.value) <= 1e-9
        for existing in claim.metric_refs
    )


def auto_bind_unregistered_claim_refs(claim: DraftClaim, gt: ClinicalGroundTruth) -> list[str]:
    """Strictly unique GroundTruth-only auto-binding for unregistered clinical numbers."""
    tokens = extract_clinical_numeric_tokens(claim.statement)
    if not tokens:
        return []
    coverage = _build_initial_claim_coverage(claim, gt)

    notes: list[str] = []
    for token in tokens:
        if token_covered(token.value, token.unit, coverage, token.metric_hint):
            continue
        matched = _find_unique_autobind_match(claim.statement, token, gt)
        if matched is None:
            continue
        candidate, fact = matched
        if _ref_already_present(claim, candidate):
            continue
        claim.metric_refs.append(candidate)
        expected_unit = canonicalize_unit(fact.expected_unit)
        coverage.append(CoveredValue(fact.expected_value, expected_unit, candidate.metric_key))
        coverage.append(
            CoveredValue(
                round(fact.expected_value, fact.precision),
                expected_unit,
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
    summary_coverage: list[CoveredValue] = field(default_factory=list)
    math_multiple_fixed: bool = False

    def _check_value(self, claim: DraftClaim, ref: MetricReference, fact: ResolvedFact) -> bool:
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

            updated, replaced = replace_numeric_in_text(claim.statement, ref, fact)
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
        self, claim: DraftClaim, ref: MetricReference, fact: ResolvedFact, orig_unit: str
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

        written = written_unit_after_value(claim.statement, ref, fact)
        written_is_alias = (
            written is not None
            and written[0] != expected_unit
            and canonicalize_unit(written[0]) == expected_unit
        )
        if orig_unit == expected_unit and not written_is_alias:
            return orig_unit
        if written is None or not (
            written[0] == orig_unit or canonicalize_unit(written[0]) == expected_unit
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
        self, claim: DraftClaim, ref: MetricReference, fact: ResolvedFact
    ) -> bool:
        expected_window = f"{self.expected_hours}h"
        old = (ref.time_window or "").strip()
        if not is_valid_window_format(old):
            self.fatal_errors.append(f"{fact.label} 时间窗无效：'{ref.time_window}'")
            return False
        if old == expected_window:
            return True
        window_text = align_window(claim.statement, old, expected_window)
        if window_text is None:
            self.fatal_errors.append(f"{fact.label} 旧时间窗未完全修正")
            return False
        changed = window_text != claim.statement
        claim.statement = window_text
        aligned_summary = align_window(self.summary_text, old, expected_window)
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
        claim_coverage: list[CoveredValue],
    ) -> None:
        """Only fully checked references can cover claim or summary tokens."""
        fact, resolve_err = resolve_metric_fact(ref, gt)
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
        stat_conflict = stat_label_conflict(
            claim.statement,
            fact,
            ref.stat_type,
            metric_key=ref.metric_key.strip(),
        )
        if stat_conflict is not None:
            self.fatal_errors.append(stat_conflict)
            return
        if fact.check_time_window and not self._align_ref_window(claim, ref, fact):
            return

        canon_expected_unit = canonicalize_unit(fact.expected_unit)
        canon_orig_unit = canonicalize_unit(summary_unit) if summary_unit else ""
        metric_key = ref.metric_key.strip()
        covered_entries = [
            CoveredValue(fact.expected_value, canon_expected_unit, metric_key),
            CoveredValue(
                round(fact.expected_value, fact.precision),
                canon_expected_unit,
                metric_key,
            ),
        ]
        claim_coverage.extend(covered_entries)
        # The draft summary still contains the original tokens.
        covered_entries.append(CoveredValue(orig_val, canon_expected_unit, metric_key))
        if canon_orig_unit:
            covered_entries.append(CoveredValue(orig_val, canon_orig_unit, metric_key))
            covered_entries.append(CoveredValue(fact.expected_value, canon_orig_unit, metric_key))
        self.summary_coverage.extend(covered_entries)

    def check_claim(self, claim: DraftClaim, gt: ClinicalGroundTruth) -> None:
        claim_covered_tokens: list[CoveredValue] = []

        # Safe pre-L1 auto-binding: only an unambiguous GroundTruth fact may fill a
        # missing MetricReference; the normal full L1 and second-pass checks still run.
        self.corrections.extend(auto_bind_unregistered_claim_refs(claim, gt))

        if not has_substantive_text(claim.statement):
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

        stmt_tokens = extract_clinical_numeric_tokens(claim.statement)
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
                if not token_covered(
                    token.value, token.unit, claim_covered_tokens, token.metric_hint
                )
            ]
            if unmatched_stmt:
                self.fatal_errors.append(
                    f"{claim.claim_type} 论断存在未在 metric_refs 登记的临床数值："
                    + "、".join(unmatched_stmt[:3])
                )
        self.fatal_errors.extend(
            find_conflicting_monitoring_windows(claim.statement, self.expected_hours)
        )

    def check_summary(self) -> None:
        # Check known math-multiple error in summary_md even if absent in claims
        if not self.math_multiple_fixed and _WRONG_STABILITY_MULTIPLE_RE.search(self.summary_text):
            self.fatal_errors.append("稳定性倍数误算未在结构化论断中定位，无法核实正文修正")
        self.fatal_errors.extend(
            find_conflicting_monitoring_windows(self.summary_text, self.expected_hours)
        )

        # Summary markdown numeric coverage gate: block smuggled undeclared clinical numbers
        if self.summary_text.strip():
            md_tokens = extract_clinical_numeric_tokens(self.summary_text)
            unmatched_md = [
                token.snippet
                for token in md_tokens
                if not token_covered(
                    token.value, token.unit, self.summary_coverage, token.metric_hint
                )
            ]
            if unmatched_md:
                self.fatal_errors.append(
                    "草稿正文 summary_md 包含未在已校验 claims.metric_refs 中登记的可验证临床数值："
                    + "、".join(dict.fromkeys(unmatched_md[:4]))
                )


def check_layer1_numeric(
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
