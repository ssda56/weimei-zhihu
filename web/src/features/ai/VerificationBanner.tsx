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
import { VERIFICATION_META, type VerificationResult } from "@/api/types";
import { cn } from "@/lib/utils";

export function VerificationBanner({
  verification,
  defaultExpanded = false,
}: {
  verification: VerificationResult;
  defaultExpanded?: boolean;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const meta = VERIFICATION_META[verification.status];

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
              <span>{meta.label}</span>
              <span className="font-mono text-[10px] opacity-75 uppercase">
                ({verification.status})
              </span>
              {verification.repairRetryCount > 0 ? (
                <span className="px-1.5 py-0.2 rounded bg-white/70 text-[10px] font-medium">
                  已静默重试 {verification.repairRetryCount} 次
                </span>
              ) : null}
            </div>
            <p className="text-[11px] opacity-85 mt-0.5 leading-relaxed">
              {verification.summaryNote}
            </p>
          </div>
        </div>
        <span className="inline-flex items-center gap-1 text-[11px] font-medium shrink-0">
          <span>五层审计</span>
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
              <div className="font-semibold text-red-900">缺失数据清单（第 4 层门禁拦截）</div>
              <ul className="list-disc pl-4 space-y-0.5 text-[11px] text-red-800">
                {verification.missingDataItems.map((m, idx) => (
                  <li key={idx}>{m}</li>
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
