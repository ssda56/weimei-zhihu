import { useEffect, useState } from "react";
import { BatchTasks } from "./BatchImportModal";
import { PubMedImportModal } from './PubMedImportModal';
import { FileUp, Globe, RotateCcw, Search, Trash2, X } from "lucide-react";
import {
  batchSoftDeleteKnowledgeDocsApi,
  fetchKnowledgeDocumentsPageApi,
  permanentDeleteKnowledgeDocApi,
  restoreKnowledgeDocApi,
  softDeleteKnowledgeDocApi,
  uploadKnowledgeDocApi,
} from "@/api/service";
import { DOC_STATUS_LABELS, type KnowledgeDocumentPage } from "@/api/types";
import { Button, Dialog, SegmentedTabs } from "@/components/ui/Primitives";
import { DocumentTable, type Removal } from "./DocumentTable";

export type SourceChange = (ids: number[], removed: boolean) => void;
type Notice = { text: string; warning?: boolean; restoreId?: number };

const scopeName = (scope?: string | null) =>
  scope === "METADATA_ONLY"
    ? "题录"
    : scope === "ABSTRACT_ONLY"
      ? "摘要"
      : scope === "FULL_TEXT"
        ? "全文"
        : "原有内容";

const GENERIC_ERROR = "操作未完成，请检查网络和输入内容后重试。";

function generalFallback(status: number) {
  return status >= 500 ? "服务暂时不可用，请稍后重试。" : GENERIC_ERROR;
}

/** Chinese fallback by status for an upload whose server response carries no usable message. */
function uploadFallback(status: number) {
  if (status === 413) return "文件体积超出上传上限，请压缩或拆分后重试。";
  if (status === 422) return "文件无法解析，请确认文件未损坏、未加密且符合格式要求后重试。";
  if (status === 415) return "不支持的文件格式，请选择 PDF、MD 或 DOCX 文件。";
  return generalFallback(status);
}

/**
 * A short Chinese sentence is shown verbatim (it may mention PDF, MB, pages or a timeout).
 * Markup, stack traces, paths and raw payloads are never echoed.
 */
const UNSAFE_TEXT =
  /[<>\\{}\n\r]|Traceback|File "|\.py\b|\/[A-Za-z0-9_.-]+\/|[\w.-]+\/[\w.-]+\.[A-Za-z0-9]{1,5}\b/;

function safeText(raw: string): string | null {
  const text = raw.trim();
  if (!text || text.length > 200) return null;
  if (!/[\u4e00-\u9fff]/.test(text)) return null;
  if (UNSAFE_TEXT.test(text)) return null;
  return text;
}

/** The backend-authored `detail` of an `API <status>: {json}` error body. */
function backendDetail(body: string): string | null {
  let detail: unknown;
  try {
    detail = (JSON.parse(body) as { detail?: unknown } | null)?.detail;
  } catch {
    // A plain-text body may itself be the backend sentence (still filtered by safeText).
    return safeText(body);
  }
  if (typeof detail === "string") return safeText(detail);
  if (!Array.isArray(detail)) return null;
  // Validation errors: keep only their string `msg` entries.
  return safeText(
    detail
      .map((entry) =>
        entry &&
        typeof entry === "object" &&
        typeof (entry as { msg?: unknown }).msg === "string"
          ? (entry as { msg: string }).msg
          : "",
      )
      .filter(Boolean)
      .join("；"),
  );
}

export function documentError(err: unknown, context: "upload" | "general" = "general") {
  const message = err instanceof Error ? err.message : "";
  const api = /^API (\d+): /.exec(message);
  const status = api ? Number(api[1]) : NaN;
  if (status === 403) return "当前账号无权执行此操作。";
  if (status === 401) return "登录已过期，请重新登录。";
  if (message.includes("Unsupported document format")) return "请选择 PDF、MD 或 DOCX 文件。";
  if (message.includes("Uploaded document is empty")) return "文件内容为空，请重新选择。";
  if (api) {
    const detail = backendDetail(message.slice(api[0].length));
    if (detail) return detail;
    // File-specific wording only where a file was uploaded; other 422/413s stay generic.
    return context === "upload" ? uploadFallback(status) : generalFallback(status);
  }
  // A plain server-side reason (e.g. per-document failure text) is shown when it is safe.
  return safeText(message) ?? GENERIC_ERROR;
}

export function DocumentLibrary({
  doctor,
  onSourceChange,
}: {
  doctor: boolean;
  onSourceChange: SourceChange;
}) {
  const [batch, setBatch] = useState<{ files?: File[]; uid?: string }>();
  const [pubMedOpen, setPubMedOpen] = useState(false);
  const [params, setParams] = useState({ page: 1, pageSize: 20, q: "", trash: false });
  const { page, pageSize, trash, q } = params;
  const [keyword, setKeyword] = useState("");
  const [data, setData] = useState<KnowledgeDocumentPage>();
  const [selected, select] = useState<number[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [restoring, setRestoring] = useState<number>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState<Notice>();
  const [action, confirm] = useState<Removal>();
  const [drag, setDrag] = useState(false);
  const [upgradePrompt, setUpgradePrompt] = useState<{
    file: File | string;
    title: string;
    existingScope: string;
  }>();
  const pending = keyword.trim() !== q;
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / pageSize));

  function navigate(change: Partial<typeof params>) {
    select([]);
    setLoading(true);
    setError("");
    setLoadError("");
    setParams((prev) => ({ ...prev, ...change }));
  }

  useEffect(() => {
    if (!pending) return;
    const timer = setTimeout(() => navigate({ q: keyword.trim(), page: 1 }), 300);
    return () => clearTimeout(timer);
  }, [keyword, pending]);

  useEffect(() => {
    let current = true;
    fetchKnowledgeDocumentsPageApi(params)
      .then((result) => {
        if (!current) return;
        const last = Math.max(1, Math.ceil(result.total / result.pageSize));
        if (params.page > last) {
          navigate({ page: last });
          return;
        }
        setData(result);
        setLoading(false);
      })
      .catch((err) => {
        if (!current) return;
        setLoadError(documentError(err));
        setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [params]);

  async function run(
    label: string,
    task: () => Promise<Notice>,
    options: { restoreId?: number; force?: boolean; upload?: boolean } = {},
  ) {
    const { restoreId, force = false, upload = false } = options;
    if (!doctor || busy || (!force && (loading || pending || loadError))) return;
    setBusy(label);
    setRestoring(restoreId);
    if (notice?.restoreId !== restoreId || !restoreId) setNotice(undefined);
    setError("");
    try {
      const result = await task();
      setNotice(result);
      confirm(undefined);
      navigate({});
    } catch (err) {
      setError(documentError(err, upload ? "upload" : "general"));
    } finally {
      setRestoring(undefined);
      setBusy("");
    }
  }

  function chooseFiles(files: File[]) {
    if (!files.length || locked || busy || action || pubMedOpen || batch || !doctor) return;
    if (files.length === 1 && /\.(pdf|md|docx)$/i.test(files[0].name)) return upload(files[0]);
    if (
      (files.length === 1 && /\.zip$/i.test(files[0].name)) ||
      files.every((file) => /\.(pdf|xlsx)$/i.test(file.name))
    ) {
      setError("");
      setNotice(undefined);
      setBatch({ files });
    } else {
      setError("可同时选择 PDF 和 XLSX 文件。ZIP、MD 或 DOCX 请单独上传。");
    }
  }

  function upload(file: File | string, allowContentUpgrade = false, fromScope?: string) {
    void run(
      allowContentUpgrade ? "正在升级文献…" : "正在解析文献…",
      async () => {
        const r = await uploadKnowledgeDocApi(file, "SCI_PAPER", "LEVEL_2", allowContentUpgrade);
        const title = "《" + r.title + "》";
        if (r.inTrash)
          return {
            text: title + "已存在于回收站，可直接恢复",
            warning: true,
            restoreId: r.docId,
          };
        if (r.status === "FAILED")
          return { text: title + "索引失败，请检查文献内容。", warning: true };
        if (r.upgraded)
          return {
            text: allowContentUpgrade
              ? title +
                "已从" +
                scopeName(fromScope || r.existingContentScope) +
                "升级为" +
                scopeName(r.contentScope) +
                "并更新索引"
              : title + "已从摘要原地升级为全文并更新索引",
          };
        // The library copy holds only metadata or an abstract: ask before re-ingesting.
        if (r.upgradable && !allowContentUpgrade) {
          setUpgradePrompt({
            file,
            title: r.title,
            existingScope: r.existingContentScope ?? "",
          });
          return {
            text:
              title +
              "已在知识库中，当前仅为" +
              scopeName(r.existingContentScope) +
              "；确认后可用本次上传内容升级。",
            warning: true,
          };
        }
        return {
          text:
            title +
            (r.duplicate
              ? "已在知识库中，无需重复上传。"
              : "已入库，共 " +
                r.chunkCount +
                " 个分块，" +
                (DOC_STATUS_LABELS[r.status] ?? "请核对索引状态")),
        };
      },
      { force: allowContentUpgrade, upload: true },
    );
  }

  function restore(id: number) {
    void run(
      "正在恢复文献…",
      async () => {
        const result = await restoreKnowledgeDocApi(id);
        onSourceChange([id], false);
        return { text: "文献已恢复。" + (result.vectorCleanupPending ? "索引待清理。" : "") };
      },
      { restoreId: id },
    );
  }

  function remove({ kind, docs }: Removal) {
    void run("正在处理文献…", async () => {
      if (kind === "batch") {
        const r = await batchSoftDeleteKnowledgeDocsApi(docs.map((d) => d.id));
        onSourceChange([...r.deletedIds, ...r.alreadyDeletedIds], true);
        const lines = ["成功移入回收站 " + r.deletedIds.length + " 篇"];
        if (r.alreadyDeletedIds.length)
          lines.push("已在回收站 " + r.alreadyDeletedIds.length + " 篇");
        if (r.vectorCleanupPendingIds.length)
          lines.push("索引待清理 " + r.vectorCleanupPendingIds.length + " 篇");
        for (const f of r.failed)
          lines.push(
            "《" +
              docs.find((d) => d.id === f.docId)?.title +
              "》处理失败：" +
              documentError(new Error(f.reason)),
          );
        return {
          text: lines.join("\n"),
          warning: !!(
            r.failed.length ||
            r.alreadyDeletedIds.length ||
            r.vectorCleanupPendingIds.length
          ),
        };
      }
      const permanent = kind === "permanent";
      const r = await (permanent ? permanentDeleteKnowledgeDocApi : softDeleteKnowledgeDocApi)(
        docs[0].id,
      );
      onSourceChange([r.docId], true);
      return {
        text: permanent
          ? "文献已永久删除。" + r.message
          : "文献已移入回收站。" + (r.vectorCleanupPending ? "索引待清理。" : ""),
        warning: r.vectorCleanupPending,
      };
    });
  }
  const locked = loading || pending || !!loadError;
  const permanent = action?.kind === "permanent";
  const alert = error && (
    <p role="alert" className="text-red-700 text-xs">
      {error}
    </p>
  );
  return (
    <>
      {doctor && (
        <BatchTasks
          request={batch}
          open={setBatch}
          refresh={() => {
            onSourceChange([], false);
            navigate({});
          }}
          disabled={!!action || !!busy || pubMedOpen}
        />
      )}
      <fieldset
        disabled={!!busy || !!action || pubMedOpen || !!batch || !!upgradePrompt}
        className="min-w-0 space-y-3 text-xs tabular-nums"
      >
        {doctor && !trash && (
          <div
            className={
              "text-center rounded-xl border-2 border-dashed p-3 " +
              (drag ? "bg-brand-soft border-brand" : "bg-subtle/40 border-hairline")
            }
            onDragOver={(e) => {
              e.preventDefault();
              setDrag(true);
            }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDrag(false);
              chooseFiles(Array.from(e.dataTransfer.files));
            }}
          >
            <p className="flex items-center justify-center gap-2 mb-2">
              <FileUp size={18} className="text-brand" />
              拖拽或选择单篇 PDF / MD / DOCX、多篇 PDF、ZIP 文献包（含 MedCite 导出包）或 Excel 清单（XLSX）
            </p>
            <div className="flex justify-center gap-2 flex-wrap">
              <label className="relative inline-flex items-center rounded-xl bg-surface border border-hairline px-3 py-1.5 focus-within:ring-2 ring-brand">
                选择本地文件
                <input
                  type="file"
                  disabled={locked}
                  multiple
                  accept=".pdf,.md,.docx,.zip,.xlsx"
                  className="absolute inset-0 opacity-0 w-full cursor-pointer"
                  onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = "";
                    chooseFiles(files);
                  }}
                />
              </label>
              <Button
                size="xs"
                variant="secondary"
                disabled={locked}
                onClick={() => upload("2026_慢性难愈合创面纳米酶敷料临床转化专家共识.md")}
              >
                导入示例专家共识
              </Button>
              <Button size="xs" disabled={locked} onClick={() => {
                setError("");
                setNotice(undefined);
                setPubMedOpen(true);
              }}>
                <Globe size={14} />从 PubMed 导入
              </Button>
            </div>
          </div>
        )}
        <div className="flex items-center flex-wrap gap-2">
          {doctor ? (
            <SegmentedTabs<"active" | "trash">
              size="sm"
              layoutGroup="documents"
              items={[
                { value: "active", label: "在库文献", badge: data?.activeCount ?? "—" },
                {
                  value: "trash",
                  label: "回收站",
                  badge: data?.trashCount ?? "—",
                  icon: <Trash2 size={13} />,
                },
              ]}
              value={trash ? "trash" : "active"}
              onChange={(v) => navigate({ trash: v === "trash", page: 1 })}
            />
          ) : (
            <span>在库文献（{data?.activeCount ?? "—"}）</span>
          )}
          <div className="flex items-center gap-2 px-3 py-2 border border-hairline rounded-xl flex-1 min-w-48 focus-within:border-brand">
            <Search size={14} className="text-ink-secondary" />
            <input
              aria-label="搜索文献"
              value={keyword}
              onChange={(e) => {
                select([]);
                setKeyword(e.target.value);
              }}
              placeholder="标题、DOI、PMID 或标签"
              className="min-w-0 flex-1 outline-none"
            />
            {keyword && (
              <button
                aria-label="清空搜索"
                onClick={() => {
                  setKeyword("");
                  navigate({ page: 1, q: "" });
                }}
              >
                <X size={14} />
              </button>
            )}
          </div>
        </div>
        {busy && (
          <p role="status" className="text-brand">
            {busy}
          </p>
        )}
        {!action && alert}
        {notice && !busy && (
          <div
            role="status"
            className={
              "rounded-xl p-2 whitespace-pre-line max-h-36 overflow-auto " +
              (notice.warning ? "bg-amber-50 text-amber-900" : "bg-brand-soft text-brand")
            }
          >
            {notice.text}
            {doctor && notice.restoreId && (
              <Button
                variant="ghost"
                size="xs"
                disabled={locked}
                onClick={() => restore(notice.restoreId!)}
              >
                <RotateCcw size={14} />
                立即恢复
              </Button>
            )}
          </div>
        )}
        {loadError ? (
          <div role="alert">
            文献列表加载失败，{loadError}
            <Button size="xs" variant="outline" onClick={() => navigate({})}>
              重试
            </Button>
          </div>
        ) : locked ? (
          <p role="status" className="py-8 text-center text-ink-secondary">
            正在加载文献…
          </p>
        ) : (
          data && (
            <>
              {data.items.length ? (
                <DocumentTable
                  docs={data.items}
                  doctor={doctor}
                  trash={trash}
                  selected={selected}
                  select={select}
                  confirm={(a) => {
                    setError("");
                    confirm(a);
                  }}
                  restoring={restoring}
                  restore={(d) => restore(d.id)}
                />
              ) : (
                <p className="text-center py-8 text-ink-secondary">
                  {q ? "未找到匹配的文献" : trash ? "回收站为空" : "暂无在库文献"}
                </p>
              )}
              <div className="flex flex-wrap gap-2 items-center text-ink-secondary">
                <span className="mr-auto">
                  共 {data.total} 篇文献（当前第 {page} / {pages} 页）
                </span>
                <select
                  aria-label="每页条数"
                  value={pageSize}
                  onChange={(e) => navigate({ page: 1, pageSize: Number(e.target.value) })}
                >
                  {[10, 20, 50].map((n) => (
                    <option key={n} value={n}>
                      {n} 篇/页
                    </option>
                  ))}
                </select>
                <Button
                  variant="outline"
                  size="xs"
                  disabled={page <= 1}
                  onClick={() => navigate({ page: page - 1 })}
                >
                  上一页
                </Button>
                <form
                  className="flex items-center"
                  onSubmit={(e) => {
                    e.preventDefault();
                    navigate({ page: Number(new FormData(e.currentTarget).get("page")) });
                  }}
                >
                  <input
                    name="page"
                    type="number"
                    aria-label="跳转页码"
                    required
                    min={1}
                    max={pages}
                    defaultValue={page}
                    className="w-14 p-1 border border-hairline rounded-lg"
                  />
                  <Button size="xs" type="submit" variant="ghost">
                    跳转
                  </Button>
                </form>
                <Button
                  variant="outline"
                  size="xs"
                  disabled={page >= pages}
                  onClick={() => navigate({ page: page + 1 })}
                >
                  下一页
                </Button>
              </div>
            </>
          )
        )}
      </fieldset>
      {doctor && !trash && pubMedOpen && (
        <PubMedImportModal
          close={() => {setPubMedOpen(false); navigate({});}}
          refresh={() => navigate({})}
          restored={id => {onSourceChange([id], false); navigate({});}}
        />
      )}
      {action && doctor && (
        <Dialog
          open
          closeDisabled={!!busy}
          onClose={() => {
            confirm(undefined);
            setError("");
          }}
          title={
            permanent
              ? "永久删除文献"
              : action.kind === "batch"
                ? "将 " + action.docs.length + " 篇文献移入回收站？"
                : "移入回收站？"
          }
        >
          <div className="space-y-3 text-sm leading-relaxed">
            <ul className="break-words">
              {action.docs.slice(0, 3).map((d) => (
                <li key={d.id}>《{d.title}》</li>
              ))}
              {action.docs.length > 3 && <li>等 {action.docs.length} 篇</li>}
            </ul>
            {permanent ? (
              <p className="rounded-xl p-3 bg-red-50 text-red-800">
                <strong>永久删除不可恢复：</strong>将清除文献主记录、全部知识分块及检索索引；历史 AI
                报告中已归档的引用快照仍会保留并标记「原文献已移出知识库」。
              </p>
            ) : (
              <p>
                文献将立即停止参与检索与新的 AI 分析。历史 AI
                报告快照不受影响，可随时从回收站恢复文献。
              </p>
            )}
            {alert}
            <div className="flex justify-end gap-2">
              <Button
                variant="secondary"
                disabled={!!busy}
                onClick={() => {
                  confirm(undefined);
                  setError("");
                }}
              >
                取消
              </Button>
              <Button
                disabled={!!busy}
                variant="outline"
                className="border-red-200 text-red-600 hover:bg-red-50"
                onClick={() => remove(action)}
              >
                <Trash2 size={15} />
                {busy || (permanent ? "确认永久删除" : "确认移入回收站")}
              </Button>
            </div>
          </div>
        </Dialog>
      )}
      {upgradePrompt && doctor && (
        <Dialog
          open
          title="确认升级文献内容"
          closeDisabled={!!busy}
          onClose={() => setUpgradePrompt(undefined)}
        >
          <div className="space-y-3 text-sm leading-relaxed">
            <p>
              《{upgradePrompt.title}》已在知识库中，但当前仅保存了
              <strong>{scopeName(upgradePrompt.existingScope)}</strong>。
            </p>
            <p>
              确认后将用本次上传的文件重新入库并更新检索索引：题录可升级为摘要或全文，摘要可升级为全文。历史
              AI 报告中的引用不受影响。
            </p>
            {alert}
            <div className="flex justify-end gap-2">
              <Button
                variant="secondary"
                disabled={!!busy}
                onClick={() => setUpgradePrompt(undefined)}
              >
                暂不升级
              </Button>
              <Button
                disabled={!!busy}
                onClick={() => {
                  const p = upgradePrompt;
                  setUpgradePrompt(undefined);
                  upload(p.file, true, p.existingScope);
                }}
              >
                确认升级
              </Button>
            </div>
          </div>
        </Dialog>
      )}
    </>
  );
}
