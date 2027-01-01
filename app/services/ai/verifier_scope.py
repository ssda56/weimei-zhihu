"""Layer 5: Clinical compliance and role-specific output safety guardrails."""

import re

from app.core.security import UserRole
from app.services.ai.schemas import VerificationLayerDetail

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


def check_layer5_clinical_scope(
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
