import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import {
  VERIFICATION_META,
  type AiPipelineStep,
  type VerificationStatus,
} from "@/api/types";
import { PatchLayerLoader } from "@/components/brand/BrandMotifs";
import { cn } from "@/lib/utils";

interface AiPipelineTrackerProps {
  steps: AiPipelineStep[];
  isRunning: boolean;
  verificationStatus?: VerificationStatus;
  totalDurationMs?: number;
  citationCount?: number;
}

export function AiPipelineTracker({
  steps,
  isRunning,
  verificationStatus,
  totalDurationMs,
  citationCount = 0,
}: AiPipelineTrackerProps) {
  const [expanded, setExpanded] = useState(true);

  // Auto-expand while streaming, auto-collapse into a single compact pill once `done`!
  useEffect(() => {
    if (isRunning) {
      setExpanded(true);
    } else if (verificationStatus) {
      setExpanded(false);
    }
  }, [isRunning, verificationStatus]);

  if (steps.length === 0) return null;

  const vMeta = verificationStatus ? VERIFICATION_META[verificationStatus] : null;
  const durationSec = totalDurationMs ? (totalDurationMs / 1000).toFixed(1) : "--";

  return (
    <div className="rounded-2xl bg-surface border border-hairline shadow-clinical overflow-hidden">
      {/* Compact single-line header / auto-collapsed pill */}
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        className="w-full px-4 py-2.5 flex items-center justify-between gap-3 text-left hover:bg-subtle/50 transition-colors"
      >
        <div className="flex items-center gap-2.5 min-w-0 flex-wrap">
          {isRunning ? (
            <PatchLayerLoader className="w-6 h-6" label="Verify-Before-Emit 正在执行服务端校验..." />
          ) : vMeta ? (
            <>
              {vMeta.tone === "emerald" ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
              ) : vMeta.tone === "amber" || vMeta.tone === "blue" ? (
                <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
              ) : (
                <ShieldAlert className="w-4 h-4 text-red-600 shrink-0" />
              )}
              <span className="text-xs font-semibold text-ink-primary">
                {vMeta.shortLabel}
              </span>
              <span className="text-[11px] text-ink-secondary tabular-nums">
                · 耗时 {durationSec}s · {citationCount} 篇 RAG 文献
              </span>
            </>
          ) : (
            <span className="text-xs font-semibold text-ink-primary">
              Verify-Before-Emit 临床决策管线
            </span>
          )}
        </div>
        <span className="inline-flex items-center gap-1 text-[11px] font-medium text-brand shrink-0">
          <span>{expanded ? "收起过程" : "展开过程与耗时"}</span>
          {expanded ? (
            <ChevronUp className="w-3.5 h-3.5" />
          ) : (
            <ChevronDown className="w-3.5 h-3.5" />
          )}
        </span>
      </button>

      {expanded ? (
        <div className="px-4 pb-3.5 pt-2 border-t border-hairline bg-subtle/35">
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
            {steps.map((step, idx) => (
              <div
                key={step.key}
                className={cn(
                  "rounded-xl border p-2.5 text-xs transition-all",
                  step.status === "running" &&
                    "bg-brand-soft border-brand shadow-sm",
                  step.status === "done" &&
                    "bg-surface border-emerald-200",
                  step.status === "warn" &&
                    "bg-amber-50/70 border-amber-300",
                  step.status === "error" &&
                    "bg-red-50/70 border-red-300",
                  step.status === "pending" &&
                    "bg-subtle/60 border-hairline opacity-65",
                )}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-[10px] font-mono text-ink-secondary">
                    0{idx + 1}
                  </span>
                  {step.status === "running" ? (
                    <Loader2 className="w-3.5 h-3.5 text-brand animate-spin" />
                  ) : step.status === "done" ? (
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />
                  ) : step.status === "warn" ? (
                    <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
                  ) : step.status === "error" ? (
                    <XCircle className="w-3.5 h-3.5 text-red-600" />
                  ) : (
                    <span className="w-2 h-2 rounded-full bg-slate-300" />
                  )}
                </div>
                <div className="font-semibold text-ink-primary mt-1 truncate">
                  {step.label}
                </div>
                <div className="text-[10px] text-ink-secondary mt-0.5 line-clamp-1">
                  {step.sublabel}
                </div>
                {step.durationMs ? (
                  <div className="text-[10px] font-mono text-ink-secondary mt-1 tabular-nums">
                    {step.durationMs} ms
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}
