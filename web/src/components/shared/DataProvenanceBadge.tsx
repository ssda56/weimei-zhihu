import { AlertTriangle, Ban, Clock, Cpu, PencilLine, WifiOff } from "lucide-react";
import { cn } from "@/lib/utils";

export type ProvenanceKind =
  | "LIVE_DEVICE"
  | "HISTORICAL"
  | "SIMULATED"
  | "MODEL_INFERENCE"
  | "MANUAL_ENTRY"
  | "QUALITY_SUSPECT"
  | "QUALITY_INVALID"
  | "DEVICE_OFFLINE";

interface DataProvenanceBadgeProps {
  kind: ProvenanceKind;
  detail?: string;
  size?: "sm" | "md";
  className?: string;
}

const BADGE_META: Record<ProvenanceKind, { label: string; style: string }> = {
  LIVE_DEVICE: {
    label: "实时采集",
    style: "bg-teal-50 text-teal-700 border border-teal-200",
  },
  HISTORICAL: {
    label: "历史记录",
    style: "bg-slate-100 text-slate-600 border border-slate-200",
  },
  SIMULATED: {
    label: "模拟演示",
    style: "bg-violet-50 text-violet-700 border border-dashed border-violet-400",
  },
  MODEL_INFERENCE: {
    label: "模型推演",
    style: "bg-indigo-50 text-indigo-700 border border-indigo-200",
  },
  MANUAL_ENTRY: {
    label: "人工测量",
    style: "bg-slate-50 text-slate-600 border border-slate-200",
  },
  QUALITY_SUSPECT: {
    label: "待核验",
    style: "bg-amber-50 text-amber-700 border border-amber-300",
  },
  QUALITY_INVALID: {
    label: "无效数据",
    style: "bg-slate-100 text-slate-400 border border-slate-200",
  },
  DEVICE_OFFLINE: {
    label: "已离线",
    style: "bg-slate-100 text-slate-500 border border-slate-200",
  },
};

export function DataProvenanceBadge({
  kind,
  detail,
  size = "sm",
  className,
}: DataProvenanceBadgeProps) {
  const meta = BADGE_META[kind];
  const iconCls = size === "sm" ? "w-3 h-3" : "w-3.5 h-3.5";

  return (
    <span
      title={detail ?? meta.label}
      className={cn(
        "inline-flex items-center gap-1 rounded-full font-medium whitespace-nowrap select-none",
        size === "sm" ? "px-2 py-0.5 text-[11px]" : "px-2.5 py-1 text-xs",
        meta.style,
        className,
      )}
    >
      {kind === "LIVE_DEVICE" && <span className="w-1.5 h-1.5 rounded-full bg-teal-500" />}
      {kind === "HISTORICAL" && <Clock className={iconCls} />}
      {kind === "MODEL_INFERENCE" && <Cpu className={iconCls} />}
      {kind === "MANUAL_ENTRY" && <PencilLine className={iconCls} />}
      {kind === "QUALITY_SUSPECT" && <AlertTriangle className={iconCls} />}
      {kind === "QUALITY_INVALID" && <Ban className={iconCls} />}
      {kind === "DEVICE_OFFLINE" && <WifiOff className={iconCls} />}
      <span>{meta.label}</span>
      {detail && kind === "MODEL_INFERENCE" ? (
        <span className="opacity-70 font-mono text-[10px]">· {detail}</span>
      ) : null}
    </span>
  );
}
