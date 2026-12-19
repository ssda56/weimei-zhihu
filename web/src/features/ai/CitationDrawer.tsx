import { BookOpen, CheckCircle2, FileText } from "lucide-react";
import { EVIDENCE_LEVEL_LABELS, SOURCE_TYPE_LABELS, type LiteratureCitation } from "@/api/types";
import { AcademicLinks, Bibliography, EvidenceScope } from "./AcademicInfo";
import { Sheet } from "@/components/ui/Primitives";

export function CitationDrawer({
  citation,
  onClose,
}: {
  citation: LiteratureCitation | null;
  onClose: () => void;
}) {
  const renderHighlightedExcerpt = (excerpt: string, highlight: string) => {
    if (!highlight || !excerpt.includes(highlight)) {
      return <span>{excerpt}</span>;
    }
    const idx = excerpt.indexOf(highlight);
    const before = excerpt.slice(0, idx);
    const after = excerpt.slice(idx + highlight.length);
    return (
      <>
        <span>{before}</span>
        <mark className="bg-emerald-200/80 text-ink-primary px-1 rounded">{highlight}</mark>
        <span>{after}</span>
      </>
    );
  };

  return (
    <Sheet
      open={citation !== null}
      onClose={onClose}
      title={citation ? `文献原文溯源 [${citation.id}]` : "文献原文溯源"}
      description="文献原文片段与支持结论"
    >
      {citation ? (
        <div className="space-y-4 text-xs">
          <div className="rounded-2xl bg-subtle/70 border border-hairline p-4 space-y-2">
            <div className="flex items-center gap-2 flex-wrap">
              {citation.sourceRemoved && (
                <span className="rounded-full bg-amber-50 text-amber-800 border border-amber-200 px-2 py-0.5">
                  {citation.sourceStatusLabel || "原文献已移出知识库"}
                </span>
              )}
              <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200 font-semibold text-[10px]">
                {EVIDENCE_LEVEL_LABELS[citation.evidenceLevel] ?? "证据等级未标注"}
              </span>
              <span className="px-2 py-0.5 rounded-full bg-surface border border-hairline text-ink-secondary font-medium text-[10px]">
                {SOURCE_TYPE_LABELS[citation.sourceType] ?? "其他文献"}
              </span>
            </div>
            {citation.sourceRemoved && (
              <p className="text-ink-secondary leading-relaxed">
                当前展示为生成历史报告时归档的文献摘录快照，原文已从当前知识库移出，历史结论与校验记录保持不变。
              </p>
            )}
            <h4 className="text-sm font-bold text-ink-primary leading-snug">{citation.title}</h4>
            <Bibliography article={citation} full />
            <EvidenceScope scope={citation.contentScope} detail />
            <AcademicLinks article={citation} />
            {(citation.sectionTitle || citation.pageRef) && (
              <div className="text-[11px] text-ink-secondary flex items-center gap-2">
                <BookOpen className="w-3.5 h-3.5 text-brand" />
                <span>{[citation.sectionTitle, citation.pageRef].filter(Boolean).join(" · ")}</span>
              </div>
            )}
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-ink-primary inline-flex items-center gap-1.5">
                <FileText className="w-3.5 h-3.5 text-brand" />
                文献摘录
              </span>
              <span className="font-mono text-[11px] text-brand tabular-nums">
                相关性 {(citation.relevanceScore * 100).toFixed(1)}%
              </span>
            </div>
            <div className="rounded-2xl bg-surface border border-hairline p-4 text-sm text-ink-primary leading-relaxed shadow-sm">
              {renderHighlightedExcerpt(citation.excerpt, citation.highlightedText)}
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="font-semibold text-ink-primary">文献核心支持结论</div>
            <div className="space-y-1.5">
              {citation.supportedAssertions.map((a, idx) => (
                <div
                  key={idx}
                  className="rounded-xl bg-emerald-50/70 border border-emerald-200 px-3 py-2 text-emerald-900 flex items-center gap-2"
                >
                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                  <span>{a}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : null}
    </Sheet>
  );
}
