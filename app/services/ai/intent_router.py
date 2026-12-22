"""Node 1: Structured Intent Router (OpenAI-compatible LLM with deterministic local fallback)."""

import json
import re
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import UserRole

logger = get_logger(__name__)


class IntentPlan(BaseModel):
    """Structured routing plan driving the 3-way parallel evidence gatherers."""

    time_window_hours: int = 48
    run_trend: bool = True
    run_healing: bool = True
    run_rag: bool = True
    rag_keywords: list[str] = Field(default_factory=list)
    recommended_charts: list[str] = Field(default_factory=list)
    question_focus: Literal["general", "infection", "healing", "patch_kinetics", "home_care"] = (
        "general"
    )
    requires_forecast: bool = False
    requested_tasks: list[str] = Field(default_factory=list)


ALL_CLINICAL_TASKS: tuple[str, ...] = (
    "microenv_interpretation",
    "infection_trend",
    "area_change",
    "healing_forecast",
    "lacs_release",
    "zfms_activity",
    "intervention_association",
    "literature_assist",
)


def _detect_requested_tasks(question: str, requires_forecast: bool) -> list[str]:
    """Deterministically identify one or more requested clinical analysis tasks."""
    q = question.lower()
    tasks: list[str] = []

    def add(*keys: str) -> None:
        for key in keys:
            if key not in tasks:
                tasks.append(key)

    if ("完整" in q or "全面" in q) and any(k in q for k in ("报告", "评估", "诊断")):
        add(*ALL_CLINICAL_TASKS)
    if any(k in q for k in ("微环境", "microenvironment", "拐点", "ph", "ph值")):
        add("microenv_interpretation")
    if any(k in q for k in ("感染", "infection", "mrsa", "耐药", "炎症", "红肿")):
        add("infection_trend", "microenv_interpretation")
    if any(k in q for k in ("面积", "area", "随访", "缩小", "愈合进展")):
        add("area_change")
    if requires_forecast or any(k in q for k in ("愈合周期", "愈合预测", "多久愈合", "几天能好")):
        add("healing_forecast")
    if any(k in q for k in ("lacs", "释药", "药物释放")):
        add("lacs_release", "zfms_activity")
    if any(k in q for k in ("zfms", "pod", "sod", "纳米酶", "双酶")):
        add("zfms_activity", "lacs_release")
    if any(k in q for k in ("干预", "换贴片", "换药", "护理事件", "时间关联", "事件关联")):
        add("intervention_association")
    if any(k in q for k in ("文献", "循证", "指南", "证据", "研究")):
        add("literature_assist")
    if "ros" in q or "活性氧" in q:
        add("microenv_interpretation")
    if not tasks:
        add("healing_forecast") if requires_forecast else add(
            "microenv_interpretation", "infection_trend"
        )
    return tasks


_HOURS_RE = re.compile(r"(\d{1,3})\s*(?:小时|h|hr|hours)", re.IGNORECASE)
_DAYS_RE = re.compile(r"(\d{1,2})\s*(?:天|日|d|days)", re.IGNORECASE)


def _rule_based_intent(
    question: str,
    wound_type: str,
    role: UserRole,
    explicit_hours: int | None = None,
) -> IntentPlan:
    q = question.strip()
    q_lower = q.lower()

    hours = explicit_hours or 48
    if explicit_hours is None:
        m_hr = _HOURS_RE.search(q)
        m_day = _DAYS_RE.search(q)
        if m_hr:
            hours = max(6, min(336, int(m_hr.group(1))))
        elif m_day:
            hours = max(24, min(720, int(m_day.group(1)) * 24))

    requires_forecast = any(
        kw in q_lower
        for kw in ("愈合周期", "多久愈合", "预测", "几天能好", "面积变化", "愈合预测", "forecast")
    )
    asks_infection = any(
        kw in q_lower
        for kw in ("感染", "mrsa", "耐药", "碱化", "ph", "ros", "氧化应激", "红肿", "渗出", "发热")
    )
    asks_kinetics = any(
        kw in q_lower for kw in ("lacs", "zfms", "释药", "纳米酶", "pod", "sod", "贴片", "双酶")
    )
    asks_home = any(kw in q_lower for kw in ("洗澡", "防水", "换药", "居家", "护理", "注意"))

    if role == UserRole.PATIENT or asks_home:
        focus: Literal["general", "infection", "healing", "patch_kinetics", "home_care"] = (
            "home_care" if role == UserRole.PATIENT else "general"
        )
    elif requires_forecast:
        focus = "healing"
    elif asks_infection:
        focus = "infection"
    elif asks_kinetics:
        focus = "patch_kinetics"
    else:
        focus = "general"

    keywords: list[str] = []
    if wound_type == "DIABETIC_FOOT":
        keywords.extend(["糖尿病足", "IWGDF"])
    elif wound_type == "POST_OP_SSI":
        keywords.extend(["术后切口", "SSI"])
    elif wound_type == "PRESSURE_ULCER":
        keywords.extend(["压疮", "渗出液"])
    elif wound_type == "DRUG_RESISTANT":
        keywords.extend(["MRSA", "耐药菌", "ZFMs"])

    if asks_kinetics or focus in {"general", "infection", "patch_kinetics"}:
        keywords.extend(["ZFMs", "LACS", "POD", "SOD"])
    if asks_infection:
        keywords.extend(["pH", "ROS", "感染"])
    if requires_forecast:
        keywords.extend(["愈合", "面积", "肉芽组织"])
    if asks_home:
        keywords.extend(["换药", "Parylene", "护理"])

    # Deduplicate preserving order
    dedup_kw = list(dict.fromkeys(keywords))[:6]

    charts: list[str] = ["microenv_trend"]
    if role == UserRole.DOCTOR:
        if asks_kinetics or asks_infection or focus == "general":
            charts.append("lacs_kinetics")
        if requires_forecast or focus in {"healing", "general"}:
            charts.append("area_healing")

    return IntentPlan(
        time_window_hours=hours,
        run_trend=True,
        run_healing=True,
        run_rag=True,
        rag_keywords=dedup_kw or [wound_type, "ZFMs", "LACS"],
        recommended_charts=charts,
        question_focus=focus,
        requires_forecast=requires_forecast,
        requested_tasks=_detect_requested_tasks(q, requires_forecast),
    )


async def route_intent(
    *,
    question: str,
    wound_type: str,
    role: UserRole,
    settings: Settings,
    explicit_hours: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> IntentPlan:
    """Parse user question into a structured IntentPlan via LLM or deterministic fallback."""
    fallback = _rule_based_intent(question, wound_type, role, explicit_hours)
    if not settings.ai_llm_enabled:
        return fallback

    system_prompt = (
        "You are the Intent Router for Weimei Zhihu clinical wound AI. "
        "Return ONLY valid JSON matching keys: time_window_hours (int 6..720), "
        "run_trend (bool), run_healing (bool), run_rag (bool), rag_keywords (list[str]), "
        "recommended_charts (list[str] from ['microenv_trend','lacs_kinetics','area_healing']), "
        "question_focus ('general'|'infection'|'healing'|'patch_kinetics'|'home_care'), "
        "requires_forecast (bool), requested_tasks (list[str] from ["
        "'microenv_interpretation','infection_trend','area_change','healing_forecast',"
        "'lacs_release','zfms_activity','intervention_association','literature_assist']). "
        "A compound question may request multiple tasks."
    )
    payload = {
        "model": settings.ai_model,
        "temperature": 0.0,
        "max_tokens": 250,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": f"role={role.value}; wound_type={wound_type}; question={question}",
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.ai_api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(
            timeout=min(10.0, settings.ai_timeout_seconds),
            transport=transport,
        ) as client:
            resp = await client.post(
                f"{settings.ai_base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            cleaned = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.MULTILINE).strip()
            parsed = IntentPlan.model_validate(json.loads(cleaned))
            if explicit_hours is not None:
                parsed.time_window_hours = explicit_hours
            if not parsed.requested_tasks:
                parsed.requested_tasks = fallback.requested_tasks
            elif set(fallback.requested_tasks) == set(ALL_CLINICAL_TASKS):
                # Explicit requests for a complete report must never lose a task just
                # because the routing model returned a shorter list.
                parsed.requested_tasks = list(
                    dict.fromkeys([*parsed.requested_tasks, *fallback.requested_tasks])
                )
            return parsed
    except Exception as exc:
        logger.warning("intent_router_fallback_to_rules", error=str(exc))
        return fallback
