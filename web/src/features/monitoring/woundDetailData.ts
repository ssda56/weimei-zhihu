/**
 * Pure data selection, session ordering, and ECharts option builders for WoundDetailView.
 * Kept free of React/DOM dependencies so every clinical invariant can be unit-tested directly.
 */

import type { EChartsOption } from "echarts";
import type { MonitoringSession, PatchRecord, SensorReading, WoundMeasurement } from "@/api/types";
import { METRIC_REGISTRY, type MetricKey } from "@/config/metrics";
import { formatDateOnly, formatShortTime } from "@/lib/formatters";

export type TimeWindow = "6h" | "24h" | "72h" | "all";
export type RailTab = "device" | "model" | "ai";
export type BottomTab = "history" | "measurements" | "events" | "reports";

type ReadingMetricFields = Pick<
  SensorReading,
  "phValue" | "rosUmol" | "glucoseMmol" | "tempC" | "humidityPct" | "conductivityMs"
>;

export const METRIC_FIELD_GETTER: Record<MetricKey, (r: ReadingMetricFields) => number | null> = {
  ph: (r) => r.phValue,
  ros: (r) => r.rosUmol,
  glucose: (r) => r.glucoseMmol,
  temp: (r) => r.tempC,
  humidity: (r) => r.humidityPct,
  conductivity: (r) => r.conductivityMs,
};

const TIME_WINDOW_COUNTS: Record<Exclude<TimeWindow, "all">, number> = {
  "6h": 14,
  "24h": 32,
  "72h": 48,
};

/** Sort sessions of one wound: ACTIVE first, then newest CLOSED sessions descending by id. */
export function sortWoundSessions(
  sessions: MonitoringSession[],
  woundId: number,
): MonitoringSession[] {
  return sessions
    .filter((s) => s.woundId === woundId)
    .sort((a, b) => (a.status === b.status ? b.id - a.id : a.status === "ACTIVE" ? -1 : 1));
}

/** Resolve active vs viewed session; without an active session, fall back to newest closed (read-only). */
export function resolveViewedSession(
  woundSessions: MonitoringSession[],
  selectedSessionId: number,
): {
  activeSession: MonitoringSession | undefined;
  viewedSession: MonitoringSession | undefined;
  isHistoricalSession: boolean;
} {
  const activeSession = woundSessions.find((s) => s.status === "ACTIVE");
  const viewedSession =
    woundSessions.find((s) => s.id === selectedSessionId) ?? activeSession ?? woundSessions[0];
  return {
    activeSession,
    viewedSession,
    isHistoricalSession: viewedSession?.status === "CLOSED",
  };
}

export function formatPatchLabel(session: MonitoringSession, patches: PatchRecord[]): string {
  return session.patchSn ?? patches.find((p) => p.id === session.patchId)?.patchSn ?? "贴片编号未登记";
}

/** Toggle a metric in the primary chart while keeping 1..2 active metrics (max 2 Y-axes). */
export function toggleActiveMetrics(prev: MetricKey[], key: MetricKey): MetricKey[] {
  if (prev.includes(key)) {
    if (prev.length === 1) return prev;
    return prev.filter((k) => k !== key);
  }
  if (prev.length >= 2) {
    return [prev[1], key];
  }
  return [...prev, key];
}

/** Slice readings to the selected window (preserving full list for "all"). */
export function sliceReadingsByWindow(
  readings: SensorReading[],
  timeWindow: TimeWindow,
): SensorReading[] {
  if (timeWindow === "all") return readings;
  return readings.slice(-TIME_WINDOW_COUNTS[timeWindow]);
}

/** Do not project a positive area from a zero-area measurement. */
export function canShowAreaForecast(
  forecastEligible: boolean,
  measurements: WoundMeasurement[],
): boolean {
  return (
    forecastEligible &&
    measurements.length >= 2 &&
    measurements[measurements.length - 1].areaCm2 > 0
  );
}

interface ThresholdMarkLine {
  yAxis: number;
  name: string;
  lineStyle: { color: string; type: "dashed" };
  label: {
    position: "insideStartTop" | "insideStartBottom";
    formatter: string;
    fontSize: number;
    color: string;
    backgroundColor: string;
    padding: [number, number];
    borderRadius: number;
  };
}

function buildMetricMarkLines(key: MetricKey): ThresholdMarkLine[] {
  const spec = METRIC_REGISTRY[key];
  const lines: ThresholdMarkLine[] = [];
  if (spec.warningHigh !== undefined) {
    lines.push({
      yAxis: spec.warningHigh,
      name: "预警上限",
      lineStyle: { color: "#D97706", type: "dashed" },
      label: {
        position: "insideStartBottom",
        formatter: "预警上限 {c}",
        fontSize: 10,
        color: "#B45309",
        backgroundColor: "rgba(255,255,255,0.92)",
        padding: [2, 4],
        borderRadius: 3,
      },
    });
  }
  if (spec.criticalHigh !== undefined) {
    lines.push({
      yAxis: spec.criticalHigh,
      name: "高危阈值",
      lineStyle: { color: "#DC2626", type: "dashed" },
      label: {
        position: "insideStartTop",
        formatter: "高危阈值 {c}",
        fontSize: 10,
        color: "#DC2626",
        backgroundColor: "rgba(255,255,255,0.92)",
        padding: [2, 4],
        borderRadius: 3,
      },
    });
  }
  return lines;
}

function buildSingleMetricAreaStyle(color: string) {
  return {
    color: {
      type: "linear" as const,
      x: 0,
      y: 0,
      x2: 0,
      y2: 1,
      colorStops: [
        { offset: 0, color: `${color}1F` },
        { offset: 1, color: `${color}03` },
      ],
    },
  };
}

/** Build primary multi-parameter ECharts option (following all 12 medical chart rules). */
export function buildPrimaryChartOption({
  readings,
  activeMetrics,
  smoothCurve,
}: {
  readings: SensorReading[];
  activeMetrics: MetricKey[];
  smoothCurve: boolean;
}): EChartsOption {
  const isSingle = activeMetrics.length === 1;
  const xLabels = readings.map((r) => formatShortTime(r.recordedAt));

  const yAxes = activeMetrics.map((key, idx) => {
    const spec = METRIC_REGISTRY[key];
    return {
      type: "value" as const,
      name: `${spec.shortLabel} (${spec.unit})`,
      position: idx === 0 ? ("left" as const) : ("right" as const),
      nameGap: 16,
      nameTextStyle: { color: "#4A655D", fontSize: 11 },
      axisLabel: { color: "#4A655D", fontSize: 11 },
      splitLine: {
        show: idx === 0,
        lineStyle: { color: "#E8F0EC", type: "dashed" as const },
      },
    };
  });

  const series = activeMetrics.map((key, idx) => {
    const spec = METRIC_REGISTRY[key];
    const data = readings.map((r) =>
      r.qualityStatus === "INVALID" ? null : METRIC_FIELD_GETTER[key](r),
    );
    const markLineData = idx === 0 ? buildMetricMarkLines(key) : [];

    return {
      name: `${spec.label} (${spec.unit})`,
      type: "line" as const,
      yAxisIndex: idx,
      smooth: smoothCurve,
      connectNulls: false,
      showSymbol: false,
      symbolSize: 6,
      itemStyle: { color: spec.color },
      lineStyle: { color: spec.color, width: 2.2 },
      areaStyle: isSingle ? buildSingleMetricAreaStyle(spec.color) : undefined,
      markLine:
        markLineData.length > 0
          ? {
              silent: true,
              symbol: "none",
              data: markLineData,
            }
          : undefined,
      data,
    };
  });

  return {
    tooltip: {
      trigger: "axis",
      backgroundColor: "rgba(255,255,255,0.96)",
      borderColor: "#E1ECE7",
      textStyle: { color: "#0F2922", fontSize: 12 },
    },
    legend: {
      top: 0,
      left: 0,
      itemWidth: 22,
      itemHeight: 10,
      itemGap: 18,
      textStyle: { color: "#4A655D", fontSize: 11 },
    },
    // Reserve a dedicated top band for legend above both axis names and inside-plot threshold tags.
    grid: { left: 56, right: activeMetrics.length > 1 ? 56 : 24, top: 68, bottom: 52 },
    xAxis: {
      type: "category",
      data: xLabels,
      axisLine: { lineStyle: { color: "#D6E5DF" } },
      axisLabel: { color: "#4A655D", fontSize: 11 },
    },
    yAxis: yAxes,
    dataZoom: [
      { type: "inside", start: 0, end: 100 },
      {
        type: "slider",
        height: 18,
        bottom: 8,
        borderColor: "#E1ECE7",
        fillerColor: "rgba(5,150,105,0.14)",
        handleStyle: { color: "#059669" },
      },
    ],
    series,
  };
}

/** Build longitudinal wound area + granulation chart option with optional dashed model forecast. */
export function buildMeasurementChartOption({
  measurements,
  hasForecast,
  initialAreaCm2,
  modelVersion,
}: {
  measurements: WoundMeasurement[];
  hasForecast: boolean;
  initialAreaCm2: number;
  modelVersion: string;
}): EChartsOption {
  const dates = measurements.map((m) => formatDateOnly(m.measuredAt));
  const areas = measurements.map((m) => m.areaCm2);
  const granulations = measurements.map((m) => m.granulationPct);

  const xDates = hasForecast ? [...dates, "推演 +7d", "推演 +14d"] : dates;
  const measuredSeriesData: (number | null)[] = hasForecast ? [...areas, null, null] : areas;
  const lastArea = areas[areas.length - 1] ?? initialAreaCm2;
  const forecastData: (number | null)[] = hasForecast
    ? [
        ...areas.slice(0, -1).map(() => null),
        lastArea,
        Number(Math.max(0.4, lastArea * 0.76).toFixed(2)),
        Number(Math.max(0.1, lastArea * 0.54).toFixed(2)),
      ]
    : [];

  return {
    tooltip: { trigger: "axis" },
    legend: { top: 0, textStyle: { fontSize: 11, color: "#4A655D" } },
    grid: { left: 52, right: 52, top: 38, bottom: 28 },
    xAxis: {
      type: "category",
      data: xDates,
      axisLabel: { color: "#4A655D", fontSize: 11 },
    },
    yAxis: [
      {
        type: "value",
        name: "面积 (cm²)",
        nameTextStyle: { fontSize: 11, color: "#4A655D" },
        axisLabel: { fontSize: 11, color: "#4A655D" },
        splitLine: { lineStyle: { color: "#E8F0EC", type: "dashed" } },
      },
      {
        type: "value",
        name: "肉芽 (%)",
        max: 100,
        nameTextStyle: { fontSize: 11, color: "#4A655D" },
        axisLabel: { fontSize: 11, color: "#4A655D" },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: "肉芽覆盖率 (%) [人工测量]",
        type: "bar",
        yAxisIndex: 1,
        barMaxWidth: 26,
        itemStyle: { color: "rgba(16, 185, 129, 0.25)", borderRadius: [6, 6, 0, 0] },
        data: hasForecast ? [...granulations, null, null] : granulations,
      },
      {
        name: "创面面积 (cm²) [人工测量]",
        type: "line",
        yAxisIndex: 0,
        smooth: false,
        connectNulls: false,
        symbolSize: 8,
        itemStyle: { color: "#0EA5A4" },
        lineStyle: { color: "#0EA5A4", width: 2.5 },
        data: measuredSeriesData,
      },
      ...(hasForecast
        ? [
            {
              name: `面积推演 (${modelVersion}) [模型推演]`,
              type: "line" as const,
              yAxisIndex: 0,
              smooth: false,
              connectNulls: false,
              itemStyle: { color: "#4F46E5" },
              lineStyle: { color: "#4F46E5", width: 2, type: "dashed" as const },
              data: forecastData,
            },
          ]
        : []),
    ],
  };
}
