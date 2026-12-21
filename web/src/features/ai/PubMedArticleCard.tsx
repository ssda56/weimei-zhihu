import { RotateCcw } from "lucide-react";
import {
  PUBMED_STUDY_TYPE_LABELS,
  PUBMED_TAG_LABELS,
  PUBMED_LOCAL_STATUS_LABELS,
  EVIDENCE_LEVEL_LABELS,
  SOURCE_TYPE_LABELS,
  type PubMedSearchItem,
  type PubMedImportMode,
  type PubMedImportRequestItem,
} from "@/api/types";
import { Button } from "@/components/ui/Primitives";
import { AcademicLinks, Bibliography, EvidenceScope } from "./AcademicInfo";

function unavailable(a: PubMedSearchItem) {
  return a.fulltextStatus === "ABSTRACT_ONLY" || a.fulltextStatus === "METADATA_ONLY";
}

export function canImport(a: PubMedSearchItem, mode: PubMedImportMode) {
  if (a.localStatus !== "NOT_IMPORTED") return false;
  if (mode === "ABSTRACT_ONLY") return !!a.abstract.trim();
  return mode !== "FULLTEXT_ONLY" || !unavailable(a);
}

function FulltextBadge({
  article,
  checking,
  verify,
}: {
  article: PubMedSearchItem;
  checking: boolean;
  verify: () => void;
}) {
  const pill = "inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-[11px] font-medium";
  const dot = "h-1.5 w-1.5 shrink-0 rounded-full bg-current";
  switch (article.fulltextStatus) {
    case "VERIFIED":
      return (
        <span
          className={
            pill + " bg-brand-soft text-emerald-800 [[data-theme=roadshow-dark]_&]:text-brand"
          }
        >
          <span className={dot} />
          已验证可获取全文
        </span>
      );
    case "UNVERIFIED":
      return (
        <button
          type="button"
          onClick={verify}
          disabled={checking}
          aria-busy={checking}
          title="通过补充渠道核验全文"
          className={
            pill +
            " bg-blue-50 text-blue-800 hover:bg-blue-100 [[data-theme=roadshow-dark]_&]:bg-blue-950 [[data-theme=roadshow-dark]_&]:text-blue-200 focus-visible:ring-2"
          }
        >
          <span className={dot} />
          {checking ? "核验中…" : "存在全文链接，待验证"}
        </button>
      );
    case "ABSTRACT_ONLY":
      return (
        <span
          className={
            pill +
            " bg-amber-50 text-amber-900 [[data-theme=roadshow-dark]_&]:bg-amber-950 [[data-theme=roadshow-dark]_&]:text-amber-200"
          }
        >
          <span className={dot + " text-amber-500"} />
          仅摘要可用
        </span>
      );
    case "METADATA_ONLY":
      return <span className="text-ink-secondary">预计仅保存题录信息，不含摘要与全文</span>;
  }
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
  mode,
  checking,
  verify,
  review,
  change,
  checked,
  toggle,
  submit,
  restore,
}: {
  article: PubMedSearchItem;
  mode: PubMedImportMode;
  checking: boolean;
  verify: () => void;
  review: PubMedImportRequestItem;
  change: (v: PubMedImportRequestItem) => void;
  checked: boolean;
  toggle: () => void;
  submit: () => void;
  restore: (id: number) => void;
}) {
  const selectable = canImport(a, mode);
  const abstractRecord =
    a.localStatus === "UPGRADABLE_ABSTRACT" ||
    (a.localStatus === "IN_LIBRARY" &&
      a.localContentScope === "ABSTRACT_ONLY" &&
      a.fulltextStatus === "VERIFIED");
  const metadataRecord =
    a.localStatus === "UPGRADABLE_METADATA" ||
    (a.localStatus === "IN_LIBRARY" && a.localContentScope === "METADATA_ONLY");
  // Existing behaviour: an abstract record gains full text. A metadata-only record gains
  // full text too when this article has one, otherwise it can still gain the abstract.
  const fulltextUpgrade =
    mode !== "ABSTRACT_ONLY" && !unavailable(a) && (abstractRecord || metadataRecord);
  // "Full text only" must never be answered with an abstract-only upgrade.
  const abstractUpgrade =
    metadataRecord &&
    !fulltextUpgrade &&
    mode !== "FULLTEXT_ONLY" &&
    !!a.abstract.trim();
  const upgrade = fulltextUpgrade || abstractUpgrade;
  const eligible = selectable || upgrade;
  const localStatus = fulltextUpgrade
    ? "UPGRADABLE_ABSTRACT"
    : a.localStatus === "UPGRADABLE_ABSTRACT"
      ? "IN_LIBRARY"
      : a.localStatus;
  const tags = review.woundTags ?? [];
  return (
    <article className="rounded-xl border border-hairline bg-surface p-3 flex gap-3">
      <input
        type="checkbox"
        aria-label={"选择 PMID " + a.pmid}
        checked={checked}
        disabled={!selectable}
        onChange={toggle}
        className="self-start mt-1"
      />
      <div className="space-y-2 min-w-0 flex-1">
        <div className="flex gap-2 justify-between items-start">
          <h4 className="font-semibold leading-relaxed text-sm [overflow-wrap:anywhere]">
            {a.title}
          </h4>
          <span className="shrink-0 rounded-full bg-brand-soft text-brand px-2 py-1">
            {PUBMED_LOCAL_STATUS_LABELS[localStatus] ?? "状态待核对"}
          </span>
        </div>
        <Bibliography article={a} />
        <div className="flex gap-2 flex-wrap items-center">
          <span className="text-blue-800 bg-blue-50 rounded-lg px-2 py-1">
            {PUBMED_STUDY_TYPE_LABELS[a.studyTypeCode] ?? "其他研究"}
          </span>
          <EvidenceScope scope={a.localContentScope} />
          <FulltextBadge article={a} checking={checking} verify={verify} />
          {!eligible && a.localStatus === "NOT_IMPORTED" && (
            <span className="text-ink-secondary">
              {mode === "FULLTEXT_ONLY" ? "不符合仅全文入库条件" : "缺少摘要，无法按此模式导入"}
            </span>
          )}
          {!eligible && metadataRecord && (
            <span className="text-ink-secondary">
              {mode === "FULLTEXT_ONLY" && a.abstract.trim()
                ? "仅全文模式下不可升级为摘要"
                : "当前没有可升级的摘要或全文"}
            </span>
          )}
        </div>
        {eligible && (
          <div className="rounded-lg p-2 bg-subtle space-y-2">
            <div className="flex gap-3 flex-wrap items-center [&_select]:ml-1 [&_select]:bg-surface [&_select]:rounded-lg [&_select]:border [&_select]:border-hairline [&_select]:p-1">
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
                {upgrade ? (fulltextUpgrade ? "升级全文" : "升级摘要") : "导入"}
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
