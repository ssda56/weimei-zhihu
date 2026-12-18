"""Canonical 6-metric microenvironment registry (single source of truth for backend & API)."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """Metadata, units, fixed visualization color, precision, and clinical thresholds."""

    key: str
    label: str
    unit: str
    color: str
    precision: int
    normal_min: float
    normal_max: float
    warning_low: float | None
    warning_high: float | None
    critical_low: float | None
    critical_high: float | None
    axis_group: str


METRIC_REGISTRY: dict[str, MetricSpec] = {
    "ph": MetricSpec(
        key="ph",
        label="创面 pH",
        unit="pH",
        color="#0EA5A4",
        precision=2,
        normal_min=6.5,
        normal_max=7.0,
        warning_low=6.0,
        warning_high=7.5,
        critical_low=5.5,
        critical_high=8.0,
        axis_group="ph",
    ),
    "ros": MetricSpec(
        key="ros",
        label="活性氧 ROS",
        unit="μmol/L",
        color="#6366F1",
        precision=1,
        normal_min=0.0,
        normal_max=50.0,
        warning_low=None,
        warning_high=150.0,
        critical_low=None,
        critical_high=350.0,
        axis_group="ros",
    ),
    "glucose": MetricSpec(
        key="glucose",
        label="局部葡萄糖",
        unit="mmol/L",
        color="#2563EB",
        precision=2,
        normal_min=4.0,
        normal_max=7.8,
        warning_low=None,
        warning_high=11.0,
        critical_low=None,
        critical_high=16.5,
        axis_group="glucose",
    ),
    "temp": MetricSpec(
        key="temp",
        label="创面温度",
        unit="°C",
        color="#EA580C",
        precision=2,
        normal_min=35.5,
        normal_max=37.2,
        warning_low=34.5,
        warning_high=37.8,
        critical_low=33.5,
        critical_high=38.3,
        axis_group="temp",
    ),
    "humidity": MetricSpec(
        key="humidity",
        label="渗出液湿润度",
        unit="%",
        color="#0284C7",
        precision=1,
        normal_min=55.0,
        normal_max=75.0,
        warning_low=40.0,
        warning_high=85.0,
        critical_low=30.0,
        critical_high=92.0,
        axis_group="humidity",
    ),
    "conductivity": MetricSpec(
        key="conductivity",
        label="渗出液电导率",
        unit="mS/cm",
        color="#9333EA",
        precision=2,
        normal_min=3.0,
        normal_max=8.5,
        warning_low=None,
        warning_high=12.0,
        critical_low=None,
        critical_high=15.0,
        axis_group="conductivity",
    ),
}
