import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import * as echarts from "echarts";
import type { ECharts, EChartsOption } from "echarts";
import { Download, Play, Sparkles } from "lucide-react";
import type { CareEvent } from "@/api/types";
import { CARE_EVENT_LABELS } from "@/api/types";
import {
  DataProvenanceBadge,
  getProvenanceLabel,
  type ProvenanceKind,
} from "@/components/shared/DataProvenanceBadge";
import { formatFullDateTime } from "@/lib/formatters";
import { cn } from "@/lib/utils";

/**
 * Extrema-preserving downsampling (keeps local peaks, valleys, and all flagged anomaly indices).
 * Never uses naive uniform thinning that could erase clinical spikes.
 */
export function downsamplePreserveExtrema<T>(
  items: T[],
  maxPoints: number,
  getValue: (item: T) => number | null,
  isProtected?: (item: T) => boolean,
): T[] {
  if (items.length <= maxPoints || maxPoints < 6) return items;
  const keepIndices = new Set<number>([0, items.length - 1]);
  items.forEach((item, idx) => {
    if (isProtected?.(item)) keepIndices.add(idx);
  });

  const bucketCount = Math.max(1, Math.floor((maxPoints - keepIndices.size) / 2));
  const bucketSize = items.length / bucketCount;

  for (let b = 0; b < bucketCount; b += 1) {
    const start = Math.floor(b * bucketSize);
    const end = Math.min(items.length, Math.floor((b + 1) * bucketSize));
    let minIdx = -1;
    let maxIdx = -1;
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (let i = start; i < end; i += 1) {
      const v = getValue(items[i]);
      if (v === null) {
        // Always keep explicit null/INVALID gap boundaries so connectNulls: false shows breaks
        keepIndices.add(i);
        continue;
      }
      if (v < minVal) {
        minVal = v;
        minIdx = i;
      }
      if (v > maxVal) {
        maxVal = v;
        maxIdx = i;
      }
    }
    if (minIdx >= 0) keepIndices.add(minIdx);
    if (maxIdx >= 0) keepIndices.add(maxIdx);
  }

  return Array.from(keepIndices)
    .sort((a, b) => a - b)
    .map((idx) => items[idx]);
}

export interface EChartCardProps {
  title: string;
  subtitle?: string;
  option: EChartsOption;
  height?: number | string;
  /** Null while the bound session has no reading yet (see provenanceHint). */
  provenance: ProvenanceKind | null;
  provenanceDetail?: string;
  /** Honest hint shown instead of a source badge while the bound session has no reading yet. */
  provenanceHint?: string | null;
  /** Identity of the bound monitoring session; a change resets zoom pause and buffered frames. */
  sessionKey?: string | number;
  qualityBadge?: ProvenanceKind | null;
  qualityDetail?: string;
  exportUnits?: string;
  modelVersion?: string;
  connectGroup?: string;
  theme?: "light" | "roadshow-dark";
  /** Optional smooth toggle (default smooth: false per medical rule #5) */
  smooth?: boolean;
  onSmoothChange?: (smooth: boolean) => void;
  /** Optional historical replay pause + buffered live updates */
  liveTick?: number;
  isHistoricalSession?: boolean;
  /** Dedicated care-event track below primary chart (clustered on dense timestamps) */
  careEvents?: CareEvent[];
  headerExtra?: ReactNode;
  className?: string;
  compact?: boolean;
}

export function EChartCard({
  title,
  subtitle,
  option,
  height = 300,
  provenance,
  provenanceDetail,
  provenanceHint,
  sessionKey,
  qualityBadge,
  qualityDetail,
  exportUnits,
  modelVersion,
  connectGroup,
  theme = "light",
  smooth,
  onSmoothChange,
  liveTick,
  isHistoricalSession = false,
  careEvents,
  headerExtra,
  className,
  compact = false,
}: EChartCardProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartDivRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ECharts | null>(null);
  const zoomWindowRef = useRef<{ start: number; end: number } | null>(null);
  const [isVisible, setIsVisible] = useState(true);
  const [pausedByZoom, setPausedByZoom] = useState(false);
  const [bufferedCount, setBufferedCount] = useState(0);
  const [expandedClusterKey, setExpandedClusterKey] = useState<string | null>(null);
  const lastLiveTickRef = useRef<number | undefined>(liveTick);

  // IntersectionObserver + document.visibilityState to pause offscreen rendering
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    let inViewport = true;

    const update = () => {
      setIsVisible(inViewport && document.visibilityState === "visible");
    };

    const io = new IntersectionObserver(
      (entries) => {
        inViewport = entries[0]?.isIntersecting ?? true;
        update();
      },
      { threshold: 0.05 },
    );
    io.observe(el);
    document.addEventListener("visibilitychange", update);

    return () => {
      io.disconnect();
      document.removeEventListener("visibilitychange", update);
    };
  }, []);

  // Initialize ECharts instance + ResizeObserver + connectGroup
  useEffect(() => {
    const el = chartDivRef.current;
    if (!el) return;

    const instance = echarts.init(el, undefined, { renderer: "canvas" });
    chartRef.current = instance;

    if (connectGroup) {
      instance.group = connectGroup;
      echarts.connect(connectGroup);
    }

    instance.on("datazoom", (params: unknown) => {
      const p = params as { start?: number; end?: number; batch?: Array<{ start?: number; end?: number }> };
      const start = p.batch?.[0]?.start ?? p.start;
      const end = p.batch?.[0]?.end ?? p.end;
      if (typeof start === "number" && typeof end === "number") {
        zoomWindowRef.current = { start, end };
        // If user dragged away from live right edge (<98%), pause auto-scroll
        if (end < 97.5) {
          setPausedByZoom(true);
        } else {
          setPausedByZoom(false);
          setBufferedCount(0);
        }
      }
    });

    const ro = new ResizeObserver(() => {
      if (chartRef.current && !chartRef.current.isDisposed()) {
        chartRef.current.resize();
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      if (!instance.isDisposed()) {
        instance.dispose();
      }
      chartRef.current = null;
    };
  }, [connectGroup]);

  // Track incoming live ticks while paused in historical replay
  useEffect(() => {
    if (liveTick === undefined) return;
    if (lastLiveTickRef.current !== undefined && liveTick !== lastLiveTickRef.current) {
      if (pausedByZoom || isHistoricalSession) {
        setBufferedCount((c) => c + 1);
      }
    }
    lastLiveTickRef.current = liveTick;
  }, [liveTick, pausedByZoom, isHistoricalSession]);

  // A new monitoring session must never keep the previous session's zoom pause or buffered frames.
  useEffect(() => {
    zoomWindowRef.current = null;
    setPausedByZoom(false);
    setBufferedCount(0);
  }, [sessionKey]);

  // Incremental option update preserving dataZoom & pausing when hidden or paused
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || chart.isDisposed() || !isVisible) return;
    if (pausedByZoom) return;

    const mergedOption: EChartsOption = {
      animationDuration: 280,
      animationDurationUpdate: 220,
      ...option,
    };

    if (zoomWindowRef.current && mergedOption.dataZoom) {
      const dz = Array.isArray(mergedOption.dataZoom)
        ? mergedOption.dataZoom
        : [mergedOption.dataZoom];
      mergedOption.dataZoom = dz.map((item) => ({
        ...item,
        start: zoomWindowRef.current?.start,
        end: zoomWindowRef.current?.end,
      }));
    }

    chart.setOption(mergedOption, { notMerge: true, lazyUpdate: true });
  }, [option, isVisible, pausedByZoom, sessionKey]);

  const handleResumeLive = () => {
    zoomWindowRef.current = { start: 0, end: 100 };
    setPausedByZoom(false);
    setBufferedCount(0);
    const chart = chartRef.current;
    if (chart && !chart.isDisposed()) {
      chart.setOption(option, { notMerge: true });
    }
  };

  // Watermarked PNG export (timestamp + units + provenance + modelVersion)
  const handleExportPng = () => {
    const chart = chartRef.current;
    if (!chart || chart.isDisposed()) return;
    const dataUrl = chart.getDataURL({
      type: "png",
      pixelRatio: 2,
      backgroundColor: theme === "roadshow-dark" ? "#061613" : "#FFFFFF",
    });

    const img = new Image();
    img.onload = () => {
      const footerH = 56;
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height + footerH;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      ctx.fillStyle = theme === "roadshow-dark" ? "#061613" : "#FFFFFF";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0);

      ctx.fillStyle = theme === "roadshow-dark" ? "#0D2822" : "#F4F9F7";
      ctx.fillRect(0, img.height, canvas.width, footerH);
      ctx.strokeStyle = theme === "roadshow-dark" ? "rgba(52,211,153,0.3)" : "#E1ECE7";
      ctx.beginPath();
      ctx.moveTo(0, img.height);
      ctx.lineTo(canvas.width, img.height);
      ctx.stroke();

      ctx.fillStyle = theme === "roadshow-dark" ? "#9CC7B8" : "#4A655D";
      ctx.font = "500 20px Inter, 'Microsoft YaHei', sans-serif";
      const footerText = [
        `微酶智护 · ${title}`,
        `来源: ${provenance ? getProvenanceLabel(provenance) : provenanceHint ?? "暂无读数"}`,
        exportUnits ? `单位: ${exportUnits}` : null,
        modelVersion ? `模型: ${modelVersion}` : null,
        `导出: ${new Date().toLocaleString("zh-CN")}`,
      ]
        .filter(Boolean)
        .join("  |  ");
      ctx.fillText(footerText, 24, img.height + 35);

      const link = document.createElement("a");
      link.download = `weimei-${title.replace(/\s+/g, "_")}-${Date.now()}.png`;
      link.href = canvas.toDataURL("image/png");
      link.click();
    };
    img.src = dataUrl;
  };

  // Cluster care events within 2-hour buckets on the dedicated timeline track
  const clusteredEvents = useMemo(() => {
    if (!careEvents || careEvents.length === 0) return [];
    const sorted = [...careEvents].sort(
      (a, b) => new Date(a.occurredAt).getTime() - new Date(b.occurredAt).getTime(),
    );
    const clusters: Array<{ key: string; anchorTime: string; events: CareEvent[] }> = [];
    for (const ev of sorted) {
      const t = new Date(ev.occurredAt).getTime();
      const last = clusters[clusters.length - 1];
      if (
        last &&
        Math.abs(t - new Date(last.anchorTime).getTime()) <= 2 * 3600 * 1000
      ) {
        last.events.push(ev);
      } else {
        clusters.push({
          key: `cluster-${ev.id}`,
          anchorTime: ev.occurredAt,
          events: [ev],
        });
      }
    }
    return clusters;
  }, [careEvents]);

  return (
    <div
      ref={containerRef}
      className={cn(
        "rounded-2xl bg-surface border border-hairline shadow-clinical flex flex-col",
        compact ? "p-3" : "p-4",
        className,
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className={cn("font-semibold text-ink-primary truncate", compact ? "text-xs" : "text-sm")}>
              {title}
            </h3>
            {provenance ? (
              <DataProvenanceBadge
                kind={provenance}
                detail={provenanceDetail ?? modelVersion}
                theme={theme}
              />
            ) : provenanceHint ? (
              <span className="text-[11px] text-ink-secondary whitespace-nowrap">
                {provenanceHint}
              </span>
            ) : null}
            {qualityBadge ? (
              <DataProvenanceBadge
                kind={qualityBadge}
                detail={qualityDetail}
                theme={theme}
              />
            ) : null}
          </div>
          {subtitle ? (
            <p className="text-[11px] text-ink-secondary mt-0.5 truncate">{subtitle}</p>
          ) : null}
        </div>

        <div className="flex items-center gap-1.5 flex-wrap">
          {pausedByZoom || bufferedCount > 0 ? (
            <button
              type="button"
              onClick={handleResumeLive}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-medium bg-brand-soft text-brand border border-brand/25 hover:bg-emerald-100 transition-colors"
            >
              <Play className="w-3 h-3" />
              <span>
                {bufferedCount > 0
                  ? `有 ${bufferedCount} 条新数据 · 回到实时`
                  : "已暂停滚动 · 回到实时"}
              </span>
            </button>
          ) : null}

          {onSmoothChange !== undefined ? (
            <button
              type="button"
              onClick={() => onSmoothChange(!smooth)}
              title="实测数据默认关闭平滑以保留异常尖峰，可按需开启平滑视图"
              className={cn(
                "inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] border transition-colors",
                smooth
                  ? "bg-brand-soft text-brand border-brand/30"
                  : "bg-subtle text-ink-secondary border-hairline hover:text-ink-primary",
              )}
            >
              <Sparkles className="w-3 h-3" />
              <span>{smooth ? "平滑视图" : "原始折线"}</span>
            </button>
          ) : null}

          {headerExtra}

          <button
            type="button"
            onClick={handleExportPng}
            title="导出带来源/单位/时间戳注脚的 PNG"
            className="p-1.5 rounded-lg text-ink-secondary hover:text-ink-primary hover:bg-subtle border border-transparent hover:border-hairline transition-colors"
          >
            <Download className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div
        ref={chartDivRef}
        className="w-full"
        style={{ height: typeof height === "number" ? `${height}px` : height }}
      />

      {/* Dedicated independent Care-Event timeline track below chart */}
      {clusteredEvents.length > 0 ? (
        <div className="mt-2.5 pt-2.5 border-t border-hairline">
          <div className="flex items-center justify-between gap-2 mb-1.5">
            <span className="text-[11px] font-medium text-ink-secondary">
              独立护理干预时间轴轨道（点击密集聚合点展开详情）
            </span>
            <span className="text-[10px] text-ink-secondary">
              注：仅客观呈现干预与指标的时间先后关联，不单凭时间轴作因果证明
            </span>
          </div>
          <div className="flex items-center gap-2 overflow-x-auto pb-1">
            {clusteredEvents.map((cluster) => {
              const expanded = expandedClusterKey === cluster.key;
              const isMulti = cluster.events.length > 1;
              const first = cluster.events[0];
              return (
                <button
                  key={cluster.key}
                  type="button"
                  onClick={() =>
                    setExpandedClusterKey(expanded ? null : cluster.key)
                  }
                  className={cn(
                    "shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] border transition-colors",
                    expanded
                      ? "bg-brand text-white border-brand"
                      : "bg-subtle text-ink-primary border-hairline hover:border-brand/40",
                  )}
                >
                  <span className="font-mono text-[10px] opacity-80 tabular-nums">
                    {formatFullDateTime(cluster.anchorTime)}
                  </span>
                  <span className="font-medium">
                    {isMulti
                      ? `${CARE_EVENT_LABELS[first.eventType]} 等 ${cluster.events.length} 项`
                      : CARE_EVENT_LABELS[first.eventType]}
                  </span>
                </button>
              );
            })}
          </div>
          {expandedClusterKey ? (
            <div className="mt-2 rounded-xl bg-subtle/80 border border-hairline p-3 space-y-2">
              {clusteredEvents
                .find((c) => c.key === expandedClusterKey)
                ?.events.map((ev) => (
                  <div key={ev.id} className="text-xs flex items-start justify-between gap-3">
                    <div>
                      <div className="font-semibold text-ink-primary">
                        [{CARE_EVENT_LABELS[ev.eventType]}] {ev.title}
                      </div>
                      <p className="text-ink-secondary mt-0.5">{ev.detail}</p>
                    </div>
                    <div className="text-right shrink-0 text-[11px] text-ink-secondary tabular-nums">
                      <div>{formatFullDateTime(ev.occurredAt)}</div>
                      <div>{ev.operatorName}</div>
                    </div>
                  </div>
                ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
