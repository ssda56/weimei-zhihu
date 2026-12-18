"""Node 8: Whitelisted ECharts Spec builder driven by `METRIC_REGISTRY` (`connectNulls: false`)."""

from typing import Any

from app.core.metrics import METRIC_REGISTRY
from app.services.ai.verifier import ClinicalGroundTruth

WHITELISTED_CHART_TYPES = frozenset({"microenv_trend", "lacs_kinetics", "area_healing"})


def _resolve_provenance(data_source: str) -> str:
    if data_source in {"HARDWARE_WIFI", "HARDWARE_BLE"}:
        return "LIVE_DEVICE"
    if data_source == "MANUAL":
        return "MANUAL_ENTRY"
    return "SIMULATED"


def build_whitelisted_charts(gt: ClinicalGroundTruth) -> list[dict[str, Any]]:
    """Build whitelisted ECharts specs with fixed metric colors and `connectNulls: false`."""
    charts: list[dict[str, Any]] = []
    requested = [c for c in gt.intent.recommended_charts if c in WHITELISTED_CHART_TYPES]
    if not requested:
        requested = ["microenv_trend"]

    if "microenv_trend" in requested and gt.trend.series_points:
        x_axis = [pt["recorded_at"] for pt in gt.trend.series_points]
        ph_spec = METRIC_REGISTRY["ph"]
        ros_spec = METRIC_REGISTRY["ros"]
        temp_spec = METRIC_REGISTRY["temp"]
        charts.append(
            {
                "id": f"microenv-trend-{gt.wound_id}",
                "chart_type": "microenv_trend",
                "title": f"{gt.wound_site} · 近 {gt.intent.time_window_hours}h 核心微环境趋势",
                "subtitle": "INVALID 质控异常点已置空断连 (connectNulls: false)",
                "provenance": _resolve_provenance(gt.trend.latest_data_source),
                "xAxis": x_axis,
                "yAxisLeftName": (
                    f"{ph_spec.label} ({ph_spec.unit}) / {temp_spec.label} ({temp_spec.unit})"
                ),
                "yAxisRightName": f"{ros_spec.label} ({ros_spec.unit})",
                "series": [
                    {
                        "name": ph_spec.label,
                        "metricKey": ph_spec.key,
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": ph_spec.color,
                        "unit": ph_spec.unit,
                        "yAxisIndex": 0,
                        "data": [pt["ph"] for pt in gt.trend.series_points],
                    },
                    {
                        "name": ros_spec.label,
                        "metricKey": ros_spec.key,
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": ros_spec.color,
                        "unit": ros_spec.unit,
                        "yAxisIndex": 1,
                        "data": [pt["ros"] for pt in gt.trend.series_points],
                    },
                    {
                        "name": temp_spec.label,
                        "metricKey": temp_spec.key,
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": temp_spec.color,
                        "unit": temp_spec.unit,
                        "yAxisIndex": 0,
                        "data": [pt["temp"] for pt in gt.trend.series_points],
                    },
                ],
            }
        )

    if "lacs_kinetics" in requested and gt.healing.kinetics_series:
        x_axis = [pt["assessed_at"] for pt in gt.healing.kinetics_series]
        charts.append(
            {
                "id": f"lacs-kinetics-{gt.wound_id}",
                "chart_type": "lacs_kinetics",
                "title": f"4% LACS 三响应释药与 ZFMs 双酶动力学 ({gt.healing.model_version})",
                "subtitle": "模型推演序列，非直接硬件测量值",
                "provenance": "MODEL_INFERENCE",
                "modelVersion": gt.healing.model_version,
                "xAxis": x_axis,
                "yAxisLeftName": "释药速率 / 酶活性 (%)",
                "series": [
                    {
                        "name": "LACS 释药速率",
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "dashed": True,
                        "color": "#059669",
                        "unit": "%",
                        "yAxisIndex": 0,
                        "data": [pt["lacs_release_rate_pct"] for pt in gt.healing.kinetics_series],
                    },
                    {
                        "name": "ZFMs POD 抗菌活性",
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": METRIC_REGISTRY["ros"].color,
                        "unit": "%",
                        "yAxisIndex": 0,
                        "data": [pt["zfms_pod_activity"] for pt in gt.healing.kinetics_series],
                    },
                    {
                        "name": "ZFMs SOD 清除活性",
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": METRIC_REGISTRY["ph"].color,
                        "unit": "%",
                        "yAxisIndex": 0,
                        "data": [pt["zfms_sod_activity"] for pt in gt.healing.kinetics_series],
                    },
                ],
            }
        )

    if "area_healing" in requested and gt.healing.measurement_series:
        x_axis = [pt["measured_at"] for pt in gt.healing.measurement_series]
        charts.append(
            {
                "id": f"area-healing-{gt.wound_id}",
                "chart_type": "area_healing",
                "title": f"{gt.wound_site} · 创面宏观面积随访变化",
                "subtitle": "仅基于医护实测随访记录，不套用固定缩短比例",
                "provenance": "MANUAL_ENTRY",
                "modelVersion": gt.healing.model_version,
                "xAxis": x_axis,
                "yAxisLeftName": "创面面积 (cm²)",
                "yAxisRightName": "肉芽覆盖率 (%)",
                "series": [
                    {
                        "name": "实测创面面积",
                        "type": "line",
                        "smooth": False,
                        "connectNulls": False,
                        "color": METRIC_REGISTRY["glucose"].color,
                        "unit": "cm²",
                        "yAxisIndex": 0,
                        "data": [pt["area_cm2"] for pt in gt.healing.measurement_series],
                    },
                    {
                        "name": "肉芽组织比例",
                        "type": "bar",
                        "connectNulls": False,
                        "color": "#10B981",
                        "unit": "%",
                        "yAxisIndex": 1,
                        "data": [pt["granulation_pct"] for pt in gt.healing.measurement_series],
                    },
                ],
            }
        )

    return charts
