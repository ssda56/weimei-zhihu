import type { EChartsOption } from "echarts";
import type { CareEvent, SensorReading } from "@/api/types";
import { EChartCard } from "@/components/shared/EChartCard";
import { METRIC_KEYS, METRIC_REGISTRY, type MetricKey } from "@/config/metrics";
import type { TimeWindow } from "@/features/monitoring/woundDetailData";
import { resolveQualityBadge } from "@/lib/formatters";
import { cn } from "@/lib/utils";
import type { ProvenanceKind } from "@/types";

interface WoundPrimaryChartPanelProps {
  woundId: number;
  activeSessionId: number;
  option: EChartsOption;
  provenance: ProvenanceKind | null;
  readingHint: string | null;
  latestValid: SensorReading | undefined;
  activeMetrics: MetricKey[];
  timeWindow: TimeWindow;
  smoothCurve: boolean;
  liveTick: number;
  careEvents: CareEvent[];
  onTimeWindowChange: (window: TimeWindow) => void;
  onSmoothChange: (smooth: boolean) => void;
  onToggleMetric: (key: MetricKey) => void;
}

export function WoundPrimaryChartPanel({
  woundId,
  activeSessionId,
  option,
  provenance,
  readingHint,
  latestValid,
  activeMetrics,
  timeWindow,
  smoothCurve,
  liveTick,
  careEvents,
  onTimeWindowChange,
  onSmoothChange,
  onToggleMetric,
}: WoundPrimaryChartPanelProps) {
  return (
    <div className="xl:col-span-8">
      <EChartCard
        title="五维微环境核心实时趋势图"
        subtitle="支持点击上方 KPI 卡或下方标签切换单/双轴指标 · 缺失或无效数据区间显式断开"
        option={option}
        height={340}
        provenance={provenance}
        provenanceHint={readingHint}
        sessionKey={activeSessionId}
        qualityBadge={resolveQualityBadge(latestValid?.qualityStatus)}
        qualityDetail={latestValid?.qualityFlags.join("；")}
        exportUnits={activeMetrics
          .map((k) => `${METRIC_REGISTRY[k].shortLabel}(${METRIC_REGISTRY[k].unit})`)
          .join(", ")}
        connectGroup={`wound-detail-${woundId}`}
        smooth={smoothCurve}
        onSmoothChange={onSmoothChange}
        liveTick={liveTick}
        careEvents={careEvents}
        headerExtra={
          <div className="flex items-center gap-1 bg-subtle p-0.5 rounded-lg border border-hairline">
            {(["6h", "24h", "72h", "all"] as const).map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => onTimeWindowChange(w)}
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
              onClick={() => onToggleMetric(k)}
              className={cn(
                "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition-colors",
                active
                  ? "bg-surface text-ink-primary border-brand shadow-sm"
                  : "bg-subtle/70 text-ink-secondary border-hairline hover:text-ink-primary",
              )}
            >
              <span className="w-2 h-2 rounded-full" style={{ backgroundColor: spec.color }} />
              <span>{spec.shortLabel}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
