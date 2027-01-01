import { Trash2 } from "lucide-react";
import {
  limitedScopeLabel,
  VERIFICATION_META,
  type AiReport,
  type LiteratureCitation,
} from "@/api/types";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button, Dialog } from "@/components/ui/Primitives";
import { formatFullDateTime } from "@/lib/formatters";
import { cn } from "@/lib/utils";

export interface ReportNotice {
  tone: "success" | "warning";
  text: string;
}

interface WoundAiReportsTabProps {
  aiReports: AiReport[];
  expandedReportId: number | null;
  deletingReport: boolean;
  reportNotice: ReportNotice | null;
  onToggleExpand: (reportId: number | null) => void;
  onRequestDelete: (report: AiReport) => void;
  onCitationClick: (citation: LiteratureCitation) => void;
}

function ReportRiskBadge({ report }: { report: AiReport }) {
  if (report.infectionRiskScore === null) {
    return (
      <span
        title={report.riskScoreUnavailableReason ?? "暂无有效动力学评估"}
        className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-600 border border-slate-200"
      >
        暂无风险评估（数据不足）
      </span>
    );
  }
  const score = report.infectionRiskScore;
  return (
    <span
      className={cn(
        "px-2 py-0.5 rounded-full text-[11px] font-semibold tabular-nums border",
        score >= 68
          ? "bg-red-50 text-red-700 border-red-200"
          : score >= 40
            ? "bg-amber-50 text-amber-700 border-amber-200"
            : "bg-emerald-50 text-emerald-700 border-emerald-200",
      )}
    >
      风险评分 {score} 分
    </span>
  );
}

export function WoundAiReportsTab({
  aiReports,
  expandedReportId,
  deletingReport,
  reportNotice,
  onToggleExpand,
  onRequestDelete,
  onCitationClick,
}: WoundAiReportsTabProps) {
  return (
    <div className="space-y-3">
      {reportNotice ? (
        <div
          role="status"
          className={cn(
            "rounded-xl border px-3.5 py-2 text-xs font-medium",
            reportNotice.tone === "success"
              ? "bg-emerald-50 border-emerald-200 text-emerald-800"
              : "bg-amber-50 border-amber-200 text-amber-800",
          )}
        >
          {reportNotice.text}
        </div>
      ) : null}

      {aiReports.length === 0 ? (
        <p className="py-4 text-center text-xs text-ink-secondary">
          暂无已归档 AI 临床分析报告。
        </p>
      ) : null}

      {aiReports.map((rep) => {
        const expanded = expandedReportId === rep.id;
        const vMeta = VERIFICATION_META[rep.verification.status];
        return (
          <div
            key={rep.id}
            className="rounded-xl bg-subtle/50 border border-hairline p-3.5 space-y-2.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs font-bold text-ink-primary">
                  AI 临床分析报告 #{rep.id}
                </span>
                <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-surface border border-hairline text-ink-primary">
                  {vMeta.label}
                </span>
                <ReportRiskBadge report={rep} />
                <span className="text-[11px] text-ink-secondary font-mono">{rep.modelUsed}</span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] text-ink-secondary tabular-nums">
                  {formatFullDateTime(rep.createdAt)}
                </span>
                <Button
                  size="xs"
                  variant="outline"
                  onClick={() => onToggleExpand(expanded ? null : rep.id)}
                >
                  {expanded ? "收起明细" : "展开完整报告与五层校验"}
                </Button>
                <Button
                  size="xs"
                  variant="outline"
                  className="border-red-200 text-red-600 hover:bg-red-50"
                  disabled={deletingReport}
                  onClick={() => onRequestDelete(rep)}
                  aria-label={`删除 AI 临床分析报告 #${rep.id}`}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>删除</span>
                </Button>
              </div>
            </div>
            {expanded ? (
              <div className="pt-2 border-t border-hairline space-y-3">
                <SafeMarkdown
                  content={rep.summaryMd}
                  citations={rep.citations}
                  onCitationClick={onCitationClick}
                />
                {rep.citations
                  .filter((c) => c.sourceRemoved || limitedScopeLabel(c.contentScope))
                  .map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      className="block text-left rounded-lg bg-amber-50 text-amber-800 px-2 py-1 text-xs"
                      onClick={() => onCitationClick(c)}
                    >
                      [{c.id}]{" "}
                      {[c.title, limitedScopeLabel(c.contentScope), c.sourceRemoved && "已移出"]
                        .filter(Boolean)
                        .join(" · ")}
                    </button>
                  ))}
                <div className="grid grid-cols-1 sm:grid-cols-5 gap-2">
                  {rep.verification.layers.map((layer) => (
                    <div
                      key={layer.layer}
                      className="rounded-lg bg-surface border border-hairline p-2 text-[11px]"
                    >
                      <div className="font-semibold text-ink-primary">
                        L{layer.layer} · {layer.name}
                      </div>
                      <div
                        className={cn(
                          "text-[10px] font-semibold mt-0.5",
                          layer.passed ? "text-emerald-600" : "text-amber-600",
                        )}
                      >
                        {layer.statusLabel}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

export function DeleteAiReportDialog({
  report,
  deleting,
  error,
  onCancel,
  onConfirm,
}: {
  report: AiReport | null;
  deleting: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  if (!report) return null;
  const heading =
    report.summaryMd.split("\n")[0]?.replace(/[#*`]/g, "").trim() || `报告 #${report.id}`;

  return (
    <Dialog
      open
      closeDisabled={deleting}
      onClose={onCancel}
      title="删除已归档 AI 报告？"
      description={`AI 临床分析报告 #${report.id}`}
    >
      <div className="space-y-3 text-sm leading-relaxed">
        <p>
          将永久删除该份已归档报告
          <strong className="break-words">《{heading}》。</strong>
        </p>
        <p className="rounded-xl p-3 bg-red-50 text-red-800">
          <strong>删除后无法恢复。</strong>
          仅删除这条已归档报告，不改动原始 AI 会话消息及其他报告。
        </p>
        {error ? (
          <p role="alert" className="rounded-xl p-3 bg-red-50 text-red-800">
            {error}
          </p>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" disabled={deleting} onClick={onCancel}>
            取消
          </Button>
          <Button
            variant="outline"
            className="border-red-200 text-red-600 hover:bg-red-50"
            disabled={deleting}
            onClick={onConfirm}
          >
            <Trash2 className="w-4 h-4" />
            {deleting ? "正在删除…" : "确认删除报告"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
