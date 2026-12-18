/**
 * Canonical 6-metric microenvironment registry (1:1 synced with `app/core/metrics.py`).
 * Strictly separated from green/amber/red alert semantics.
 */

export type MetricKey = "ph" | "ros" | "glucose" | "temp" | "humidity" | "conductivity";

export interface MetricSpec {
  key: MetricKey;
  label: string;
  shortLabel: string;
  unit: string;
  color: string;
  precision: number;
  normalMin: number;
  normalMax: number;
  warningLow?: number;
  warningHigh?: number;
  criticalLow?: number;
  criticalHigh?: number;
  axisGroup: MetricKey;
}

export const METRIC_REGISTRY: Record<MetricKey, MetricSpec> = {
  ph: {
    key: "ph",
    label: "创面 pH",
    shortLabel: "pH",
    unit: "pH",
    color: "#0EA5A4",
    precision: 2,
    normalMin: 6.5,
    normalMax: 7.0,
    warningLow: 6.0,
    warningHigh: 7.5,
    criticalLow: 5.5,
    criticalHigh: 8.0,
    axisGroup: "ph",
  },
  ros: {
    key: "ros",
    label: "活性氧 ROS",
    shortLabel: "ROS",
    unit: "μmol/L",
    color: "#6366F1",
    precision: 1,
    normalMin: 0,
    normalMax: 50,
    warningHigh: 150,
    criticalHigh: 350,
    axisGroup: "ros",
  },
  glucose: {
    key: "glucose",
    label: "局部葡萄糖",
    shortLabel: "葡萄糖",
    unit: "mmol/L",
    color: "#2563EB",
    precision: 2,
    normalMin: 4.0,
    normalMax: 7.8,
    warningHigh: 11.0,
    criticalHigh: 16.5,
    axisGroup: "glucose",
  },
  temp: {
    key: "temp",
    label: "创面温度",
    shortLabel: "温度",
    unit: "°C",
    color: "#EA580C",
    precision: 2,
    normalMin: 35.5,
    normalMax: 37.2,
    warningLow: 34.5,
    warningHigh: 37.8,
    criticalLow: 33.5,
    criticalHigh: 38.3,
    axisGroup: "temp",
  },
  humidity: {
    key: "humidity",
    label: "渗出液湿润度",
    shortLabel: "湿润度",
    unit: "%",
    color: "#0284C7",
    precision: 1,
    normalMin: 55,
    normalMax: 75,
    warningLow: 40,
    warningHigh: 85,
    criticalLow: 30,
    criticalHigh: 92,
    axisGroup: "humidity",
  },
  conductivity: {
    key: "conductivity",
    label: "渗出液电导率",
    shortLabel: "电导率",
    unit: "mS/cm",
    color: "#9333EA",
    precision: 2,
    normalMin: 3.0,
    normalMax: 8.5,
    warningHigh: 12.0,
    criticalHigh: 15.0,
    axisGroup: "conductivity",
  },
};

export const METRIC_KEYS: MetricKey[] = [
  "ph",
  "ros",
  "glucose",
  "temp",
  "humidity",
  "conductivity",
];

export function formatMetricValue(key: MetricKey, value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "--";
  }
  return value.toFixed(METRIC_REGISTRY[key].precision);
}
