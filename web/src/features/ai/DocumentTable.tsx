import { AcademicLinks, Bibliography } from "./AcademicInfo";
import { RotateCcw, Trash2 } from "lucide-react";
import {
  CONTENT_SCOPE_LABELS,
  DOC_STATUS_LABELS,
  EVIDENCE_LEVEL_LABELS,
  SOURCE_ORIGIN_LABELS,
  SOURCE_TYPE_LABELS,
  VECTOR_STATUS_LABELS,
  type KnowledgeDocument as Doc,
} from "@/api/types";
import { Button } from "@/components/ui/Primitives";
import { formatFullDateTime } from "@/lib/formatters";

export type Removal = { kind: "single" | "batch" | "permanent"; docs: Doc[] };

export function DocumentTable({
  docs,
  doctor,
  trash,
  selected,
  select,
  confirm,
  restore,
  restoring,
}: {
  docs: Doc[];
  doctor: boolean;
  trash: boolean;
  selected: number[];
  select: (ids: number[]) => void;
  confirm: (action: Removal) => void;
  restore: (doc: Doc) => void;
  restoring?: number;
}) {
  const selectable = doctor && !trash;
  const all = docs.length > 0 && selected.length === docs.length;
  return (
    <>
      {selectable && selected.length > 0 && (
        <div className="flex flex-wrap gap-2 items-center text-xs bg-subtle rounded-xl p-2">
          <span className="mr-auto">已选 {selected.length} 篇</span>
          <Button
            variant="outline"
            size="xs"
            className="border-red-200 text-red-600 hover:bg-red-50"
            onClick={() =>
              confirm({ kind: "batch", docs: docs.filter((d) => selected.includes(d.id)) })
            }
          >
            <Trash2 size={14} />
            批量移入回收站
          </Button>
          <Button variant="ghost" size="xs" onClick={() => select([])}>
            取消选择
          </Button>
        </div>
      )}
      <div className="overflow-auto max-h-[55vh] rounded-xl border border-hairline">
        <table className="w-full text-xs text-left [&_td]:px-2 [&_td]:py-3 [&_th]:p-2">
          <thead className="sticky top-0 bg-subtle text-ink-secondary whitespace-nowrap">
            <tr>
              {selectable && (
                <th>
                  <input
                    type="checkbox"
                    className="accent-brand"
                    aria-label="全选当前页"
                    checked={all}
                    ref={(el) => {
                      if (el) el.indeterminate = selected.length > 0 && !all;
                    }}
                    onChange={() => select(all ? [] : docs.map((d) => d.id))}
                  />
                </th>
              )}
              <th>文献与来源</th>
              <th>类型与证据</th>
              <th>分块数</th>
              <th>{trash ? "删除时间与操作人" : "索引状态"}</th>
              {doctor && <th className="text-center">操作</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-hairline">
            {docs.map((d) => (
              <tr key={d.id} className="hover:bg-subtle/60">
                {selectable && (
                  <td>
                    <input
                      className="accent-brand"
                      type="checkbox"
                      aria-label={"选择《" + d.title + "》"}
                      checked={selected.includes(d.id)}
                      onChange={(e) =>
                        select(
                          e.target.checked
                            ? [...selected, d.id]
                            : selected.filter((id) => id !== d.id),
                        )
                      }
                    />
                  </td>
                )}
                <td className="min-w-36 max-w-xs break-words">
                  <p className="font-semibold leading-relaxed">{d.title}</p>
                  {d.titleZh && <p className="text-xs text-ink-secondary">{d.titleZh}</p>}
                  {d.collectionName && (
                    <span className="inline-block max-w-full rounded-md bg-brand-soft px-2 py-0.5 text-[11px] text-ink-primary [overflow-wrap:anywhere]">
                      收藏夹 · {d.collectionName}
                    </span>
                  )}
                  <p className="text-[11px] text-ink-secondary">
                    {SOURCE_ORIGIN_LABELS[d.sourceOrigin ?? ""] ?? "其他来源"} ·{" "}
                    {CONTENT_SCOPE_LABELS[d.contentScope ?? ""] ?? "范围未标注"}
                  </p>
                  <Bibliography article={d} />
                  <AcademicLinks article={d} compact />
                </td>
                <td className="whitespace-nowrap">
                  {SOURCE_TYPE_LABELS[d.sourceType] ?? "其他文献"}
                  <p className="text-[11px] text-blue-700 mt-1">
                    {EVIDENCE_LEVEL_LABELS[d.evidenceLevel] ?? "未分级"}
                  </p>
                </td>
                <td>{d.chunkCount}</td>
                <td className="whitespace-nowrap">
                  {trash ? (
                    <>
                      {d.deletedAt
                        ? d.deletedAt.slice(0, 4) + "-" + formatFullDateTime(d.deletedAt)
                        : "时间未记录"}
                      <p className="text-ink-secondary">{d.deletedByName || "操作人未记录"}</p>
                    </>
                  ) : (
                    <>
                      <span className={d.status === "INDEXED" ? "text-brand" : "text-amber-800"}>
                        {DOC_STATUS_LABELS[d.status] ?? "状态未知"}
                      </span>
                      <p className="text-[10px] text-ink-secondary mt-1">
                        {VECTOR_STATUS_LABELS[d.vectorStatus ?? ""] ?? "语义状态未知"}
                      </p>
                    </>
                  )}
                  {d.vectorCleanupPending && <p className="text-amber-700">索引待清理</p>}
                </td>
                {doctor && (
                  <td>
                    <div className="flex justify-center whitespace-nowrap">
                      {trash && (
                        <Button
                          variant="ghost"
                          size="xs"
                          title="恢复"
                          className="text-brand"
                          onClick={() => restore(d)}
                        >
                          <RotateCcw size={15} />
                          {restoring === d.id ? "恢复中" : "恢复"}
                        </Button>
                      )}
                      <Button
                        size="xs"
                        variant="ghost"
                        title={trash ? "永久删除" : "移入回收站"}
                        aria-label={(trash ? "永久删除" : "移入回收站") + "《" + d.title + "》"}
                        className="text-red-600 hover:bg-red-50"
                        onClick={() => confirm({ kind: trash ? "permanent" : "single", docs: [d] })}
                      >
                        <Trash2 size={15} />
                      </Button>
                    </div>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
