import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Info,
  ShieldAlert,
  ShieldOff,
} from "lucide-react";
import {
  VERIFICATION_FAILURE_CATEGORY_LABELS,
  VERIFICATION_META,
  VERIFICATION_TASK_STATUS_LABELS,
  type VerificationResult,
  type VerificationTaskCheck,
} from "@/api/types";
import { cn } from "@/lib/utils";

const TASK_STATUS_STYLES: Record<VerificationTaskCheck["status"], string> = {
  READY: "bg-emerald-50 text-emerald-700",
  LIMITED: "bg-amber-50 text-amber-700",
  INSUFFICIENT: "bg-red-50 text-red-700",
};

export function VerificationBanner({
  verification,
  defaultExpanded = false,
}: {
  verification: VerificationResult;
  defaultExpanded?: boolean;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const meta = VERIFICATION_META[verification.status];
  // Title and reason come from the same verification payload, so they cannot disagree.
  const headline = verification.headline?.trim() || meta.label;
  // A passed result never carries a failure category chip.
  const category = verification.status === "passed" ? null : verification.failureCategory;
  const categoryLabel = category ? VERIFICATION_FAILURE_CATEGORY_LABELS[category] : null;
  const engine = verification.engineUsed?.trim();
  const fallback = verification.fallbackReason?.trim();
  const layer4Blocked = verification.layers.some((l) => l.layer === 4 && !l.passed);
  const missingTitle =
    verification.status === "partial"
      ? "缺失数据清单（部分分析受限项）"
      : layer4Blocked
        ? "缺失数据清单（第 4 层门禁拦截）"
        : "缺失数据清单";

  const toneStyles: Record<typeof meta.tone, string> = {
    emerald: "bg-emerald-50/80 border-emerald-200 text-emerald-900",
    amber: "bg-amber-50/80 border-amber-200 text-amber-900",
    blue: "bg-blue-50/80 border-blue-200 text-blue-900",
    red: "bg-red-50/80 border-red-200 text-red-900",
    slate: "bg-slate-100/90 border-slate-300 text-slate-800",
  };

  return (
    <div className={cn("rounded-xl border overflow-hidden", toneStyles[meta.tone])}>
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        className="w-full px-3.5 py-2.5 flex items-center justify-between gap-3 text-left"
      >
        <div className="flex items-start gap-2 min-w-0">
          {meta.tone === "emerald" ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
          ) : meta.tone === "amber" ? (
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          ) : meta.tone === "blue" ? (
            <Info className="w-4 h-4 text-blue-600 shrink-0 mt-0.5" />
          ) : meta.tone === "red" ? (
            <ShieldAlert className="w-4 h-4 text-red-600 shrink-0 mt-0.5" />
          ) : (
            <ShieldOff className="w-4 h-4 text-slate-500 shrink-0 mt-0.5" />
          )}
          <div className="min-w-0">
            <div className="text-xs font-bold flex items-center gap-2 flex-wrap">
              <span>{headline}</span>
              {categoryLabel ? (
                <span className="px-1.5 py-0.2 rounded bg-white/70 text-[10px] font-medium">
                  原因类别：{categoryLabel}
                </span>
              ) : null}
              {verification.repairRetryCount > 0 ? (
                <span className="px-1.5 py-0.2 rounded bg-white/70 text-[10px] font-medium">
                  已静默重试 {verification.repairRetryCount} 次
                </span>
              ) : null}
            </div>
            <p className="text-[11px] opacity-85 mt-0.5 leading-relaxed">
              {verification.summaryNote}
            </p>
            {engine || fallback ? (
              <p className="text-[11px] opacity-85 mt-0.5 leading-relaxed">
                {engine ? `校验引擎：${engine}` : ""}
                {engine && fallback ? " · " : ""}
                {fallback ? `降级说明：${fallback}` : ""}
              </p>
            ) : null}
          </div>
        </div>
        <span className="inline-flex items-center gap-1 text-[11px] font-medium shrink-0">
          <span>检查明细</span>
          {expanded ? (
            <ChevronUp className="w-3.5 h-3.5" />
          ) : (
            <ChevronDown className="w-3.5 h-3.5" />
          )}
        </span>
      </button>

      {expanded ? (
        <div className="px-3.5 pb-3.5 pt-2.5 bg-surface/95 border-t border-hairline text-ink-primary space-y-2.5">
          {verification.corrections && verification.corrections.length > 0 ? (
            <div className="rounded-lg bg-blue-50/70 border border-blue-200 p-2.5 text-xs space-y-1">
              <div className="font-semibold text-blue-900">自动安全修正明细</div>
              <ul className="list-disc pl-4 space-y-0.5 text-[11px] text-blue-800">
                {verification.corrections.map((c, idx) => (
                  <li key={idx}>{c}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {verification.missingDataItems && verification.missingDataItems.length > 0 ? (
            <div className="rounded-lg bg-red-50/70 border border-red-200 p-2.5 text-xs space-y-1">
              <div className="font-semibold text-red-900">{missingTitle}</div>
              <ul className="list-disc pl-4 space-y-0.5 text-[11px] text-red-800">
                {verification.missingDataItems.map((m, idx) => (
                  <li key={idx}>{m}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {verification.taskChecks && verification.taskChecks.length > 0 ? (
            <div className="rounded-lg bg-subtle/70 border border-hairline p-2.5 text-xs space-y-1">
              <div className="font-semibold text-ink-primary">分项数据充分性</div>
              <ul className="space-y-1 text-[11px]">
                {verification.taskChecks.map((t, idx) => (
                  <li
                    key={t.taskKey || idx}
                    className="flex flex-wrap items-baseline gap-1.5"
                  >
                    <span
                      className={cn(
                        "px-1.5 py-0.5 rounded font-semibold text-[10px]",
                        TASK_STATUS_STYLES[t.status],
                      )}
                    >
                      {VERIFICATION_TASK_STATUS_LABELS[t.status]}
                    </span>
                    <span className="font-medium">{t.label}</span>
                    {t.detail ? (
                      <span className="text-ink-secondary">{t.detail}</span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="overflow-x-auto">
            <table className="w-full text-left text-[11px] border-collapse">
              <thead>
                <tr className="border-b border-hairline text-ink-secondary">
                  <th className="py-1.5 pr-3">校验层</th>
                  <th className="py-1.5 pr-3">结果</th>
                  <th className="py-1.5">审计明细</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {verification.layers.map((layer) => (
                  <tr key={layer.layer}>
                    <td className="py-1.5 pr-3 font-medium whitespace-nowrap">
                      L{layer.layer} · {layer.name}
                    </td>
                    <td className="py-1.5 pr-3 whitespace-nowrap">
                      <span
                        className={cn(
                          "px-1.5 py-0.5 rounded font-semibold text-[10px]",
                          layer.passed
                            ? "bg-emerald-50 text-emerald-700"
                            : "bg-red-50 text-red-700",
                        )}
                      >
                        {layer.statusLabel}
                      </span>
                    </td>
                    <td className="py-1.5 text-ink-secondary">{layer.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </div>
  );
}
