import { AlertTriangle, Ban, Clock, Cpu, Layers, PencilLine, WifiOff } from "lucide-react";
import { cn } from "@/lib/utils";

export type ProvenanceKind =
  | "LIVE_DEVICE"
  | "HISTORICAL"
  | "SIMULATED"
  | "MIXED"
  | "MODEL_INFERENCE"
  | "MANUAL_ENTRY"
  | "QUALITY_SUSPECT"
  | "QUALITY_INVALID"
  | "DEVICE_OFFLINE";

interface DataProvenanceBadgeProps {
  kind: ProvenanceKind;
  detail?: string;
  size?: "sm" | "md";
  theme?: "light" | "roadshow-dark";
  className?: string;
}

const BADGE_META: Record<
  ProvenanceKind,
  { label: string; lightStyle: string; darkStyle: string }
> = {
  LIVE_DEVICE: {
    label: "实时采集",
    lightStyle: "bg-teal-50 text-teal-700 border border-teal-200",
    darkStyle: "bg-teal-950/70 text-teal-300 border border-teal-500/40",
  },
  HISTORICAL: {
    label: "历史记录",
    lightStyle: "bg-slate-100 text-slate-600 border border-slate-200",
    darkStyle: "bg-slate-800/70 text-slate-300 border border-slate-600/50",
  },
  SIMULATED: {
    label: "模拟演示",
    lightStyle: "bg-violet-50 text-violet-700 border border-dashed border-violet-400",
    darkStyle: "bg-violet-950/60 text-violet-300 border border-dashed border-violet-400/60",
  },
  MIXED: {
    label: "混合来源",
    lightStyle: "bg-amber-50 text-amber-800 border border-dashed border-amber-400",
    darkStyle: "bg-amber-950/60 text-amber-300 border border-dashed border-amber-400/60",
  },
  MODEL_INFERENCE: {
    label: "模型推演",
    lightStyle: "bg-indigo-50 text-indigo-700 border border-indigo-200",
    darkStyle: "bg-indigo-950/70 text-indigo-300 border border-indigo-400/40",
  },
  MANUAL_ENTRY: {
    label: "人工测量",
    lightStyle: "bg-slate-50 text-slate-600 border border-slate-200",
    darkStyle: "bg-slate-800/70 text-slate-300 border border-slate-500/40",
  },
  QUALITY_SUSPECT: {
    label: "待核验",
    lightStyle: "bg-amber-50 text-amber-700 border border-amber-300",
    darkStyle: "bg-amber-950/70 text-amber-300 border border-amber-500/50",
  },
  QUALITY_INVALID: {
    label: "无效数据",
    lightStyle: "bg-slate-100 text-slate-400 border border-slate-200",
    darkStyle: "bg-slate-900/80 text-slate-400 border border-slate-700/60",
  },
  DEVICE_OFFLINE: {
    label: "已离线",
    lightStyle: "bg-slate-100 text-slate-500 border border-slate-200",
    darkStyle: "bg-slate-900/80 text-slate-400 border border-slate-700/60",
  },
};

export function getProvenanceLabel(kind: ProvenanceKind): string {
  return BADGE_META[kind].label;
}

export function DataProvenanceBadge({
  kind,
  detail,
  size = "sm",
  theme = "light",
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
        theme === "roadshow-dark" ? meta.darkStyle : meta.lightStyle,
        className,
      )}
    >
      {kind === "LIVE_DEVICE" && (
        <span className="w-1.5 h-1.5 rounded-full bg-teal-400" />
      )}
      {kind === "HISTORICAL" && <Clock className={iconCls} />}
      {kind === "MIXED" && <Layers className={iconCls} />}
      {kind === "MODEL_INFERENCE" && <Cpu className={iconCls} />}
      {kind === "MANUAL_ENTRY" && <PencilLine className={iconCls} />}
      {kind === "QUALITY_SUSPECT" && <AlertTriangle className={iconCls} />}
      {kind === "QUALITY_INVALID" && <Ban className={iconCls} />}
      {kind === "DEVICE_OFFLINE" && <WifiOff className={iconCls} />}
      <span>{meta.label}</span>
      {detail && kind === "MODEL_INFERENCE" ? (
        <span className="opacity-75 font-mono text-[10px]">· {detail}</span>
      ) : null}
    </span>
  );
}
