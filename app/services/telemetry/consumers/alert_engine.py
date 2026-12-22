"""Consumer 1: Clinical threshold alert engine driven strictly by `METRIC_REGISTRY`."""

from datetime import timedelta

from sqlalchemy import and_, case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.metrics import METRIC_REGISTRY, MetricSpec
from app.models import Alert, MonitoringSession, SensorReading
from app.models.base import now_mysql_naive

logger = get_logger(__name__)

# Applied only after an episode is explicitly RESOLVED; unresolved episodes never repeat.
ALERT_COOLDOWN_SECONDS = 60
_SEVERITY_RANK: dict[str, int] = {"INFO": 0, "WARNING": 1, "CRITICAL": 2}
_UNRESOLVED_STATUSES = ("OPEN", "ACKNOWLEDGED")

METRIC_ATTR_MAP: dict[str, str] = {
    "ph": "ph_value",
    "ros": "ros_umol",
    "glucose": "glucose_mmol",
    "temp": "temp_c",
    "humidity": "humidity_pct",
    "conductivity": "conductivity_ms",
}

RECOMMENDATIONS: dict[str, str] = {
    "ph": "建议复核创面碱化/酸化趋势与分泌物性状，必要时结合临床评估是否启动清创或调整敷料方案。",
    "ros": "局部氧化应激升高，建议关注 ZFMs 双酶响应状态并结合体温、渗出液综合评估感染风险。",
    "glucose": "创面局部糖负荷偏高，建议同步复核全身血糖控制并警惕高糖引发的氧化应激。",
    "temp": "局部温差异常，建议医护现场排查局部红肿热痛或微循环灌注障碍。",
    "humidity": "创面渗出液湿润度超出理想窗口，建议评估敷料吸液饱和度及换药时机。",
    "conductivity": "渗出液电导率升高提示离子/炎性渗出增加，建议结合 pH 与 ROS 综合研判。",
}


def _check_metric_threshold(
    spec: MetricSpec,
    value: float,
) -> tuple[str, str] | None:
    """Return `(severity, threshold_desc)` if value crosses warning or critical bounds."""
    if spec.critical_high is not None and value >= spec.critical_high:
        return "CRITICAL", f"≥ {spec.critical_high} {spec.unit}"
    if spec.critical_low is not None and value <= spec.critical_low:
        return "CRITICAL", f"≤ {spec.critical_low} {spec.unit}"
    if spec.warning_high is not None and value >= spec.warning_high:
        return "WARNING", f"≥ {spec.warning_high} {spec.unit}"
    if spec.warning_low is not None and value <= spec.warning_low:
        return "WARNING", f"≤ {spec.warning_low} {spec.unit}"
    return None


async def evaluate_alerts(
    session: AsyncSession,
    reading: SensorReading,
    monitoring_session: MonitoringSession,
) -> list[Alert]:
    """Evaluate `METRIC_REGISTRY` thresholds on non-INVALID readings and persist `t_alert`."""
    if reading.quality_status == "INVALID":
        return []

    created_alerts: list[Alert] = []
    cooldown_cutoff = now_mysql_naive() - timedelta(seconds=ALERT_COOLDOWN_SECONDS)

    for key, spec in METRIC_REGISTRY.items():
        attr_name = METRIC_ATTR_MAP[key]
        value = float(getattr(reading, attr_name))
        breach = _check_metric_threshold(spec, value)
        if breach is None:
            continue

        severity, threshold_desc = breach
        current_rank = _SEVERITY_RANK.get(severity, 0)
        # Two-sided metrics (pH/temp/humidity) treat low and high breaches as distinct problems.
        direction_filter = (
            Alert.threshold_desc.like("≤%")
            if threshold_desc.startswith("≤")
            else Alert.threshold_desc.like("≥%")
        )
        # One clinical episode spans readings, acknowledgement and monitoring-session rotation.
        # Keep source streams isolated so simulator alarms can never suppress real clinical alarms.
        blocking_severity = await session.scalar(
            select(Alert.severity)
            .join(MonitoringSession, Alert.session_id == MonitoringSession.id)
            .join(SensorReading, Alert.reading_id == SensorReading.id)
            .where(
                MonitoringSession.wound_id == monitoring_session.wound_id,
                SensorReading.source_stream == reading.source_stream,
                Alert.alert_type == "THRESHOLD",
                Alert.metric_name == key,
                direction_filter,
                or_(
                    Alert.status.in_(_UNRESOLVED_STATUSES),
                    and_(
                        Alert.status == "RESOLVED",
                        func.coalesce(Alert.resolved_at, Alert.created_at) >= cooldown_cutoff,
                    ),
                ),
            )
            .order_by(
                desc(
                    case(
                        (Alert.severity == "CRITICAL", 2),
                        (Alert.severity == "WARNING", 1),
                        else_=0,
                    )
                ),
                desc(Alert.id),
            )
            # Only the highest-priority current/cooling episode is needed; never load history.
            .limit(1)
        )
        # Suppress repeats/de-escalation while unresolved, and repeats during resolved cooldown.
        # Only a strictly higher severity (e.g. WARNING -> CRITICAL) starts a new escalation alert.
        if (
            blocking_severity is not None
            and _SEVERITY_RANK.get(blocking_severity, 0) >= current_rank
        ):
            continue

        formatted_val = f"{value:.{spec.precision}f} {spec.unit}".strip()
        sev_label = "高危告警" if severity == "CRITICAL" else "阈值预警"
        alert = Alert(
            session_id=monitoring_session.id,
            reading_id=reading.id,
            alert_type="THRESHOLD",
            severity=severity,
            metric_name=key,
            metric_value=formatted_val,
            threshold_desc=threshold_desc,
            title=f"{spec.label}{sev_label} ({formatted_val})",
            recommendation=RECOMMENDATIONS.get(key, "建议医护结合临床表现复核。"),
            status="OPEN",
            created_at=reading.recorded_at,
        )
        session.add(alert)
        created_alerts.append(alert)

    if created_alerts:
        await session.flush()
        logger.info(
            "telemetry_alerts_triggered",
            session_id=monitoring_session.id,
            reading_id=reading.id,
            count=len(created_alerts),
        )
    return created_alerts
