import type { DataSource, DeviceRecord, QualityStatus } from "@/api/types";
import type { ProvenanceKind } from "@/components/shared/DataProvenanceBadge";
import { METRIC_REGISTRY, type MetricKey } from "@/config/metrics";

export function formatShortTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--";
  return d.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatFullDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--";
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${m}-${day} ${hh}:${mm}`;
}

export function formatDateOnly(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function hoursSince(iso: string): number {
  const diff = Date.now() - new Date(iso).getTime();
  return Math.max(0, Math.round(diff / 3600000));
}

export function formatRelativeMinutes(iso: string): string {
  const diffMin = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (diffMin < 1) return "刚刚";
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const h = Math.floor(diffMin / 60);
  if (h < 24) return `${h} 小时前`;
  return `${Math.floor(h / 24)} 天前`;
}

export function resolveSourceProvenance(
  dataSource: DataSource | undefined,
  device: DeviceRecord | undefined,
  isHistorical = false,
): ProvenanceKind {
  if (isHistorical) return "HISTORICAL";
  if (device && !device.isOnline) return "DEVICE_OFFLINE";
  if (dataSource === "SIMULATOR") return "SIMULATED";
  if (dataSource === "MANUAL") return "MANUAL_ENTRY";
  return "LIVE_DEVICE";
}

export function resolveQualityBadge(status: QualityStatus | undefined): ProvenanceKind | null {
  if (status === "SUSPECT") return "QUALITY_SUSPECT";
  if (status === "INVALID") return "QUALITY_INVALID";
  return null;
}

export function getMetricSeverity(
  key: MetricKey,
  value: number | null | undefined,
): "normal" | "warning" | "critical" {
  if (value === null || value === undefined || Number.isNaN(value)) return "normal";
  const spec = METRIC_REGISTRY[key];
  if (
    (spec.criticalHigh !== undefined && value >= spec.criticalHigh) ||
    (spec.criticalLow !== undefined && value <= spec.criticalLow)
  ) {
    return "critical";
  }
  if (
    (spec.warningHigh !== undefined && value >= spec.warningHigh) ||
    (spec.warningLow !== undefined && value <= spec.warningLow)
  ) {
    return "warning";
  }
  return "normal";
}
