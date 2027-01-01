import { ArrowLeft, ClipboardPlus, RefreshCw, Ruler } from "lucide-react";
import {
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
  type DeviceRecord,
  type MonitoringSession,
  type PatchRecord,
  type PatientRecord,
  type SensorReading,
  type WoundRecord,
} from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { Button } from "@/components/ui/Primitives";
import { formatMetricValue, METRIC_REGISTRY, type MetricKey } from "@/config/metrics";
import { METRIC_FIELD_GETTER } from "@/features/monitoring/woundDetailData";
import { getMetricSeverity, resolveQualityBadge } from "@/lib/formatters";
import { cn } from "@/lib/utils";
import type { ProvenanceKind } from "@/types";

// No source badge until the session has a reading: show an honest hint instead.
export function ProvenanceOrHint({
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

interface WoundLiveMetricsPanelProps {
  wound: WoundRecord;
  patient: PatientRecord | undefined;
  activeSession: MonitoringSession | undefined;
  device: DeviceRecord | undefined;
  patch: PatchRecord | undefined;
  latestValid: SensorReading | undefined;
  provenance: ProvenanceKind | null;
  readingHint: string | null;
  activeMetrics: MetricKey[];
  onToggleMetric: (key: MetricKey) => void;
  onBack: () => void;
  onOpenMeasure: () => void;
  onOpenEvent: () => void;
  onOpenPatch: () => void;
}

function SingleMetricKpiCard({
  metricKey,
  latestValid,
  active,
  onToggle,
}: {
  metricKey: "ph" | "ros" | "glucose" | "temp";
  latestValid: SensorReading | undefined;
  active: boolean;
  onToggle: (key: MetricKey) => void;
}) {
  const spec = METRIC_REGISTRY[metricKey];
  const val = latestValid ? METRIC_FIELD_GETTER[metricKey](latestValid) : null;
  const qBadge = resolveQualityBadge(latestValid?.metricQuality[metricKey]);
  const sev = getMetricSeverity(metricKey, val);
  const hasValue = val !== null && val !== undefined && !Number.isNaN(val);

  return (
    <div
      onClick={() => onToggle(metricKey)}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onToggle(metricKey);
        }
      }}
      className={cn(
        "rounded-2xl bg-surface border p-3.5 shadow-clinical cursor-pointer transition-all",
        active ? "border-brand ring-1 ring-brand/25" : "border-hairline hover:border-brand/40",
      )}
    >
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
          <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: spec.color }} />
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
          {formatMetricValue(metricKey, val)}
        </span>
        <span className="text-xs text-ink-secondary">{spec.unit}</span>
      </div>
      <div className="text-[11px] text-ink-secondary mt-1 tabular-nums">
        参考：{spec.normalMin}–{spec.normalMax} {spec.unit}
      </div>
    </div>
  );
}

/** Merged Humidity & Conductivity card with strictly independent units & independent DataProvenanceBadge. */
function HumidityConductivityCard({
  latestValid,
  provenance,
  readingHint,
  activeMetrics,
  onToggleMetric,
}: {
  latestValid: SensorReading | undefined;
  provenance: ProvenanceKind | null;
  readingHint: string | null;
  activeMetrics: MetricKey[];
  onToggleMetric: (key: MetricKey) => void;
}) {
  return (
    <div className="rounded-2xl bg-surface border border-hairline p-3.5 shadow-clinical flex flex-col justify-between gap-2">
      {/* Humidity Sub-row */}
      <div
        onClick={() => onToggleMetric("humidity")}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggleMetric("humidity");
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
            kind={resolveQualityBadge(latestValid?.metricQuality.humidity) ?? provenance}
            hint={readingHint}
          />
        </div>
        <div className="mt-0.5 flex items-baseline gap-1">
          <span className="text-lg font-bold text-ink-primary tabular-nums leading-tight">
            {formatMetricValue("humidity", latestValid?.humidityPct)}
          </span>
          <span className="text-[11px] text-ink-secondary">{METRIC_REGISTRY.humidity.unit}</span>
        </div>
      </div>

      {/* Conductivity Sub-row (completely independent unit & independent quality badge) */}
      <div
        onClick={() => onToggleMetric("conductivity")}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggleMetric("conductivity");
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
            kind={resolveQualityBadge(latestValid?.metricQuality.conductivity) ?? provenance}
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
  );
}

export function WoundLiveMetricsPanel({
  wound,
  patient,
  activeSession,
  device,
  patch,
  latestValid,
  provenance,
  readingHint,
  activeMetrics,
  onToggleMetric,
  onBack,
  onOpenMeasure,
  onOpenEvent,
  onOpenPatch,
}: WoundLiveMetricsPanelProps) {
  return (
    <>
      {/* Top Clinical Header Bar (MD+ style) */}
      <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-start gap-3 min-w-0">
          <button
            type="button"
            onClick={onBack}
            className="mt-0.5 p-1.5 rounded-xl bg-subtle border border-hairline text-ink-secondary hover:text-ink-primary"
            title="返回多患者监测"
          >
            <ArrowLeft className="w-4 h-4" />
          </button>
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-lg font-bold text-ink-primary">{patient?.name}</h1>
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
            <PatchLifecycleBadge
              snapshot={activeSession}
              shelfLifeHours={patch?.shelfLifeHours}
              detailed
            />
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <Button size="sm" variant="outline" onClick={onOpenMeasure}>
            <Ruler className="w-3.5 h-3.5" />
            <span>录入创面测量</span>
          </Button>
          <Button size="sm" variant="outline" onClick={onOpenEvent}>
            <ClipboardPlus className="w-3.5 h-3.5" />
            <span>记录护理干预</span>
          </Button>
          <Button size="sm" variant="primary" onClick={onOpenPatch}>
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
        {(["ph", "ros", "glucose", "temp"] as const).map((key) => (
          <SingleMetricKpiCard
            key={key}
            metricKey={key}
            latestValid={latestValid}
            active={activeMetrics.includes(key)}
            onToggle={onToggleMetric}
          />
        ))}
        <HumidityConductivityCard
          latestValid={latestValid}
          provenance={provenance}
          readingHint={readingHint}
          activeMetrics={activeMetrics}
          onToggleMetric={onToggleMetric}
        />
      </section>
    </>
  );
}
