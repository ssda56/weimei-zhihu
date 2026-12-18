import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { EChartsOption } from "echarts";
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  BatteryCharging,
  CheckCircle2,
  Cpu,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  Moon,
  Play,
  ShieldAlert,
  Sun,
} from "lucide-react";
import { buildAiDemoPayload, MODEL_VERSION } from "@/api/mockData";
import { streamAiAnalysis } from "@/api/service";
import {
  VERIFICATION_META,
  type AiPipelineStep,
  type VerificationStatus,
} from "@/api/types";
import { PatchLogoMark } from "@/components/brand/BrandMotifs";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { EChartCard } from "@/components/shared/EChartCard";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { SpotlightCard } from "@/components/shared/SpotlightCard";
import { Button } from "@/components/ui/Primitives";
import {
  formatMetricValue,
  METRIC_KEYS,
  METRIC_REGISTRY,
  type MetricKey,
} from "@/config/metrics";
import { AiEmbeddedChart } from "@/features/ai/AiEmbeddedChart";
import { PatchExplodedSvg } from "@/features/digital-twin/PatchExplodedSvg";
import {
  formatShortTime,
  resolveQualityBadge,
  resolveSourceProvenance,
} from "@/lib/formatters";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";
import { cn } from "@/lib/utils";

type StageTab = 1 | 2 | 3 | 4 | 5;

const STAGE_TABS: Array<{ id: StageTab; label: string }> = [
  { id: 1, label: "实时指标趋势" },
  { id: 2, label: "材料实验结果" },
  { id: 3, label: "监测数据对比" },
  { id: 4, label: "AI 分析结果" },
  { id: 5, label: "硬件信号链路" },
];

const METRIC_GETTERS: Record<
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

export function ShowcaseScreen() {
  const navigate = useNavigate();
  const showcaseTheme = useUiStore((s) => s.showcaseTheme);
  const toggleShowcaseTheme = useUiStore((s) => s.toggleShowcaseTheme);
  const selectedWoundId = useUiStore((s) => s.selectedWoundId);
  const setSelectedWoundId = useUiStore((s) => s.setSelectedWoundId);

  const patients = useTelemetryStore((s) => s.patients);
  const wounds = useTelemetryStore((s) => s.wounds);
  const devices = useTelemetryStore((s) => s.devices);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const alerts = useTelemetryStore((s) => s.alerts);
  const hexLogs = useTelemetryStore((s) => s.hexLogs);
  const autoStreamEnabled = useTelemetryStore((s) => s.autoStreamEnabled);
  const tickLiveTelemetry = useTelemetryStore((s) => s.tickLiveTelemetry);

  const wound = wounds.find((w) => w.id === selectedWoundId) ?? wounds[0];
  const patient = patients.find((p) => p.id === wound.patientId);
  const session = sessions.find(
    (s) => s.woundId === wound.id && s.status === "ACTIVE",
  );
  const device = devices.find((d) => d.id === session?.deviceId);
  const readings = readingsByWound[wound.id] ?? [];
  const latestValid = useMemo(
    () => [...readings].reverse().find((r) => r.qualityStatus !== "INVALID"),
    [readings],
  );
  const kinetics = kineticsByWound[wound.id] ?? [];
  const latestKinetics = kinetics[kinetics.length - 1];

  const [clock, setClock] = useState(() =>
    new Date().toLocaleTimeString("zh-CN", { hour12: false }),
  );
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [activeTab, setActiveTab] = useState<StageTab>(1);
  const [exploded, setExploded] = useState(true);

  // Dynamic 6-state AI execution (NEVER hardcoded PASSED!)
  const [aiRunning, setAiRunning] = useState(false);
  const [demoStatusMode, setDemoStatusMode] = useState<VerificationStatus | "auto">("auto");
  const [aiSteps, setAiSteps] = useState<AiPipelineStep[]>([
    { key: "intent", label: "意图理解", sublabel: "Intent Router", status: "done" },
    { key: "parallel_evidence", label: "三路证据分析", sublabel: "趋势 / 愈合 / RAG", status: "done" },
    { key: "aggregate", label: "证据汇总", sublabel: "GroundTruth JSON", status: "done" },
    { key: "verify", label: "一致性校验", sublabel: "5-Layer Verifier", status: "done" },
  ]);

  // Initial AI state derived dynamically from wound's actual sufficiency / quality
  const derivedInitialStatus: VerificationStatus = !wound.forecastEligible
    ? "insufficient_evidence"
    : latestValid?.qualityStatus === "SUSPECT"
      ? "partial"
      : "passed";

  const [aiPayload, setAiPayload] = useState(() =>
    buildAiDemoPayload(derivedInitialStatus, wound, latestValid, latestKinetics),
  );

  useEffect(() => {
    const nextStatus: VerificationStatus =
      demoStatusMode !== "auto"
        ? demoStatusMode
        : !wound.forecastEligible
          ? "insufficient_evidence"
          : latestValid?.qualityStatus === "SUSPECT"
            ? "partial"
            : "passed";
    setAiPayload(buildAiDemoPayload(nextStatus, wound, latestValid, latestKinetics));
  }, [wound.id]);

  // Live clock + 3s telemetry ticker
  useEffect(() => {
    const cId = window.setInterval(() => {
      setClock(new Date().toLocaleTimeString("zh-CN", { hour12: false }));
    }, 1000);
    return () => window.clearInterval(cId);
  }, []);

  useEffect(() => {
    if (!autoStreamEnabled) return;
    const tId = window.setInterval(() => {
      tickLiveTelemetry();
    }, 3000);
    return () => window.clearInterval(tId);
  }, [autoStreamEnabled, tickLiveTelemetry]);

  // Keyboard shortcuts 1-5 for bottom 5-Tab defense stage
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLSelectElement
      ) {
        return;
      }
      if (["1", "2", "3", "4", "5"].includes(e.key)) {
        setActiveTab(Number(e.key) as StageTab);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const onFs = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  const toggleFullscreen = async () => {
    try {
      if (!document.fullscreenElement) {
        await document.documentElement.requestFullscreen();
      } else {
        await document.exitFullscreen();
      }
    } catch {
      // ignore fullscreen denial in embedded browsers
    }
  };

  const triggerLiveAi = async () => {
    if (aiRunning) return;
    setAiRunning(true);
    let accContent = "";
    let latestVer = aiPayload.verification;
    let latestCharts = aiPayload.charts;
    let latestCites = aiPayload.citations;
    try {
      await streamAiAnalysis(
        {
          question: "国创赛路演现场触发综合微环境与愈合分析",
          wound,
          latestReading: latestValid,
          latestKinetics,
          forcedStatus: demoStatusMode === "auto" ? undefined : demoStatusMode,
        },
        {
          onStage: (steps) => {
            setAiSteps(
              steps.filter((s) =>
                ["intent", "parallel_evidence", "aggregate", "verify"].includes(s.key),
              ),
            );
          },
          onVerification: (v) => {
            latestVer = v;
            setAiPayload((prev) => ({ ...prev, verification: v }));
          },
          onChunk: (txt) => {
            accContent = txt;
            setAiPayload((prev) => ({ ...prev, content: accContent }));
          },
          onCharts: (charts) => {
            latestCharts = charts;
            setAiPayload((prev) => ({ ...prev, charts: latestCharts }));
          },
          onCitations: (citations) => {
            latestCites = citations;
            setAiPayload({
              content: accContent,
              verification: latestVer,
              charts: latestCharts,
              citations: latestCites,
            });
          },
          onDone: () => {},
        },
      );
    } finally {
      setAiRunning(false);
    }
  };

  const isDark = showcaseTheme === "roadshow-dark";
  const axisColor = isDark ? "#9CC7B8" : "#4A655D";
  const gridColor = isDark ? "rgba(52,211,153,0.14)" : "#E8F0EC";
  const provenance = resolveSourceProvenance(latestValid?.dataSource, device);

  // Tab 1: Live multi-parameter trend chart
  const tab1Option: EChartsOption = useMemo(() => {
    const slice = readings.slice(-28);
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: axisColor, fontSize: 11 } },
      grid: { left: 48, right: 48, top: 30, bottom: 22 },
      xAxis: {
        type: "category",
        data: slice.map((r) => formatShortTime(r.recordedAt)),
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: `ROS (${METRIC_REGISTRY.ros.unit})`,
          nameTextStyle: { color: axisColor, fontSize: 10 },
          axisLabel: { color: axisColor, fontSize: 10 },
          splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
        },
        {
          type: "value",
          name: "pH",
          min: 5.5,
          max: 8.8,
          nameTextStyle: { color: axisColor, fontSize: 10 },
          axisLabel: { color: axisColor, fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: `${METRIC_REGISTRY.ros.label} (${METRIC_REGISTRY.ros.unit})`,
          type: "line",
          yAxisIndex: 0,
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          itemStyle: { color: METRIC_REGISTRY.ros.color },
          lineStyle: { color: METRIC_REGISTRY.ros.color, width: 2.2 },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.rosUmol)),
        },
        {
          name: METRIC_REGISTRY.ph.label,
          type: "line",
          yAxisIndex: 1,
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          itemStyle: { color: METRIC_REGISTRY.ph.color },
          lineStyle: { color: METRIC_REGISTRY.ph.color, width: 2.2 },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.phValue)),
        },
      ],
    };
  }, [readings, axisColor, gridColor]);

  // Tab 2: Verified Material Experiment Results (STRICT math: 72h / 1min = 4320x, NOT 8640x!)
  const tab2Option: EChartsOption = useMemo(
    () => ({
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: axisColor, fontSize: 11 } },
      grid: { left: 52, right: 24, top: 30, bottom: 24 },
      xAxis: {
        type: "category",
        data: ["生理稳态(pH 6.8)", "偏碱感染(pH 8.0)", "高ROS(300μM)", "三因子耦合(pH+ROS+糖)"],
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        name: "24h 释药率 (%)",
        max: 100,
        nameTextStyle: { color: axisColor, fontSize: 10 },
        axisLabel: { color: axisColor, fontSize: 10 },
        splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
      },
      series: [
        {
          name: "4% LACS 响应释药率 (%) [实验数据 WM-EXP-2026-02]",
          type: "bar",
          barMaxWidth: 38,
          itemStyle: { color: "#0EA5A4", borderRadius: [6, 6, 0, 0] },
          data: [26.2, 54.8, 67.5, 86.3],
        },
        {
          name: "常规非响应敷料对照 (%)",
          type: "bar",
          barMaxWidth: 38,
          itemStyle: { color: "#94A3B8", borderRadius: [6, 6, 0, 0] },
          data: [24.0, 26.5, 27.1, 28.4],
        },
      ],
    }),
    [axisColor, gridColor],
  );

  // Tab 3: Live Model Kinetics Comparison (LACS + ZFMs POD/SOD)
  const tab3Option: EChartsOption = useMemo(
    () => ({
      tooltip: { trigger: "axis" },
      grid: { left: 52, right: 24, top: 24, bottom: 24 },
      xAxis: {
        type: "category",
        data: [
          "LACS 生理基准",
          `当前创面 LACS 推演`,
          "LACS 三因子上限",
          "ZFMs POD 抗菌活性",
          "ZFMs SOD 促愈活性",
        ],
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        name: "占比 / 活性 (%)",
        max: 100,
        axisLabel: { color: axisColor, fontSize: 10 },
        splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
      },
      series: [
        {
          type: "bar",
          barMaxWidth: 42,
          data: [
            { value: 26.2, itemStyle: { color: "#94A3B8", borderRadius: [6, 6, 0, 0] } },
            {
              value: latestKinetics?.lacsReleaseRatePct ?? 58,
              itemStyle: { color: "#4F46E5", borderRadius: [6, 6, 0, 0] },
            },
            { value: 86.3, itemStyle: { color: "#0EA5A4", borderRadius: [6, 6, 0, 0] } },
            {
              value: latestKinetics?.zfmsPodActivity ?? 65,
              itemStyle: { color: "#D97706", borderRadius: [6, 6, 0, 0] },
            },
            {
              value: latestKinetics?.zfmsSodActivity ?? 55,
              itemStyle: { color: "#10B981", borderRadius: [6, 6, 0, 0] },
            },
          ],
        },
      ],
    }),
    [latestKinetics, axisColor, gridColor],
  );

  // Tab 5: Hardware Signal Chain Kalman comparison
  const tab5Option: EChartsOption = useMemo(() => {
    const slice = readings.slice(-20);
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: axisColor, fontSize: 10 } },
      grid: { left: 46, right: 16, top: 28, bottom: 22 },
      xAxis: {
        type: "category",
        data: slice.map((r) => formatShortTime(r.recordedAt)),
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        name: "ROS (μmol/L)",
        axisLabel: { color: axisColor, fontSize: 10 },
        splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
      },
      series: [
        {
          name: "AD5940 原始噪声",
          type: "line",
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          lineStyle: { color: "#94A3B8", type: "dashed", width: 1.4 },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.unfilteredRosUmol)),
        },
        {
          name: "Kalman 滤波输出",
          type: "line",
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          lineStyle: { color: METRIC_REGISTRY.ros.color, width: 2.2 },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.rosUmol)),
        },
      ],
    };
  }, [readings, axisColor, gridColor]);

  const vMeta = VERIFICATION_META[aiPayload.verification.status];
  const openAlerts = alerts.filter((a) => a.status !== "RESOLVED");

  return (
    <div
      data-theme={isDark ? "roadshow-dark" : undefined}
      className="h-screen w-screen overflow-hidden bg-canvas text-ink-primary flex flex-col p-3 gap-2.5 select-none"
    >
      {/* Top Minimal Roadshow Control Bar */}
      <header className="h-11 shrink-0 rounded-2xl bg-surface border border-hairline px-4 flex items-center justify-between gap-3 shadow-clinical">
        <div className="flex items-center gap-2.5 min-w-0">
          <PatchLogoMark className="w-6 h-6 shrink-0" />
          <h1 className="text-sm sm:text-base font-bold tracking-tight truncate">
            微酶智护 · 智能创面微环境监测与可验证 AI 临床平台
          </h1>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={wound.id}
            onChange={(e) => setSelectedWoundId(Number(e.target.value))}
            aria-label="选择展示创面"
            className="px-2.5 py-1 rounded-xl bg-subtle border border-hairline text-xs text-ink-primary focus:outline-none"
          >
            {wounds.map((w) => {
              const p = patients.find((item) => item.id === w.patientId);
              return (
                <option key={w.id} value={w.id}>
                  {p?.name} · {w.woundCode} ({w.woundSite})
                </option>
              );
            })}
          </select>

          <button
            type="button"
            onClick={toggleShowcaseTheme}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-xl bg-subtle border border-hairline text-xs font-medium hover:border-brand/50 transition-colors"
          >
            {isDark ? <Sun className="w-3.5 h-3.5 text-amber-400" /> : <Moon className="w-3.5 h-3.5 text-brand" />}
            <span>{isDark ? "明亮学术屏" : "深翠路演屏"}</span>
          </button>

          <button
            type="button"
            onClick={() => void toggleFullscreen()}
            className="p-1.5 rounded-xl bg-subtle border border-hairline hover:border-brand/50"
            title="全屏切换"
          >
            {isFullscreen ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
          </button>

          <span className="font-mono text-xs font-semibold tabular-nums px-2 text-brand">
            {clock}
          </span>

          <Button size="xs" variant="outline" onClick={() => navigate("/clinician/monitor")}>
            <ArrowLeft className="w-3 h-3" />
            <span>工作台</span>
          </Button>
        </div>
      </header>

      {/* Middle 25% | 50% | 25% Main Cockpit (56% of viewport) */}
      <div className="flex-[1.35] min-h-0 grid grid-cols-12 gap-2.5">
        {/* LEFT 25% (3 cols): Microenvironment Telemetry (Restrained, single region badge, no rolling noise) */}
        <section className="col-span-3 rounded-2xl bg-surface border border-hairline p-3 flex flex-col justify-between gap-2 min-h-0 shadow-clinical">
          <div className="flex items-center justify-between gap-1">
            <h2 className="text-xs font-bold tracking-tight">微环境六项监测</h2>
            <DataProvenanceBadge kind={provenance} theme={showcaseTheme} />
          </div>

          <div className="grid grid-cols-2 gap-2 flex-1 min-h-0">
            {METRIC_KEYS.map((key) => {
              const spec = METRIC_REGISTRY[key];
              const val = latestValid ? METRIC_GETTERS[key](latestValid) : null;
              const qBadge = resolveQualityBadge(latestValid?.metricQuality[key]);
              return (
                <div
                  key={key}
                  className="rounded-xl bg-subtle/80 border border-hairline px-2.5 py-2 flex flex-col justify-between"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="inline-flex items-center gap-1 text-[11px] text-ink-secondary truncate">
                      <span
                        className="w-2 h-2 rounded-full shrink-0"
                        style={{ backgroundColor: spec.color }}
                      />
                      {spec.shortLabel}
                    </span>
                    {/* Only render individual quality badge if SUSPECT/INVALID */}
                    {qBadge ? (
                      <DataProvenanceBadge kind={qBadge} theme={showcaseTheme} />
                    ) : null}
                  </div>
                  <div className="mt-1 flex items-baseline gap-1">
                    <span className="text-lg font-bold text-ink-primary tabular-nums leading-none">
                      {formatMetricValue(key, val)}
                    </span>
                    <span className="text-[10px] text-ink-secondary">{spec.unit}</span>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Device & MAX17048 / TP4056 Power footer */}
          <div className="rounded-xl bg-subtle/80 border border-hairline px-2.5 py-2 text-[11px] space-y-1 shrink-0">
            <div className="flex items-center justify-between">
              <span className="text-ink-secondary inline-flex items-center gap-1">
                <Cpu className="w-3 h-3 text-brand" />
                {device?.deviceUid ?? "--"}
              </span>
              <span
                className={cn(
                  "font-semibold",
                  device?.isOnline ? "text-emerald-500" : "text-slate-400",
                )}
              >
                {device?.isOnline ? "在线 · 正常" : "离线"}
              </span>
            </div>
            <div className="flex items-center justify-between text-ink-secondary tabular-nums">
              <span className="inline-flex items-center gap-1">
                <BatteryCharging className="w-3 h-3 text-teal-clinical" />
                MAX17048 {device?.batteryPct ?? "--"}% ({device?.batteryMv ?? "--"}mV)
              </span>
              <span className="font-mono text-[10px]">{device?.chargingState}</span>
            </div>
          </div>
        </section>

        {/* CENTER 50% (6 cols): Smart Patch 5-Layer Digital Twin HERO + Signal Strip */}
        <SpotlightCard
          className="col-span-6 p-3 flex flex-col justify-between min-h-0"
          spotlightColor={isDark ? "rgba(52, 211, 153, 0.14)" : "rgba(16, 185, 129, 0.10)"}
        >
          <div className="flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2">
              <Layers className="w-4 h-4 text-brand" />
              <span className="text-xs font-bold">
                五层智能贴片 2.5D 数字孪生 · {patient?.name} ({wound.woundSite})
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <DataProvenanceBadge
                kind="MODEL_INFERENCE"
                detail={MODEL_VERSION}
                theme={showcaseTheme}
              />
              <button
                type="button"
                onClick={() => setExploded((v) => !v)}
                className="px-2 py-0.5 rounded-lg bg-subtle border border-hairline text-[11px] font-medium hover:border-brand/50"
              >
                {exploded ? "贴合视图" : "五层展开"}
              </button>
            </div>
          </div>

          <div className="flex-1 min-h-0 flex items-center justify-center">
            <PatchExplodedSvg
              explodePct={exploded ? 76 : 10}
              selectedLayer={null}
              overlays={{
                labels: true,
                signalPath: true,
                chipDesignators: false,
                rawSignals: false,
              }}
              latestReading={latestValid}
              latestKinetics={latestKinetics}
              theme={showcaseTheme}
              className="w-full h-full max-h-[300px]"
            />
          </div>

          {/* Hardware Signal Chain Light Strip */}
          <div className="shrink-0 rounded-xl bg-subtle/85 border border-hairline px-3 py-1.5 flex items-center justify-between gap-2 text-[10px] font-mono overflow-hidden">
            <span className="text-brand font-bold shrink-0">信号链路</span>
            <span className="truncate text-ink-secondary">
              J3 电极 → TMUX1108 / OPA377 → AD5940 ({latestValid?.rawPhOcpMv ?? "--"}mV /{" "}
              {latestValid?.rawRosDpvNa ?? "--"}nA) → 20B Hex+CRC16 → Kalman 滤波
            </span>
            <span className="px-1.5 py-0.2 rounded bg-brand-soft text-brand font-semibold shrink-0">
              CRC OK
            </span>
          </div>
        </SpotlightCard>

        {/* RIGHT 25% (3 cols): Verify-Before-Emit AI Pipeline (Dynamic 6-State, NEVER hardcoded PASSED) */}
        <section className="col-span-3 rounded-2xl bg-surface border border-hairline p-3 flex flex-col justify-between gap-2 min-h-0 shadow-clinical">
          <div className="flex items-center justify-between gap-1">
            <h2 className="text-xs font-bold">Verify-Before-Emit AI 流程</h2>
            <select
              value={demoStatusMode}
              onChange={(e) =>
                setDemoStatusMode(e.target.value as VerificationStatus | "auto")
              }
              aria-label="选择校验演示状态"
              className="px-1.5 py-0.5 rounded-lg bg-subtle border border-hairline text-[10px]"
            >
              <option value="auto">真实自动</option>
              <option value="passed">PASSED</option>
              <option value="partial">PARTIAL</option>
              <option value="corrected">CORRECTED</option>
              <option value="failed">FAILED</option>
              <option value="insufficient_evidence">INSUFFICIENT</option>
              <option value="unverified">UNVERIFIED</option>
            </select>
          </div>

          {/* Vertical Node Chain */}
          <div className="flex-1 min-h-0 flex flex-col justify-between py-0.5">
            {aiSteps.map((step, idx) => (
              <div key={step.key} className="flex flex-col items-center">
                <div
                  className={cn(
                    "w-full rounded-xl border px-2.5 py-1.5 flex items-center justify-between text-[11px]",
                    step.status === "running"
                      ? "bg-brand-soft border-brand font-semibold"
                      : step.status === "error"
                        ? "bg-red-500/15 border-red-400/50"
                        : step.status === "warn"
                          ? "bg-amber-500/15 border-amber-400/50"
                          : "bg-subtle/75 border-hairline",
                  )}
                >
                  <div>
                    <div className="font-semibold text-ink-primary">{step.label}</div>
                    <div className="text-[9.5px] text-ink-secondary">{step.sublabel}</div>
                  </div>
                  {step.status === "running" ? (
                    <Loader2 className="w-3.5 h-3.5 text-brand animate-spin" />
                  ) : step.status === "error" ? (
                    <ShieldAlert className="w-3.5 h-3.5 text-red-500" />
                  ) : step.status === "warn" ? (
                    <AlertTriangle className="w-3.5 h-3.5 text-amber-500" />
                  ) : (
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" />
                  )}
                </div>
                {idx < aiSteps.length - 1 ? (
                  <ArrowDown className="w-3 h-3 text-brand/60 my-0.5" />
                ) : null}
              </div>
            ))}
          </div>

          {/* Dynamic 6-State Verdict Box + Trigger Button */}
          <div className="space-y-1.5 shrink-0">
            <div
              className={cn(
                "rounded-xl border px-2.5 py-1.5 text-[11px]",
                vMeta.tone === "emerald" && "bg-emerald-500/15 border-emerald-400/40",
                vMeta.tone === "amber" && "bg-amber-500/15 border-amber-400/40",
                vMeta.tone === "blue" && "bg-blue-500/15 border-blue-400/40",
                vMeta.tone === "red" && "bg-red-500/15 border-red-400/40",
                vMeta.tone === "slate" && "bg-slate-500/15 border-slate-400/40",
              )}
            >
              <div className="font-bold truncate">{vMeta.label}</div>
              <div className="text-[9.5px] opacity-80 font-mono uppercase">
                status: {aiPayload.verification.status}
              </div>
            </div>

            <Button
              size="xs"
              className="w-full"
              disabled={aiRunning}
              onClick={() => void triggerLiveAi()}
            >
              <Play className="w-3 h-3" />
              <span>{aiRunning ? "五层校验执行中..." : "一键现场触发 AI 分析"}</span>
            </Button>
          </div>
        </section>
      </div>

      {/* BOTTOM 100% STAGE (5-Tab Defense Switcher with 1-5 shortcuts) */}
      <section className="flex-1 min-h-0 rounded-2xl bg-surface border border-hairline p-2.5 flex flex-col gap-2 shadow-clinical overflow-hidden">
        <div className="flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            {STAGE_TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setActiveTab(t.id)}
                className={cn(
                  "px-3 py-1 rounded-xl text-xs font-semibold border transition-colors",
                  activeTab === t.id
                    ? "bg-brand text-white border-brand shadow-sm"
                    : "bg-subtle/70 text-ink-secondary border-hairline hover:text-ink-primary",
                )}
              >
                <span className="font-mono opacity-75 mr-1">[{t.id}]</span>
                {t.label}
              </button>
            ))}
          </div>
          <span className="text-[10px] text-ink-secondary hidden md:inline">
            快捷键 <span className="font-mono font-semibold">1–5</span> 随答辩节奏切换底部舞台
          </span>
        </div>

        <div className="flex-1 min-h-0 overflow-hidden">
          {/* Tab 1: Real-time Multi-Parameter Trend + High-Priority Alert Ticker */}
          {activeTab === 1 ? (
            <div className="h-full grid grid-cols-12 gap-2.5">
              <div className="col-span-9 h-full min-h-0">
                <EChartCard
                  title="全宽实时微环境波形 (ROS & pH)"
                  option={tab1Option}
                  height="100%"
                  provenance={provenance}
                  theme={showcaseTheme}
                  compact
                  className="h-full"
                />
              </div>
              <div className="col-span-3 rounded-xl bg-subtle/70 border border-hairline p-2.5 flex flex-col justify-between overflow-hidden">
                <div className="text-xs font-bold flex items-center justify-between">
                  <span>实时告警与 SOS 播报</span>
                  <span className="text-red-500 font-mono tabular-nums">{openAlerts.length}</span>
                </div>
                <div className="space-y-1.5 overflow-y-auto my-1 flex-1">
                  {openAlerts.slice(0, 3).map((a) => (
                    <div
                      key={a.id}
                      className="rounded-lg bg-surface/90 border border-hairline p-2 text-[10.5px]"
                    >
                      <div className="font-semibold text-red-500 truncate">
                        {a.alertType === "SOS" ? "[SOS] " : "[告警] "}
                        {a.patientName} · {a.metricValue}
                      </div>
                      <div className="text-ink-secondary truncate mt-0.5">{a.title}</div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          ) : null}

          {/* Tab 2: Material Experiment Results (Strict 72h / 1min = 4320x math rigor!) */}
          {activeTab === 2 ? (
            <div className="h-full grid grid-cols-12 gap-2.5">
              <div className="col-span-8 h-full min-h-0">
                <EChartCard
                  title="4% LACS 三响应释药动力学实验对照 (WM-EXP-2026-02)"
                  option={tab2Option}
                  height="100%"
                  provenance="HISTORICAL"
                  theme={showcaseTheme}
                  compact
                  className="h-full"
                />
              </div>
              <div className="col-span-4 grid grid-rows-3 gap-1.5 text-xs">
                <div className="rounded-xl bg-subtle/75 border border-hairline px-3 py-2 flex flex-col justify-center">
                  <div className="text-[10.5px] text-ink-secondary">ZFMs 催化长效保持窗（经数学核验）</div>
                  <div className="text-base font-bold text-brand tabular-nums">
                    72h / 1min = 4320 倍
                  </div>
                </div>
                <div className="rounded-xl bg-subtle/75 border border-hairline px-3 py-2 flex flex-col justify-center">
                  <div className="text-[10.5px] text-ink-secondary">体外广谱抗菌与 ROS 清除 (WM-EXP-2026-01)</div>
                  <div className="text-sm font-bold tabular-nums">
                    MRSA / ESBL 杀菌 ≥98% · SOD 清除 63.9%
                  </div>
                </div>
                <div className="rounded-xl bg-subtle/75 border border-hairline px-3 py-2 flex flex-col justify-center">
                  <div className="text-[10.5px] text-ink-secondary">动物模型愈合研究参考（标注出处，非个体预测）</div>
                  <div className="text-[11px] font-medium">
                    临床前动物实验成纤维细胞迁移 +50%，仅作机制对照展示
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {/* Tab 3: Live Model Kinetics Comparison */}
          {activeTab === 3 ? (
            <EChartCard
              title="4% LACS 响应释药与 ZFMs POD/SOD 实时推演对比"
              option={tab3Option}
              height="100%"
              provenance="MODEL_INFERENCE"
              modelVersion={MODEL_VERSION}
              theme={showcaseTheme}
              compact
              className="h-full"
            />
          ) : null}

          {/* Tab 4: Verified AI Result */}
          {activeTab === 4 ? (
            <div className="h-full grid grid-cols-12 gap-2.5 overflow-hidden">
              <div className="col-span-7 rounded-xl bg-subtle/70 border border-hairline p-3 overflow-y-auto">
                <div className="flex items-center justify-between gap-2 mb-1.5">
                  <span className="text-xs font-bold text-brand">{vMeta.label}</span>
                  <span className="text-[10px] font-mono text-ink-secondary">
                    {aiPayload.citations.length} 篇 RAG 文献已核验
                  </span>
                </div>
                <SafeMarkdown
                  content={aiPayload.content}
                  citations={aiPayload.citations}
                />
              </div>
              <div className="col-span-5 h-full min-h-0">
                {aiPayload.charts[0] ? (
                  <AiEmbeddedChart
                    spec={aiPayload.charts[0]}
                    theme={showcaseTheme}
                    height={165}
                  />
                ) : (
                  <div className="h-full rounded-xl bg-subtle/70 border border-hairline p-4 flex items-center justify-center text-xs text-ink-secondary">
                    当前校验状态 ({aiPayload.verification.status}) 未附带预测图表，已执行医疗安全降级。
                  </div>
                )}
              </div>
            </div>
          ) : null}

          {/* Tab 5: Full-Width Hardware Signal Chain & 20B Hex Stream */}
          {activeTab === 5 ? (
            <div className="h-full grid grid-cols-12 gap-2.5 overflow-hidden">
              <div className="col-span-7 h-full min-h-0">
                <EChartCard
                  title="AD5940 原始电化学信号 → 单设备 Kalman 滤波前后对比"
                  option={tab5Option}
                  height="100%"
                  provenance={provenance}
                  theme={showcaseTheme}
                  compact
                  className="h-full"
                />
              </div>
              <div className="col-span-5 rounded-xl bg-[#071A16] border border-emerald-500/25 p-2.5 font-mono text-[10px] text-emerald-200 overflow-y-auto space-y-1.5">
                <div className="text-emerald-400 font-bold">
                  LIVE 20B 0xAA55 CRC16-MODBUS HEX STREAM
                </div>
                {hexLogs.slice(0, 6).map((log) => (
                  <div
                    key={log.id}
                    className="rounded-lg bg-emerald-950/60 border border-emerald-500/20 px-2 py-1"
                  >
                    <div className="flex justify-between text-emerald-400/90 tabular-nums">
                      <span>{log.deviceUid} #{log.seqNo}</span>
                      <span>{log.crcValid ? "CRC OK" : "422 FAIL"}</span>
                    </div>
                    <div className="truncate text-emerald-200">{log.hexFrame}</div>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      </section>
    </div>
  );
}
