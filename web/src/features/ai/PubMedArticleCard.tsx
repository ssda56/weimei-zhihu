import { RotateCcw } from "lucide-react";
import {
  PUBMED_STUDY_TYPE_LABELS,
  PUBMED_TAG_LABELS,
  PUBMED_LOCAL_STATUS_LABELS,
  EVIDENCE_LEVEL_LABELS,
  SOURCE_TYPE_LABELS,
  type PubMedSearchItem,
  type PubMedImportRequestItem,
} from "@/api/types";
import { Button } from "@/components/ui/Primitives";
import { AcademicLinks, Bibliography, EvidenceScope } from "./AcademicInfo";

export function canImport(a: PubMedSearchItem) {
  return a.localStatus === "NOT_IMPORTED" || a.localStatus === "UPGRADABLE_ABSTRACT";
}
export function suggestion(a: PubMedSearchItem): PubMedImportRequestItem {
  return {
    pmid: a.pmid,
    sourceType: a.suggestedSourceType,
    evidenceLevel: a.suggestedEvidenceLevel,
    woundTags: a.suggestedWoundTags,
    allowContentUpgrade: true,
  };
}

export function PubMedArticleCard({
  article: a,
  review,
  change,
  checked,
  toggle,
  submit,
  restore,
}: {
  article: PubMedSearchItem;
  review: PubMedImportRequestItem;
  change: (v: PubMedImportRequestItem) => void;
  checked: boolean;
  toggle: () => void;
  submit: () => void;
  restore: (id: number) => void;
}) {
  const eligible = canImport(a);
  const upgrade = a.localStatus === "UPGRADABLE_ABSTRACT";
  const tags = review.woundTags ?? [];
  return (
    <article className="rounded-xl border border-hairline bg-surface p-3 flex gap-3">
      <input
        type="checkbox"
        aria-label={"选择 PMID " + a.pmid}
        checked={checked}
        disabled={!eligible}
        onChange={toggle}
        className="self-start mt-1"
      />
      <div className="space-y-2 min-w-0 flex-1">
        <div className="flex gap-2 justify-between items-start">
          <h4 className="font-semibold leading-relaxed text-sm [overflow-wrap:anywhere]">
            {a.title}
          </h4>
          <span className="shrink-0 rounded-full bg-brand-soft text-brand px-2 py-1">
            {PUBMED_LOCAL_STATUS_LABELS[a.localStatus] ?? "状态待核对"}
          </span>
        </div>
        <Bibliography article={a} />
        <div className="flex gap-2 flex-wrap items-center">
          <span className="text-blue-800 bg-blue-50 rounded-lg px-2 py-1">
            {PUBMED_STUDY_TYPE_LABELS[a.studyTypeCode] ?? "其他研究"}
          </span>
          <EvidenceScope scope={a.localContentScope} />
          {eligible && (
            <span className="text-amber-800">
              {a.fulltextAvailable
                ? "可能提供开放全文，实际范围以导入结果为准"
                : a.abstract
                  ? "预计仅摘要入库 · 不含全文方法与完整数据"
                  : "预计仅保存题录信息，不含摘要与全文"}
            </span>
          )}
        </div>
        {eligible && (
          <div className="rounded-lg p-2 bg-subtle space-y-2">
            <div className="flex gap-3 flex-wrap items-center [&_select]:ml-1 [&_select]:bg-white [&_select]:rounded-lg [&_select]:border [&_select]:border-hairline [&_select]:p-1">
              <label>
                文献类型
                <select
                  value={review.sourceType ?? ""}
                  onChange={(e) =>
                    change({
                      ...review,
                      sourceType: e.target.value as PubMedImportRequestItem["sourceType"],
                    })
                  }
                >
                  {Object.entries(SOURCE_TYPE_LABELS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                证据等级
                <select
                  value={review.evidenceLevel ?? ""}
                  onChange={(e) =>
                    change({
                      ...review,
                      evidenceLevel: e.target.value as PubMedImportRequestItem["evidenceLevel"],
                    })
                  }
                >
                  {Object.entries(EVIDENCE_LEVEL_LABELS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <span className="text-ink-secondary" title={a.cautionNote}>
                自动建议仅供参考，请结合方法学质量复核
              </span>
            </div>
            <div className="flex gap-2 items-center flex-wrap">
              适用创面与主题
              {Object.entries(PUBMED_TAG_LABELS).map(([k, v]) => (
                <label key={k} className="inline-flex gap-1 items-center">
                  <input
                    type="checkbox"
                    checked={tags.includes(k)}
                    onChange={(e) =>
                      change({
                        ...review,
                        woundTags: e.target.checked ? [...tags, k] : tags.filter((t) => t !== k),
                      })
                    }
                  />
                  {v}
                </label>
              ))}
            </div>
          </div>
        )}
        {a.abstract ? (
          <details>
            <summary className="cursor-pointer text-brand">摘要预览</summary>
            <p className="leading-relaxed mt-2 whitespace-pre-line break-words">{a.abstract}</p>
          </details>
        ) : (
          <p className="text-ink-secondary">未提供摘要</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <AcademicLinks article={a} />
          <div className="ml-auto">
            {eligible && (
              <Button size="xs" variant="secondary" onClick={submit}>
                {upgrade ? "升级全文" : "导入"}
              </Button>
            )}
            {a.localStatus === "IN_TRASH" &&
              (a.localDocId ? (
                <Button size="xs" variant="secondary" onClick={() => restore(a.localDocId!)}>
                  <RotateCcw size={14} />
                  从回收站恢复
                </Button>
              ) : (
                <span>请在知识库回收站核对文献</span>
              ))}
          </div>
        </div>
      </div>
    </article>
  );
}
