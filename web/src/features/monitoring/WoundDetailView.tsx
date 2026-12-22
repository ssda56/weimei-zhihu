import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { buildWoundRoute, useRouteWoundContext, WoundSelectionPrompt } from "@/components/shared/WoundRoute";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { EChartsOption } from "echarts";
import {
  ArrowLeft,
  BatteryCharging,
  ClipboardPlus,
  Cpu,
  FileText,
  History,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  Ruler,
  Sparkles,
  Trash2,
} from "lucide-react";
import {
  limitedScopeLabel,
  type AiReport,
  type WoundRecord,
  type MonitoringSession,
  CARE_EVENT_LABELS,
  CHARGING_LABELS,
  EXUDATE_LEVEL_LABELS,
  VERIFICATION_META,
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
} from "@/api/types";
import { MODEL_VERSION } from "@/api/mockData";
import { deleteAiReportApi } from "@/api/service";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import type { ProvenanceKind } from "@/components/shared/DataProvenanceBadge";
import {
  downsamplePreserveExtrema,
  EChartCard,
} from "@/components/shared/EChartCard";
import type { LiteratureCitation } from "@/api/types";
import { CitationDrawer } from "@/features/ai/CitationDrawer";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button, Dialog, SegmentedTabs } from "@/components/ui/Primitives";
import {
  formatMetricValue,
  METRIC_KEYS,
  METRIC_REGISTRY,
  type MetricKey,
} from "@/config/metrics";
import {
  AddCareEventDialog,
  AddMeasurementDialog,
  ReplacePatchDialog,
} from "@/features/patients/WoundActionDialogs";
import {
  formatDateOnly,
  formatFullDateTime,
  formatShortTime,
  getMetricSeverity,
  resolveQualityBadge,
  resolveSourceProvenance,
} from "@/lib/formatters";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

type TimeWindow = "6h" | "24h" | "72h" | "all";
type RailTab = "device" | "model" | "ai";
type BottomTab = "history" | "measurements" | "events" | "reports";

const METRIC_FIELD_GETTER: Record<
  MetricKey,
  (r: {
    phValue: number | null;
    rosUmol: number | null;
    glucoseMmol: number | null;
    tempC: number | null;
    humidityPct: number | null;
    conductivityMs: number | null;
  }) => number | null
> = {
  ph: (r) => r.phValue,
  ros: (r) => r.rosUmol,
  glucose: (r) => r.glucoseMmol,
  temp: (r) => r.tempC,
  humidity: (r) => r.humidityPct,
  conductivity: (r) => r.conductivityMs,
};

// No source badge until the session has a reading: show an honest hint instead.
function ProvenanceOrHint({
  kind,
  hint,
  detail,
}: {
  kind: ProvenanceKind | null;
  hint: string | null;
  detail?: string;
}) {
  return kind ? (
    <DataProvenanceBadge kind={kind} detail={detail} />
  ) : hint ? (
    <span className="text-[11px] text-ink-secondary whitespace-nowrap">{hint}</span>
  ) : null;
}

export function WoundDetailView() {
  const { wound } = useRouteWoundContext();
  if (!wound) return <WoundSelectionPrompt />;
  return <WoundDetail key={wound.id} wound={wound} />;
}

function WoundDetail({ wound }: { wound: WoundRecord }) {
  const navigate = useNavigate();
  const patients = useTelemetryStore((s) => s.patients);
  const devices = useTelemetryStore((s) => s.devices);
  const patches = useTelemetryStore((s) => s.patches);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const measurementsByWound = useTelemetryStore((s) => s.measurementsByWound);
  const careEventsByWound = useTelemetryStore((s) => s.careEventsByWound);
  const aiReportsByWound = useTelemetryStore((s) => s.aiReportsByWound);
  const removeAiReport = useTelemetryStore((s) => s.removeAiReport);
  const liveTick = useTelemetryStore((s) => s.liveTick);

  const readingsBySession = useTelemetryStore((s) => s.readingsBySession);
  const kineticsBySession = useTelemetryStore((s) => s.kineticsBySession);
  const historyStatusBySession = useTelemetryStore((s) => s.historyStatusBySession);
  const sessionHistoryAvailable = useTelemetryStore((s) => s.sessionHistoryAvailable);
  const loadSessionHistory = useTelemetryStore((s) => s.loadSessionHistory);

  const patient = patients.find((p) => p.id === wound.patientId);

  // ACTIVE first, then the newest closed sessions.
  const woundSessions = useMemo(
    () =>
      sessions
        .filter((s) => s.woundId === wound.id)
        .sort((a, b) =>
          a.status === b.status ? b.id - a.id : a.status === "ACTIVE" ? -1 : 1,
        ),
    [sessions, wound.id],
  );
  const activeSession = woundSessions.find((s) => s.status === "ACTIVE");
  const [selectedSessionId, setSelectedSessionId] = useState<number>(
    activeSession?.id ?? woundSessions[0]?.id ?? 0,
  );

  useEffect(() => {
    if (activeSession) setSelectedSessionId(activeSession.id);
  }, [activeSession?.id]);

  // Without an active session, fall back to the newest closed one for read-only viewing.
  const viewedSession =
    woundSessions.find((s) => s.id === selectedSessionId) ?? activeSession ?? woundSessions[0];
  const isHistoricalSession = viewedSession?.status === "CLOSED";

  const device = devices.find((d) => d.id === activeSession?.deviceId);
  const patch = patches.find((p) => p.id === activeSession?.patchId);
  const patchLabel = (s: MonitoringSession) =>
    s.patchSn ?? patches.find((p) => p.id === s.patchId)?.patchSn ?? "贴片编号未登记";

  // The whole upper area is bound to the ACTIVE session and its authoritative readings only.
  const liveTelemetry = useMemo(
    () =>
      selectSessionTelemetry(
        readingsByWound[wound.id] ?? [],
        kineticsByWound[wound.id] ?? [],
        activeSession?.id,
      ),
    [readingsByWound, kineticsByWound, wound.id, activeSession?.id],
  );
  const allReadings = liveTelemetry.readings;
  const latestValid = liveTelemetry.latestReading;
  const latestKinetics = liveTelemetry.latestKinetics;
  const measurements = measurementsByWound[wound.id] ?? [];
  const careEvents = careEventsByWound[wound.id] ?? [];
  const aiReports = aiReportsByWound[wound.id] ?? [];
  const latestAiReport = aiReports[0];

  // A closed session is read-only and loaded on demand; it never feeds the live view above.
  const viewedTelemetry = useMemo(
    () =>
      isHistoricalSession
        ? selectSessionTelemetry(
            readingsBySession[viewedSession?.id ?? 0] ?? [],
            kineticsBySession[viewedSession?.id ?? 0] ?? [],
            viewedSession?.id,
          )
        : liveTelemetry,
    [
      isHistoricalSession,
      viewedSession?.id,
      readingsBySession,
      kineticsBySession,
      liveTelemetry,
    ],
  );
  const historyStatus = isHistoricalSession
    ? historyStatusBySession[viewedSession?.id ?? 0] ?? "loading"
    : undefined;

  useEffect(() => {
    if (viewedSession?.status === "CLOSED") {
      void loadSessionHistory(wound.id, viewedSession.id);
    }
  }, [wound.id, viewedSession?.id, viewedSession?.status, loadSessionHistory]);

  // Primary chart states
  const [activeMetrics, setActiveMetrics] = useState<MetricKey[]>(["ros", "ph"]);
  const [timeWindow, setTimeWindow] = useState<TimeWindow>("24h");
  const [smoothCurve, setSmoothCurve] = useState(false); // Default smooth: false per rule #5
  const [railTab, setRailTab] = useState<RailTab>("model");
  const [bottomTab, setBottomTab] = useState<BottomTab>("measurements");
  const [citation, setCitation] = useState<LiteratureCitation | null>(null);
  const [expandedReportId, setExpandedReportId] = useState<number | null>(
    latestAiReport?.id ?? null,
  );

  // Dialog states
  const [measureOpen, setMeasureOpen] = useState(false);
  const [eventOpen, setEventOpen] = useState(false);
  const [patchOpen, setPatchOpen] = useState(false);
  const [pendingReportDelete, setPendingReportDelete] = useState<AiReport | null>(null);
  const [deletingReport, setDeletingReport] = useState(false);
  const [reportDeleteError, setReportDeleteError] = useState<string | null>(null);
  const [reportNotice, setReportNotice] = useState<{
    tone: "success" | "warning";
    text: string;
  } | null>(null);
  const reportDeleteLock = useRef(false);

  const toggleMetric = (key: MetricKey) => {
    setActiveMetrics((prev) => {
      if (prev.includes(key)) {
        if (prev.length === 1) return prev; // Keep at least 1 active
        return prev.filter((k) => k !== key);
      }
      // Enforce max 2 Y-axes clarity: keep up to 2 different-unit metrics smoothly
      if (prev.length >= 2) {
        return [prev[1], key];
      }
      return [...prev, key];
    });
  };

  const handleOpenReportDelete = (report: AiReport) => {
    if (deletingReport) return;
    setReportDeleteError(null);
    setReportNotice(null);
    setPendingReportDelete(report);
  };

  const handleCancelReportDelete = () => {
    if (deletingReport) return;
    setPendingReportDelete(null);
    setReportDeleteError(null);
  };

  const handleConfirmReportDelete = async () => {
    const target = pendingReportDelete;
    if (!target || deletingReport || reportDeleteLock.current) return;
    const requestWoundId = wound.id;
    reportDeleteLock.current = true;
    setDeletingReport(true);
    setReportDeleteError(null);
    setReportNotice(null);
    const reconcileLocalDeletion = (warning?: string) => {
      removeAiReport(requestWoundId, target.id);
      const remaining = aiReports.filter((report) => report.id !== target.id);
      setExpandedReportId((current) =>
        current === target.id ? remaining[0]?.id ?? null : current,
      );
      if (expandedReportId === target.id) setCitation(null);
      setPendingReportDelete(null);
      setReportNotice({
        tone: warning ? "warning" : "success",
        text: warning ?? `已删除 AI 临床分析报告 #${target.id}。`,
      });
    };
    try {
      await deleteAiReportApi(requestWoundId, target.id);
      reconcileLocalDeletion();
    } catch (error) {
      if (
        error instanceof Error &&
        error.message.startsWith("API 404:") &&
        error.message.includes("AI report not found")
      ) {
        // Already deleted in another tab: reconcile the local list instead of keeping a ghost.
        reconcileLocalDeletion(`报告 #${target.id} 已不存在，已从当前列表移除。`);
      } else {
        setReportDeleteError("未能确认删除结果，请刷新 AI 报告列表核对后重试。");
      }
    } finally {
      reportDeleteLock.current = false;
      setDeletingReport(false);
    }
  };

  // Filter readings by time window + extrema-preserving downsampling
  const windowedReadings = useMemo(() => {
    const countMap: Record<TimeWindow, number> = {
      "6h": 14,
      "24h": 32,
      "72h": 48,
      all: allReadings.length,
    };
    const sliced = allReadings.slice(-countMap[timeWindow]);
    return downsamplePreserveExtrema(
      sliced,
      44,
      (r) => METRIC_FIELD_GETTER[activeMetrics[0]](r),
      (r) => r.qualityStatus !== "VALID",
    );
  }, [allReadings, timeWindow, activeMetrics]);

  // Build primary multi-parameter ECharts option (following ALL 12 medical rules)
  const primaryChartOption: EChartsOption = useMemo(() => {
    const isSingle = activeMetrics.length === 1;
    const xLabels = windowedReadings.map((r) => formatShortTime(r.recordedAt));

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
      const data = windowedReadings.map((r) =>
        r.qualityStatus === "INVALID" ? null : METRIC_FIELD_GETTER[key](r),
      );
      const markLineData: Array<{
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
      }> = [];
      if (spec.warningHigh !== undefined) {
        markLineData.push({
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
        markLineData.push({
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

      return {
        name: `${spec.label} (${spec.unit})`,
        type: "line" as const,
        yAxisIndex: idx,
        smooth: smoothCurve,
        connectNulls: false, // Rule #4: explicit break for missing/INVALID
        showSymbol: false,
        symbolSize: 6,
        itemStyle: { color: spec.color },
        lineStyle: { color: spec.color, width: 2.2 },
        // Rule #6: subtle gradient ONLY on single-metric curve; multi-metric pure polyline
        areaStyle: isSingle
          ? {
              color: {
                type: "linear" as const,
                x: 0,
                y: 0,
                x2: 0,
                y2: 1,
                colorStops: [
                  { offset: 0, color: `${spec.color}1F` }, // ~0.12 alpha
                  { offset: 1, color: `${spec.color}03` }, // ~0.01 alpha
                ],
              },
            }
          : undefined,
        markLine:
          idx === 0 && markLineData.length > 0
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
  }, [windowedReadings, activeMetrics, smoothCurve]);

  // Do not project a positive area from a zero-area measurement.
  const hasForecast = wound.forecastEligible && measurements.length >= 2
    && measurements[measurements.length - 1].areaCm2 > 0;
  const measurementChartOption: EChartsOption = useMemo(() => {
    const dates = measurements.map((m) => formatDateOnly(m.measuredAt));
    const areas = measurements.map((m) => m.areaCm2);
    const granulations = measurements.map((m) => m.granulationPct);

    const xDates = hasForecast ? [...dates, "推演 +7d", "推演 +14d"] : dates;
    const measuredSeriesData: (number | null)[] = hasForecast
      ? [...areas, null, null]
      : areas;
    const lastArea = areas[areas.length - 1] ?? wound.initialAreaCm2;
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
                name: `面积推演 (${MODEL_VERSION}) [模型推演]`,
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
  }, [measurements, hasForecast, wound.initialAreaCm2]);

  const provenance = resolveSessionProvenance(latestValid, device);
  const readingHint = sessionReadingHint(activeSession, allReadings);

  return (
    <div className="space-y-4">
      <CitationDrawer citation={citation} onClose={() => setCitation(null)} />
      {/* Top Clinical Header Bar (MD+ style) */}
      <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-start gap-3 min-w-0">
          <button
            type="button"
            onClick={() => navigate("/clinician/monitor")}
            className="mt-0.5 p-1.5 rounded-xl bg-subtle border border-hairline text-ink-secondary hover:text-ink-primary"
            title="返回多患者监测"
          >
            <ArrowLeft className="w-4 h-4" />
          </button>
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-lg font-bold text-ink-primary">
                {patient?.name}
              </h1>
              <span className="text-xs text-ink-secondary">
                {patient?.gender} · {patient?.age}岁 · {patient?.ward} {patient?.bedNo}
              </span>
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-brand-soft text-brand border border-brand/20">
                {wound.woundCode} · {WOUND_TYPE_LABELS[wound.woundType]}
              </span>
              <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-subtle text-ink-primary border border-hairline">
                {WOUND_STAGE_LABELS[wound.currentStage]}
              </span>
              <ProvenanceOrHint kind={provenance} hint={readingHint} />
            </div>
            <p className="text-xs text-ink-secondary mt-1">
              创面部位：{wound.woundSite} · {activeSession ? "监测中" : "暂无监测会话"} · 主控板{" "}
              <span className="font-mono">{device?.deviceUid ?? "--"}</span> · 贴片{" "}
              <span className="font-mono">{patch?.patchSn || activeSession?.patchSn || "--"}</span>
            </p>
            <PatchLifecycleBadge snapshot={activeSession} shelfLifeHours={patch?.shelfLifeHours} detailed />
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <Button size="sm" variant="outline" onClick={() => setMeasureOpen(true)}>
            <Ruler className="w-3.5 h-3.5" />
            <span>录入创面测量</span>
          </Button>
          <Button size="sm" variant="outline" onClick={() => setEventOpen(true)}>
            <ClipboardPlus className="w-3.5 h-3.5" />
            <span>记录护理干预</span>
          </Button>
          <Button size="sm" variant="primary" onClick={() => setPatchOpen(true)}>
            <RefreshCw className="w-3.5 h-3.5" />
            <span>更换贴片</span>
          </Button>
        </div>
      </section>

      {/* Honest empty state: a freshly replaced patch has no reading yet. */}
      {readingHint ? (
        <div
          role="status"
          className="rounded-xl border border-hairline bg-subtle px-3 py-2 text-xs text-ink-secondary"
        >
          {readingHint}，下方指标暂显示 --。
        </div>
      ) : null}

      {/* Row 1: 5 Equal-Width Microenvironment KPI Cards */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
        {(["ph", "ros", "glucose", "temp"] as const).map((key) => {
          const spec = METRIC_REGISTRY[key];
          const val = latestValid ? METRIC_FIELD_GETTER[key](latestValid) : null;
          const qStatus = latestValid?.metricQuality[key];
          const qBadge = resolveQualityBadge(qStatus);
          const sev = getMetricSeverity(key, val);
          const hasValue = val !== null && val !== undefined && !Number.isNaN(val);

          return (
            <div
              key={key}
              onClick={() => toggleMetric(key)}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  toggleMetric(key);
                }
              }}
              className={cn(
                "rounded-2xl bg-surface border p-3.5 shadow-clinical cursor-pointer transition-all",
                activeMetrics.includes(key)
                  ? "border-brand ring-1 ring-brand/25"
                  : "border-hairline hover:border-brand/40",
              )}
            >
              <div className="flex items-center justify-between gap-1.5">
                <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                  <span
                    className="w-2.5 h-2.5 rounded-full"
                    style={{ backgroundColor: spec.color }}
                  />
                  <span className="font-medium">{spec.label}</span>
                </div>
                {qBadge ? (
                  <DataProvenanceBadge kind={qBadge} />
                ) : !hasValue ? (
                  <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded-full bg-slate-100 text-slate-500">
                    暂无
                  </span>
                ) : (
                  <span
                    className={cn(
                      "text-[10px] font-semibold px-1.5 py-0.5 rounded-full",
                      sev === "critical"
                        ? "bg-red-50 text-red-700"
                        : sev === "warning"
                          ? "bg-amber-50 text-amber-700"
                          : "bg-emerald-50 text-emerald-700",
                    )}
                  >
                    {sev === "critical" ? "高危" : sev === "warning" ? "预警" : "正常"}
                  </span>
                )}
              </div>
              <div className="mt-2 flex items-baseline gap-1.5">
                <span className="text-2xl font-bold text-ink-primary tabular-nums">
                  {formatMetricValue(key, val)}
                </span>
                <span className="text-xs text-ink-secondary">{spec.unit}</span>
              </div>
              <div className="text-[11px] text-ink-secondary mt-1 tabular-nums">
                参考：{spec.normalMin}–{spec.normalMax} {spec.unit}
              </div>
            </div>
          );
        })}

        {/* Column 5: Merged Humidity & Conductivity Card — STRICT independent units & independent DataProvenanceBadge! */}
        <div className="rounded-2xl bg-surface border border-hairline p-3.5 shadow-clinical flex flex-col justify-between gap-2">
          {/* Humidity Sub-row */}
          <div
            onClick={() => toggleMetric("humidity")}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                toggleMetric("humidity");
              }
            }}
            className={cn(
              "rounded-xl px-2.5 py-1.5 border cursor-pointer transition-colors",
              activeMetrics.includes("humidity")
                ? "bg-sky-50/70 border-sky-300"
                : "bg-subtle/50 border-hairline hover:border-sky-300",
            )}
          >
            <div className="flex items-center justify-between gap-1">
              <span className="inline-flex items-center gap-1 text-[11px] text-ink-secondary">
                <span
                  className="w-2 h-2 rounded-full"
                  style={{ backgroundColor: METRIC_REGISTRY.humidity.color }}
                />
                {METRIC_REGISTRY.humidity.shortLabel}
              </span>
              <ProvenanceOrHint
                kind={
                  resolveQualityBadge(latestValid?.metricQuality.humidity) ??
                  provenance
                }
                hint={readingHint}
              />
            </div>
            <div className="mt-0.5 flex items-baseline gap-1">
              <span className="text-lg font-bold text-ink-primary tabular-nums leading-tight">
                {formatMetricValue("humidity", latestValid?.humidityPct)}
              </span>
              <span className="text-[11px] text-ink-secondary">
                {METRIC_REGISTRY.humidity.unit}
              </span>
            </div>
          </div>

          {/* Conductivity Sub-row (completely independent unit & independent quality badge) */}
          <div
            onClick={() => toggleMetric("conductivity")}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                toggleMetric("conductivity");
              }
            }}
            className={cn(
              "rounded-xl px-2.5 py-1.5 border cursor-pointer transition-colors",
              activeMetrics.includes("conductivity")
                ? "bg-purple-50/70 border-purple-300"
                : "bg-subtle/50 border-hairline hover:border-purple-300",
            )}
          >
            <div className="flex items-center justify-between gap-1">
              <span className="inline-flex items-center gap-1 text-[11px] text-ink-secondary">
                <span
                  className="w-2 h-2 rounded-full"
                  style={{ backgroundColor: METRIC_REGISTRY.conductivity.color }}
                />
                {METRIC_REGISTRY.conductivity.shortLabel}
              </span>
              <ProvenanceOrHint
                kind={
                  resolveQualityBadge(latestValid?.metricQuality.conductivity) ??
                  provenance
                }
                hint={readingHint}
                detail={
                  latestValid?.metricQuality.conductivity === "SUSPECT"
                    ? latestValid.qualityFlags[0] ?? "IDE 接触阻抗偏高，电导率待核验"
                    : undefined
                }
              />
            </div>
            <div className="mt-0.5 flex items-baseline gap-1">
              <span className="text-lg font-bold text-ink-primary tabular-nums leading-tight">
                {formatMetricValue("conductivity", latestValid?.conductivityMs)}
              </span>
              <span className="text-[11px] text-ink-secondary">
                {METRIC_REGISTRY.conductivity.unit}
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* Row 2: Primary Chart First (Left 8 cols) + Right 3-State Tabbed Rail (Right 4 cols) */}
      <section className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-stretch">
        <div className="xl:col-span-8">
          <EChartCard
            title="五维微环境核心实时趋势图"
            subtitle="支持点击上方 KPI 卡或下方标签切换单/双轴指标 · 缺失或无效数据区间显式断开"
            option={primaryChartOption}
            height={340}
            provenance={provenance}
            provenanceHint={readingHint}
            sessionKey={activeSession?.id ?? 0}
            qualityBadge={resolveQualityBadge(latestValid?.qualityStatus)}
            qualityDetail={latestValid?.qualityFlags.join("；")}
            exportUnits={activeMetrics
              .map((k) => `${METRIC_REGISTRY[k].shortLabel}(${METRIC_REGISTRY[k].unit})`)
              .join(", ")}
            connectGroup={`wound-detail-${wound.id}`}
            smooth={smoothCurve}
            onSmoothChange={setSmoothCurve}
            liveTick={liveTick}
            careEvents={careEvents}
            headerExtra={
              <div className="flex items-center gap-1 bg-subtle p-0.5 rounded-lg border border-hairline">
                {(["6h", "24h", "72h", "all"] as const).map((w) => (
                  <button
                    key={w}
                    type="button"
                    onClick={() => setTimeWindow(w)}
                    className={cn(
                      "px-2 py-0.5 rounded-md text-[11px] font-medium transition-colors",
                      timeWindow === w
                        ? "bg-surface text-brand shadow-sm"
                        : "text-ink-secondary hover:text-ink-primary",
                    )}
                  >
                    {w === "all" ? "本会话全部" : w}
                  </button>
                ))}
              </div>
            }
          />
          <div className="mt-2 flex flex-wrap items-center gap-1.5 px-1">
            <span className="text-[11px] text-ink-secondary mr-1">叠加指标（最多双 Y 轴）：</span>
            {METRIC_KEYS.map((k) => {
              const spec = METRIC_REGISTRY[k];
              const active = activeMetrics.includes(k);
              return (
                <button
                  key={k}
                  type="button"
                  onClick={() => toggleMetric(k)}
                  className={cn(
                    "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition-colors",
                    active
                      ? "bg-surface text-ink-primary border-brand shadow-sm"
                      : "bg-subtle/70 text-ink-secondary border-hairline hover:text-ink-primary",
                  )}
                >
                  <span
                    className="w-2 h-2 rounded-full"
                    style={{ backgroundColor: spec.color }}
                  />
                  <span>{spec.shortLabel}</span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right 4 Columns: Device | Model | AI 3-Tab Rail */}
        <aside className="xl:col-span-4 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 flex flex-col">
          <div className="flex items-center justify-between mb-3">
            <SegmentedTabs<RailTab>
              layoutGroup="wound-right-rail"
              size="sm"
              value={railTab}
              onChange={setRailTab}
              items={[
                { value: "device", label: "设备", icon: <Cpu className="w-3.5 h-3.5" /> },
                { value: "model", label: "模型", icon: <Layers className="w-3.5 h-3.5" /> },
                { value: "ai", label: "AI", icon: <Sparkles className="w-3.5 h-3.5" /> },
              ]}
            />
          </div>

          {railTab === "device" ? (
            <div className="space-y-3 text-xs flex-1">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-ink-primary">硬件与耗材状态</span>
                <DataProvenanceBadge kind={device?.isOnline ? "LIVE_DEVICE" : "DEVICE_OFFLINE"} />
              </div>

              <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
                <div className="flex justify-between">
                  <span className="text-ink-secondary">主控板 UID</span>
                  <span className="font-mono font-semibold">{device?.deviceUid}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-ink-secondary">固件 / 通信</span>
                  <span className="font-mono">
                    {device?.firmwareVersion} · {device?.commMode === "BLE_5_0" ? "蓝牙" : device ? "无线网络" : "--"}
                  </span>
                </div>
                <div className="flex justify-between items-center">
                  <span className="text-ink-secondary">MAX17048 电量</span>
                  <span className="font-semibold tabular-nums inline-flex items-center gap-1">
                    <BatteryCharging className="w-3.5 h-3.5 text-brand" />
                    {device?.batteryPct}% ({device?.batteryMv} mV)
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-ink-secondary">TP4056 充电状态</span>
                  <span className="font-mono">{device ? CHARGING_LABELS[device.chargingState] : "--"}</span>
                </div>
              </div>

              <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
                <div className="font-semibold text-ink-primary">一次性智能贴片</div>
                <div className="flex justify-between">
                  <span className="text-ink-secondary">序列号 / 批次</span>
                  <span className="font-mono">{patch?.patchSn ?? "--"} / {patch?.batchNo ?? "--"}</span>
                </div>
                <PatchLifecycleBadge snapshot={activeSession} shelfLifeHours={patch?.shelfLifeHours} detailed />
              </div>

              <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
                <div className="font-semibold text-ink-primary">
                  双 TMUX1108 四路电极接触自检
                </div>
                <div className="grid grid-cols-2 gap-2">
                  {(
                    [
                      ["葡萄糖 WE_G", device?.muxChannelHealth.glucose],
                      ["ROS WE_R", device?.muxChannelHealth.ros],
                      ["pH OPA377", device?.muxChannelHealth.ph],
                      ["IDE 叉指电极", device?.muxChannelHealth.ide],
                    ] as const
                  ).map(([label, st]) => (
                    <div
                      key={label}
                      className="rounded-lg bg-surface border border-hairline px-2.5 py-1.5 flex items-center justify-between"
                    >
                      <span className="text-[11px] text-ink-secondary">{label}</span>
                      <span
                        className={cn(
                          "text-[10px] font-semibold",
                          st === "OK" ? "text-emerald-600" : "text-amber-600",
                        )}
                      >
                        {st === "OK" ? "正常" : "高阻待核验"}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : null}

          {railTab === "model" ? (
            <div className="space-y-3.5 text-xs flex-1">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-ink-primary">LACS / ZFMs 动力学推演</span>
                <DataProvenanceBadge
                  kind="MODEL_INFERENCE"
                  detail={latestKinetics?.modelVersion}
                />
              </div>

              {/* Risk Score */}
              <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5">
                <div className="flex items-center justify-between">
                  <span className="text-ink-secondary">综合感染风险评分</span>
                  <span className="text-xl font-bold text-ink-primary tabular-nums">
                    {latestKinetics?.riskScore ?? "--"}
                    <span className="text-xs font-normal text-ink-secondary"> / 100</span>
                  </span>
                </div>
                <div className="w-full h-2.5 rounded-full bg-surface border border-hairline mt-2 overflow-hidden">
                  <div
                    className={cn(
                      "h-full rounded-full transition-all",
                      (latestKinetics?.riskScore ?? 0) >= 70
                        ? "bg-red-500"
                        : (latestKinetics?.riskScore ?? 0) >= 45
                          ? "bg-amber-500"
                          : "bg-emerald-500",
                    )}
                    style={{ width: `${latestKinetics?.riskScore ?? 0}%` }}
                  />
                </div>
              </div>

              {/* LACS Release */}
              <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-ink-primary">
                    4% LACS 24h 实时推演释药率
                  </span>
                  <span className="text-base font-bold text-indigo-700 tabular-nums">
                    {latestKinetics?.lacsReleaseRatePct.toFixed(1) ?? "--"}%
                  </span>
                </div>
                <div className="flex items-center justify-between text-[11px] text-ink-secondary">
                  <span>会话累计释药估算</span>
                  <span className="font-semibold text-ink-primary tabular-nums">
                    {activeSession?.cumulativeLacsReleasePct.toFixed(1) ?? "--"}%
                  </span>
                </div>
                <p className="text-[11px] text-ink-secondary leading-relaxed">
                  基于 pH/ROS/高糖三因子耦合模型推演（生理基准 25%–28%，强刺激最高 86.3%）。
                </p>
              </div>

              {/* ZFMs POD vs SOD Dual-Enzyme Balance */}
              <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5 space-y-2.5">
                <div className="font-medium text-ink-primary">ZFMs 双酶活性平衡 (POD vs SOD)</div>
                <div className="space-y-1.5">
                  <div className="flex justify-between text-[11px]">
                    <span className="text-amber-700 font-medium">POD 类过氧化物酶（产 ·OH 抗菌）</span>
                    <span className="font-semibold tabular-nums">
                      {latestKinetics?.zfmsPodActivity.toFixed(1) ?? "--"}%
                    </span>
                  </div>
                  <div className="w-full h-2 rounded-full bg-surface overflow-hidden">
                    <div
                      className="h-full bg-amber-500 rounded-full"
                      style={{ width: `${latestKinetics?.zfmsPodActivity ?? 0}%` }}
                    />
                  </div>
                </div>
                <div className="space-y-1.5">
                  <div className="flex justify-between text-[11px]">
                    <span className="text-emerald-700 font-medium">SOD 类超氧化物歧化酶（清除 ROS 促愈）</span>
                    <span className="font-semibold tabular-nums">
                      {latestKinetics?.zfmsSodActivity.toFixed(1) ?? "--"}%
                    </span>
                  </div>
                  <div className="w-full h-2 rounded-full bg-surface overflow-hidden">
                    <div
                      className="h-full bg-emerald-500 rounded-full"
                      style={{ width: `${latestKinetics?.zfmsSodActivity ?? 0}%` }}
                    />
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {railTab === "ai" ? (
            <div className="space-y-3 text-xs flex-1 flex flex-col justify-between">
              <div className="space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-ink-primary">最新已校验 AI 摘要</span>
                  {latestAiReport ? (
                    <span
                      className={cn(
                        "px-2 py-0.5 rounded-full text-[10px] font-semibold border",
                        VERIFICATION_META[latestAiReport.verification.status].tone === "emerald" &&
                          "bg-emerald-50 text-emerald-700 border-emerald-200",
                        VERIFICATION_META[latestAiReport.verification.status].tone === "amber" &&
                          "bg-amber-50 text-amber-700 border-amber-200",
                        VERIFICATION_META[latestAiReport.verification.status].tone === "red" &&
                          "bg-red-50 text-red-700 border-red-200",
                      )}
                    >
                      {VERIFICATION_META[latestAiReport.verification.status].shortLabel}
                    </span>
                  ) : null}
                </div>
                {latestAiReport ? (
                  <div className="rounded-xl bg-subtle/60 border border-hairline p-3 max-h-60 overflow-y-auto">
                    <SafeMarkdown
                      content={latestAiReport.summaryMd}
                      citations={latestAiReport.citations}
                      onCitationClick={setCitation}
                    />
                  </div>
                ) : (
                  <p className="text-ink-secondary">暂无持久化报告。</p>
                )}
              </div>

              <Button
                size="sm"
                variant="primary"
                className="w-full"
                onClick={() => navigate(buildWoundRoute("/clinician/ai", wound.id))}
              >
                <Sparkles className="w-3.5 h-3.5" />
                <span>进入完整 AI 分析中心</span>
              </Button>
            </div>
          ) : null}
        </aside>
      </section>

      {/* Row 3: Bottom 4-Tab On-Demand Detail Area (No Clutter) */}
      <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <SegmentedTabs<BottomTab>
            layoutGroup="wound-bottom-tabs"
            value={bottomTab}
            onChange={setBottomTab}
            items={[
              { value: "history", label: "监测历史", icon: <History className="w-3.5 h-3.5" /> },
              {
                value: "measurements",
                label: "创面测量",
                icon: <Ruler className="w-3.5 h-3.5" />,
                badge: measurements.length,
              },
              {
                value: "events",
                label: "护理事件",
                icon: <ClipboardPlus className="w-3.5 h-3.5" />,
                badge: careEvents.length,
              },
              {
                value: "reports",
                label: "AI 报告",
                icon: <FileText className="w-3.5 h-3.5" />,
                badge: aiReports.length,
              },
            ]}
          />

          {bottomTab === "history" ? (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-ink-secondary">监测会话：</span>
              <select
                value={viewedSession?.id ?? 0}
                onChange={(e) => setSelectedSessionId(Number(e.target.value))}
                className="px-2.5 py-1 rounded-lg bg-subtle border border-hairline text-xs"
              >
                {woundSessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {patchLabel(s)} · {formatFullDateTime(s.startedAt)} →{" "}
                    {s.status === "ACTIVE"
                      ? "进行中"
                      : `${formatFullDateTime(s.endedAt ?? "")}（已结束）`}
                  </option>
                ))}
              </select>
              {!sessionHistoryAvailable ? (
                <span className="text-ink-secondary">
                  当前服务端未提供历史会话列表，仅显示进行中的会话。
                </span>
              ) : null}
            </div>
          ) : null}
        </div>

        {/* Tab 1: Monitoring History */}
        {bottomTab === "history" ? (
          <div className="space-y-3">
            {isHistoricalSession && viewedSession ? (
              <div
                role="status"
                className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2"
              >
                <div className="space-y-0.5">
                  <div className="font-semibold flex items-center gap-1.5">
                    <History className="w-3.5 h-3.5" />
                    历史已结束会话（只读）
                  </div>
                  <div className="tabular-nums">
                    贴片 {patchLabel(viewedSession)} · {formatFullDateTime(viewedSession.startedAt)} →{" "}
                    {formatFullDateTime(viewedSession.endedAt ?? "")} · 该会话累计释药估算{" "}
                    {viewedSession.cumulativeLacsReleasePct.toFixed(1)}%
                  </div>
                  <div className="text-[11px] text-amber-800">
                    下方为该会话的只读记录，上方实时指标仍属于当前贴片。
                  </div>
                </div>
                {activeSession ? (
                  <Button
                    size="xs"
                    variant="outline"
                    onClick={() => setSelectedSessionId(activeSession.id)}
                  >
                    返回当前实时会话
                  </Button>
                ) : null}
              </div>
            ) : null}
            {historyStatus === "loading" ? (
              <p role="status" className="flex items-center gap-2 text-xs text-ink-secondary">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-brand" />
                正在加载该历史会话的读数…
              </p>
            ) : historyStatus === "error" ? (
              <div role="alert" className="flex items-center justify-between gap-2 text-xs text-red-700">
                <span>该历史会话读数加载失败。</span>
                <Button
                  size="xs"
                  variant="outline"
                  onClick={() =>
                    viewedSession && void loadSessionHistory(wound.id, viewedSession.id, true)
                  }
                >
                  重试
                </Button>
              </div>
            ) : viewedTelemetry.readings.length === 0 ? (
              <p className="text-xs text-ink-secondary">该会话暂无权威读数记录。</p>
            ) : null}
            <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-subtle/80 border-b border-hairline text-[11px] text-ink-secondary">
                  <th className="py-2.5 px-3">时间 / Seq</th>
                  <th className="py-2.5 px-3">pH (mV OCP)</th>
                  <th className="py-2.5 px-3">ROS (nA DPV)</th>
                  <th className="py-2.5 px-3">葡萄糖 (nA)</th>
                  <th className="py-2.5 px-3">温度 (°C)</th>
                  <th className="py-2.5 px-3">湿润度 / 电导率 (Ω IDE)</th>
                  <th className="py-2.5 px-3">来源与质控</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {[...viewedTelemetry.readings]
                  .reverse()
                  .slice(0, 12)
                  .map((r) => (
                    <tr
                      key={r.id}
                      className={cn(
                        r.qualityStatus === "INVALID" && "opacity-55 bg-slate-50/70",
                      )}
                    >
                      <td className="py-2 px-3 font-mono tabular-nums">
                        <div>{formatFullDateTime(r.recordedAt)}</div>
                        <div className="text-[10px] text-ink-secondary">seq #{r.seqNo}</div>
                      </td>
                      <td className="py-2 px-3 tabular-nums">
                        <span className="font-semibold">
                          {formatMetricValue("ph", r.phValue)}
                        </span>
                        <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                          ({r.rawPhOcpMv} mV)
                        </span>
                      </td>
                      <td className="py-2 px-3 tabular-nums">
                        <span className="font-semibold">
                          {formatMetricValue("ros", r.rosUmol)}
                        </span>
                        <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                          ({r.rawRosDpvNa} nA)
                        </span>
                      </td>
                      <td className="py-2 px-3 tabular-nums">
                        <span className="font-semibold">
                          {formatMetricValue("glucose", r.glucoseMmol)}
                        </span>
                        <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                          ({r.rawGlucoseNa} nA)
                        </span>
                      </td>
                      <td className="py-2 px-3 font-semibold tabular-nums">
                        {formatMetricValue("temp", r.tempC)}
                      </td>
                      <td className="py-2 px-3 tabular-nums">
                        <span>{formatMetricValue("humidity", r.humidityPct)}%</span>
                        <span className="mx-1 text-ink-secondary">/</span>
                        <span>{formatMetricValue("conductivity", r.conductivityMs)} mS/cm</span>
                        <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                          ({r.rawIdeImpedanceOhm} Ω)
                        </span>
                      </td>
                      <td className="py-2 px-3">
                        <div className="flex items-center gap-1 flex-wrap">
                          <DataProvenanceBadge
                            kind={resolveSourceProvenance(r.dataSource, device, isHistoricalSession)}
                          />
                          {resolveQualityBadge(r.qualityStatus) ? (
                            <DataProvenanceBadge
                              kind={resolveQualityBadge(r.qualityStatus)!}
                              detail={r.qualityFlags.join("；")}
                            />
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          </div>
        ) : null}

        {/* Tab 2: Wound Measurements (Swift Medical) */}
        {bottomTab === "measurements" ? (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <div className="lg:col-span-7">
              <EChartCard
                title="创面面积与肉芽覆盖率纵向追踪"
                subtitle="遵循 BMJ 预测模型验证规范：动物/文献研究中的愈合周期缩短比例仅作科研参考，不作为个体患者固定对照线"
                option={measurementChartOption}
                height={260}
                provenance="MANUAL_ENTRY"
                modelVersion={hasForecast ? MODEL_VERSION : undefined}
                exportUnits="面积(cm²), 肉芽(%)"
              />
            </div>
            <div className="lg:col-span-5 space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-ink-primary">人工测量随访明细</span>
                <Button size="xs" variant="secondary" onClick={() => setMeasureOpen(true)}>
                  <Plus className="w-3 h-3" />
                  <span>补录测量</span>
                </Button>
              </div>
              <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                {[...measurements].reverse().map((m) => {
                  const deltaPct = (
                    ((m.areaCm2 - wound.initialAreaCm2) / wound.initialAreaCm2) *
                    100
                  ).toFixed(1);
                  return (
                    <div
                      key={m.id}
                      className="rounded-xl bg-subtle/60 border border-hairline p-3 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-ink-primary tabular-nums">
                          {formatDateOnly(m.measuredAt)} · 面积 {m.areaCm2} cm²
                          <span
                            className={cn(
                              "ml-1.5 text-[11px]",
                              Number(deltaPct) <= 0 ? "text-emerald-700" : "text-red-600",
                            )}
                          >
                            ({Number(deltaPct) > 0 ? `+${deltaPct}%` : `${deltaPct}%`} vs 基线)
                          </span>
                        </span>
                        <DataProvenanceBadge kind="MANUAL_ENTRY" />
                      </div>
                      <div className="text-[11px] text-ink-secondary tabular-nums">
                        深度 {m.depthMm} mm · 肉芽 {m.granulationPct}% · 渗出 {EXUDATE_LEVEL_LABELS[m.exudateLevel] ?? "未标注"} ·{" "}
                        {m.recordedByName}
                      </div>
                      <p className="text-[11px] text-ink-secondary">{m.notes}</p>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        ) : null}

        {/* Tab 3: Care Events */}
        {bottomTab === "events" ? (
          <div className="space-y-2.5">
            <div className="flex items-center justify-between text-xs">
              <span className="text-ink-secondary">
                共 {careEvents.length} 条干预与症状记录（仅记录客观时间先后关联）
              </span>
              <Button size="xs" variant="secondary" onClick={() => setEventOpen(true)}>
                <Plus className="w-3 h-3" />
                <span>新增护理事件</span>
              </Button>
            </div>
            <div className="space-y-2">
              {careEvents.map((ev) => (
                <div
                  key={ev.id}
                  className="rounded-xl bg-subtle/60 border border-hairline p-3 flex items-start justify-between gap-4 text-xs"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="px-2 py-0.5 rounded-full bg-surface border border-hairline text-[10px] font-semibold text-brand">
                        {CARE_EVENT_LABELS[ev.eventType]}
                      </span>
                      <span className="font-semibold text-ink-primary">{ev.title}</span>
                    </div>
                    <p className="text-ink-secondary mt-1">{ev.detail}</p>
                  </div>
                  <div className="text-right shrink-0 text-[11px] text-ink-secondary tabular-nums">
                    <div>{formatFullDateTime(ev.occurredAt)}</div>
                    <div>{ev.operatorName}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {/* Tab 4: Persisted AI Reports */}
        {bottomTab === "reports" ? (
          <div className="space-y-3">
            {reportNotice ? (
              <div
                role="status"
                className={cn(
                  "rounded-xl border px-3.5 py-2 text-xs font-medium",
                  reportNotice.tone === "success"
                    ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                    : "bg-amber-50 border-amber-200 text-amber-800",
                )}
              >
                {reportNotice.text}
              </div>
            ) : null}
            {aiReports.length === 0 ? (
              <p className="py-4 text-center text-xs text-ink-secondary">
                暂无已归档 AI 临床分析报告。
              </p>
            ) : null}
            {aiReports.map((rep) => {
              const expanded = expandedReportId === rep.id;
              const vMeta = VERIFICATION_META[rep.verification.status];
              return (
                <div
                  key={rep.id}
                  className="rounded-xl bg-subtle/50 border border-hairline p-3.5 space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs font-bold text-ink-primary">
                        AI 临床分析报告 #{rep.id}
                      </span>
                      <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-surface border border-hairline text-ink-primary">
                        {vMeta.label}
                      </span>
                      {rep.infectionRiskScore !== null ? (
                        <span
                          className={cn(
                            "px-2 py-0.5 rounded-full text-[11px] font-semibold tabular-nums border",
                            rep.infectionRiskScore >= 68
                              ? "bg-red-50 text-red-700 border-red-200"
                              : rep.infectionRiskScore >= 40
                                ? "bg-amber-50 text-amber-700 border-amber-200"
                                : "bg-emerald-50 text-emerald-700 border-emerald-200",
                          )}
                        >
                          风险评分 {rep.infectionRiskScore} 分
                        </span>
                      ) : (
                        <span
                          title={rep.riskScoreUnavailableReason ?? "暂无有效动力学评估"}
                          className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-600 border border-slate-200"
                        >
                          暂无风险评估（数据不足）
                        </span>
                      )}
                      <span className="text-[11px] text-ink-secondary font-mono">
                        {rep.modelUsed}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[11px] text-ink-secondary tabular-nums">
                        {formatFullDateTime(rep.createdAt)}
                      </span>
                      <Button
                        size="xs"
                        variant="outline"
                        onClick={() =>
                          setExpandedReportId(expanded ? null : rep.id)
                        }
                      >
                        {expanded ? "收起明细" : "展开完整报告与五层校验"}
                      </Button>
                      <Button
                        size="xs"
                        variant="outline"
                        className="border-red-200 text-red-600 hover:bg-red-50"
                        disabled={deletingReport}
                        onClick={() => handleOpenReportDelete(rep)}
                        aria-label={`删除 AI 临床分析报告 #${rep.id}`}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        <span>删除</span>
                      </Button>
                    </div>
                  </div>
                  {expanded ? (
                    <div className="pt-2 border-t border-hairline space-y-3">
                      <SafeMarkdown
                        content={rep.summaryMd}
                        citations={rep.citations}
                        onCitationClick={setCitation}
                      />
                      {rep.citations.filter(c => c.sourceRemoved || limitedScopeLabel(c.contentScope)).map(c => (
                        <button
                          key={c.id}
                          type="button"
                          className="block text-left rounded-lg bg-amber-50 text-amber-800 px-2 py-1 text-xs"
                          onClick={() => setCitation(c)}
                        >
                          [{c.id}] {[c.title, limitedScopeLabel(c.contentScope), c.sourceRemoved && "已移出"].filter(Boolean).join(" · ")}
                        </button>
                      ))}
                      <div className="grid grid-cols-1 sm:grid-cols-5 gap-2">
                        {rep.verification.layers.map((layer) => (
                          <div
                            key={layer.layer}
                            className="rounded-lg bg-surface border border-hairline p-2 text-[11px]"
                          >
                            <div className="font-semibold text-ink-primary">
                              L{layer.layer} · {layer.name}
                            </div>
                            <div
                              className={cn(
                                "text-[10px] font-semibold mt-0.5",
                                layer.passed ? "text-emerald-600" : "text-amber-600",
                              )}
                            >
                              {layer.statusLabel}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        ) : null}
      </section>

      {/* Clinical Action Dialogs */}
      <AddMeasurementDialog
        key={`measurement-${wound.id}`}
        open={measureOpen}
        onClose={() => setMeasureOpen(false)}
        woundId={wound.id}
      />
      <AddCareEventDialog
        key={`care-${wound.id}`}
        open={eventOpen}
        onClose={() => setEventOpen(false)}
        woundId={wound.id}
      />
      <ReplacePatchDialog
        open={patchOpen}
        onClose={() => setPatchOpen(false)}
        woundId={wound.id}
      />

      {pendingReportDelete ? (
        <Dialog
          open
          closeDisabled={deletingReport}
          onClose={handleCancelReportDelete}
          title="删除已归档 AI 报告？"
          description={`AI 临床分析报告 #${pendingReportDelete.id}`}
        >
          <div className="space-y-3 text-sm leading-relaxed">
            <p>
              将永久删除该份已归档报告
              <strong className="break-words">
                《{pendingReportDelete.summaryMd.split("\n")[0]?.replace(/[#*`]/g, "").trim() || `报告 #${pendingReportDelete.id}`}》。
              </strong>
            </p>
            <p className="rounded-xl p-3 bg-red-50 text-red-800">
              <strong>删除后无法恢复。</strong>仅删除这条已归档报告，不改动原始 AI 会话消息及其他报告。
            </p>
            {reportDeleteError ? (
              <p role="alert" className="rounded-xl p-3 bg-red-50 text-red-800">
                {reportDeleteError}
              </p>
            ) : null}
            <div className="flex justify-end gap-2">
              <Button
                variant="secondary"
                disabled={deletingReport}
                onClick={handleCancelReportDelete}
              >
                取消
              </Button>
              <Button
                variant="outline"
                className="border-red-200 text-red-600 hover:bg-red-50"
                disabled={deletingReport}
                onClick={() => void handleConfirmReportDelete()}
              >
                <Trash2 className="w-4 h-4" />
                {deletingReport ? "正在删除…" : "确认删除报告"}
              </Button>
            </div>
          </div>
        </Dialog>
      ) : null}
    </div>
  );
}
