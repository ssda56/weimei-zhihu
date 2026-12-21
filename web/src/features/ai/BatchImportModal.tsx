import { useEffect, useState, useRef } from "react";
import { Button, Dialog, Switch } from "@/components/ui/Primitives";
import { EvidenceScope } from "./AcademicInfo";
import {
  BATCH_PREVIEW_LABELS as previewLabels,
  BATCH_ITEM_LABELS,
  BATCH_STAGE_LABELS,
  PUBMED_CHANNEL_LABELS,
  SOURCE_TYPE_LABELS,
  EVIDENCE_LEVEL_LABELS,
  BATCH_CONFLICT_KIND_LABELS,
  type BatchImportItem,
  type BatchAttachmentOption,
  type BatchItemPatch,
  type BatchReview,
  type BatchSubmission,
  type BatchImportSessionDetail as Detail,
  type BatchImportSessionSummary as Summary,
  type PubMedImportMode,
} from "@/api/types";
import {
  finalizeBatchSessionApi,
  createBatchSessionApi,
  fetchBatchSessionApi,
  listBatchSessionsApi,
  uploadBatchFiles,
  submitBatchSessionApi,
  cancelBatchSessionApi,
  retryBatchSessionApi,
  patchBatchItemApi,
} from "@/api/service";

const field = "rounded-lg bg-surface border border-hairline p-1.5 min-w-0 max-w-full";
function allowed(item: BatchImportItem) {
  return (
    !hardConflict(item) &&
    !["DUPLICATE_IN_LIBRARY", "DUPLICATE_IN_BATCH", "PARSE_FAILED"].includes(item.previewStatus)
  );
}
// An explicit identity conflict can never be ticked directly: skip it or correct and re-verify.
function hardConflict(item: BatchImportItem) {
  return item.identityConflict || item.conflictKind === "IDENTITY_CONFLICT";
}
function initialReview(i: BatchImportItem): BatchReview {
  return {
    itemId: i.itemId,
    selected:
      !hardConflict(i) &&
      (i.previewStatus === "READY_FULLTEXT" || i.previewStatus === "MISSING_ATTACHMENT"),
    allowUpgrade: false,
    confirmAttachment: false,
    title: i.title,
    authors: i.authors,
    year: i.year ? String(i.year) : "",
    sourceType: i.sourceType,
    evidenceLevel: i.evidenceLevel,
    tags: i.woundTags.join("，"),
  };
}
function ReviewFields({
  item: i,
  value: v,
  change,
}: {
  item: BatchImportItem;
  value: BatchReview;
  change: (patch: Partial<BatchReview>) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label>
        文献类型{" "}
        <select
          className={field}
          value={v.sourceType}
          onChange={(e) => change({ sourceType: e.target.value as BatchReview["sourceType"] })}
        >
          {Object.entries(SOURCE_TYPE_LABELS).map(([k, t]) => (
            <option key={k} value={k}>
              {t}
            </option>
          ))}
        </select>
      </label>
      <label>
        证据等级{" "}
        <select
          className={field}
          value={v.evidenceLevel}
          onChange={(e) =>
            change({ evidenceLevel: e.target.value as BatchReview["evidenceLevel"] })
          }
        >
          {Object.entries(EVIDENCE_LEVEL_LABELS).map(([k, t]) => (
            <option key={k} value={k}>
              {t}
            </option>
          ))}
        </select>
      </label>
      <label className="flex items-center gap-2">
        主题标签
        <input
          className={field}
          placeholder="用逗号分隔"
          value={v.tags}
          onChange={(e) => change({ tags: e.target.value })}
        />
      </label>
      {(i.previewStatus === "UPGRADABLE_ABSTRACT" ||
        i.previewStatus === "UPGRADABLE_METADATA") && (
        <label>
          <input
            type="checkbox"
            checked={v.allowUpgrade}
            onChange={(e) => change({ selected: e.target.checked, allowUpgrade: e.target.checked })}
          />{" "}
          {i.previewStatus === "UPGRADABLE_ABSTRACT" ? "允许升级为全文" : "允许升级为摘要"}
        </label>
      )}
      {i.previewStatus === "NEEDS_CONFIRM" && (
        <div className="w-full grid gap-2 sm:grid-cols-[2fr_1fr_6rem]">
          <p className="w-full font-medium">{BATCH_CONFLICT_KIND_LABELS[i.conflictKind]}</p>
          <label>
            原始标题
            <input
              className={field + " w-full"}
              value={v.title}
              onChange={(e) => change({ title: e.target.value })}
            />
          </label>
          <label>
            作者
            <input
              className={field + " w-full"}
              value={v.authors}
              onChange={(e) => change({ authors: e.target.value })}
            />
          </label>
          <label>
            年份
            <input
              className={field + " w-full"}
              type="number"
              value={v.year}
              onChange={(e) => change({ year: e.target.value })}
            />
          </label>
          <label className="sm:col-span-3">
            <input
              type="checkbox"
              checked={v.confirmAttachment}
              onChange={(e) =>
                change({ confirmAttachment: e.target.checked, selected: e.target.checked })
              }
            />{" "}
            已核对元数据并确认关联
          </label>
        </div>
      )}
    </div>
  );
}

/** Read-only comparison plus lightweight corrections for an explicit identity conflict. */
function ConflictPanel({
  item: i,
  attachments,
  busy,
  correct,
}: {
  item: BatchImportItem;
  attachments: BatchAttachmentOption[];
  busy: boolean;
  correct: (patch: BatchItemPatch) => void;
}) {
  const [doi, setDoi] = useState(i.doi);
  const [pmid, setPmid] = useState(i.pmid);
  const [title, setTitle] = useState(i.title);
  return (
    <div className="space-y-2 rounded-lg border border-red-200 bg-red-50/60 p-2">
      <p className="font-medium text-red-800">
        身份冲突：清单题录与附件提取的身份不一致，已默认跳过，不能直接勾选入库。
      </p>
      <div className="grid gap-2 sm:grid-cols-2">
        <div className="rounded-lg bg-surface p-2">
          <span className="block text-ink-secondary">清单题录</span>
          <span className="block">标题：{i.title || "未识别标题"}</span>
          <span className="block">
            DOI：{i.doi || "—"} · PMID：{i.pmid || "—"}
          </span>
        </div>
        <div className="rounded-lg bg-surface p-2">
          <span className="block text-ink-secondary">附件提取</span>
          <span className="block">标题：{i.attachmentTitle || "未提取"}</span>
          <span className="block">
            DOI：{i.attachmentDoi || "—"} · 附件：{i.attachment || "—"}
          </span>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          variant="outline"
          disabled={busy}
          onClick={() => correct({ useAttachmentIdentity: true })}
        >
          采用附件身份
        </Button>
        <Button
          size="xs"
          variant="outline"
          disabled={busy}
          onClick={() => correct({ detachAttachment: true })}
        >
          解除错误附件
        </Button>
        <select
          aria-label="改绑附件"
          className={field}
          value=""
          disabled={busy || !attachments.length}
          onChange={(e) => e.target.value && correct({ attachmentKey: e.target.value })}
        >
          <option value="">改绑附件…</option>
          {attachments.map((a) => (
            <option
              key={a.key}
              value={a.key}
              disabled={a.assignedItemId !== null && a.assignedItemId !== i.itemId}
            >
              {a.filename}
              {a.doi ? " · " + a.doi : ""}
              {a.assignedItemId !== null && a.assignedItemId !== i.itemId
                ? "（已关联其他条目）"
                : ""}
            </option>
          ))}
        </select>
        <Button
          size="xs"
          variant="ghost"
          disabled={busy}
          onClick={() => {
            // Keep skipping and discard the edits made in this panel.
            setDoi(i.doi);
            setPmid(i.pmid);
            setTitle(i.title);
          }}
        >
          保持跳过（默认）
        </Button>
        <span className="text-ink-secondary">不勾选即跳过，不影响其他文献提交。</span>
      </div>
      <div className="grid gap-2 sm:grid-cols-[1fr_1fr_2fr_auto] items-end">
        <label>
          DOI
          <input
            className={field + " w-full"}
            value={doi}
            onChange={(e) => setDoi(e.target.value)}
          />
        </label>
        <label>
          PMID
          <input
            className={field + " w-full"}
            value={pmid}
            onChange={(e) => setPmid(e.target.value)}
          />
        </label>
        <label>
          标题
          <input
            className={field + " w-full"}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <Button
          size="xs"
          disabled={busy}
          onClick={() =>
            correct({
              title: title.trim(),
              doiNormalized: doi.trim(),
              pmid: pmid.trim(),
            })
          }
        >
          重新核验
        </Button>
      </div>
    </div>
  );
}

function Preview({
  data,
  submit,
  patchItem,
}: {
  data: Detail;
  submit: (s: BatchSubmission) => void;
  patchItem: (itemId: number, patch: BatchItemPatch) => Promise<Detail | null>;
}) {
  const [rows, setRows] = useState(() => data.items.map(initialReview));
  const [filter, setFilter] = useState("");
  const [online, setOnline] = useState(false);
  const [mode, setMode] = useState<PubMedImportMode>("PREFER_FULLTEXT");
  const [keep, setKeep] = useState(true);
  const [correcting, setCorrecting] = useState<number | null>(null);
  const [correctError, setCorrectError] = useState("");
  const hasCollection = data.items.some((i) => i.collectionName);
  const s = data.summary;
  const visible = data.items
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => !filter || item.previewStatus === filter);
  const eligible = new Set(visible.filter(({ item }) => allowed(item)).map(({ index }) => index));
  const all = eligible.size > 0 && [...eligible].every((n) => rows[n].selected);
  const count = rows.filter((v) => v.selected).length;
  const invalid = rows.findIndex(
    (v, n) =>
      v.selected &&
      ((data.items[n].previewStatus === "UPGRADABLE_ABSTRACT" && !v.allowUpgrade) ||
        (data.items[n].previewStatus === "UPGRADABLE_METADATA" && !v.allowUpgrade) ||
        (data.items[n].previewStatus === "NEEDS_CONFIRM" &&
          (!v.confirmAttachment ||
            !v.title.trim() ||
          (v.year !== "" && (!/^\d{4}$/.test(v.year) || Number(v.year) > 2100))))),
  );
  // One item is corrected at a time; other rows keep their edits and selections.
  async function correct(item: BatchImportItem, patch: BatchItemPatch) {
    if (correcting !== null) return;
    setCorrecting(item.itemId);
    setCorrectError("");
    try {
      const next = await patchItem(item.itemId, patch);
      if (!next) return;
      const byId = new Map(next.items.map((i) => [i.itemId, i]));
      setRows((prev) =>
        next.items.length === prev.length
          ? prev.map((r) => {
              const ni = byId.get(r.itemId);
              if (!ni) return r;
              if (ni.itemId === item.itemId) return initialReview(ni);
              // Never keep a row selected once the server no longer allows it.
              return allowed(ni)
                ? r
                : { ...r, selected: false, allowUpgrade: false, confirmAttachment: false };
            })
          : next.items.map(initialReview),
      );
    } catch (e) {
      const msg = e instanceof Error ? e.message : "";
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] ?? msg;
      setCorrectError(
        !detail.startsWith("API ") && /[\u4e00-\u9fff]/.test(detail)
          ? detail
          : "重新核验未完成，请检查网络后重试。",
      );
    } finally {
      setCorrecting(null);
    }
  }
  return (
    <>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        {Object.entries({
          文献总数: data.totalItems ?? "—",
          已匹配有效全文: s.readyFulltext,
          缺失附件: s.missingAttachment,
          知识库已存在: s.duplicateInLibrary,
          包内重复: s.duplicateInBatch,
          可升级摘要: s.upgradableAbstract,
          可升级题录: s.upgradableMetadata ?? 0,
          待人工确认: s.needsConfirm,
          解析失败: s.parseFailed,
        }).map(([k, v]) => (
          <div className="rounded-xl bg-subtle px-3 py-2 text-ink-secondary" key={k}>
            {k}
            <strong className="block text-lg text-ink-primary">{v}</strong>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <Switch checked={online} onCheckedChange={setOnline} label="在线补全缺失全文" />
        {online && (
          <select
            aria-label="在线入库模式"
            className={field}
            value={mode}
            onChange={(e) => setMode(e.target.value as PubMedImportMode)}
          >
            <option value="PREFER_FULLTEXT">优先全文</option>
            <option value="FULLTEXT_ONLY">仅全文</option>
            <option value="ABSTRACT_ONLY">仅摘要</option>
          </select>
        )}
        {hasCollection && (
          <Switch checked={keep} onCheckedChange={setKeep} label="保留原收藏夹分类" />
        )}
      </div>
      <div className="flex flex-wrap gap-1">
        {Object.entries({ "": "全部", ...previewLabels }).map(([k, t]) => (
          <button
            key={k}
            aria-pressed={filter === k}
            className={
              "rounded-lg px-2 py-1.5 " +
              (filter === k
                ? "bg-brand-soft text-ink-primary ring-1 ring-brand"
                : "text-ink-secondary")
            }
            onClick={() => setFilter(k)}
          >
            {t}
          </button>
        ))}
      </div>
      <label className="inline-flex items-center gap-2">
        <input
          type="checkbox"
          disabled={!eligible.size}
          checked={all}
          onChange={() =>
            setRows(rows.map((r, n) => (eligible.has(n) ? { ...r, selected: !all } : r)))
          }
        />
        全选当前筛选可导入项（{eligible.size}）
      </label>
      <div className="space-y-2 max-h-[40vh] overflow-y-auto">
        {!visible.length && <p className="text-center p-4">暂无匹配文献</p>}
        {visible.map(({ item: i, index: n }) => {
          const v = rows[n];
          const change = (patch: Partial<BatchReview>) =>
            setRows((prev) => prev.map((r, j) => (n === j ? { ...r, ...patch } : r)));
          return (
            <article key={i.itemId} className="space-y-2 rounded-xl border border-hairline p-3">
              <div className="flex gap-2 items-start">
                <input
                  type="checkbox"
                  className="mt-1"
                  aria-label={"选择第" + (n + 1) + "篇 " + i.title}
                  disabled={!allowed(i)}
                  checked={v.selected}
                  onChange={(e) => change({ selected: e.target.checked })}
                />
                <div className="flex-1 min-w-0">
                  <strong>
                    {n + 1}. {i.title || i.attachment || "未识别标题"}
                  </strong>
                  {i.titleZh && <p className="text-ink-secondary">{i.titleZh}</p>}
                </div>
                <span className="bg-brand-soft px-2 py-1 rounded-lg">
                  {previewLabels[i.previewStatus]}
                </span>
                {i.previewStatus === "NEEDS_CONFIRM" && (
                  <span className="rounded-lg bg-amber-50 px-2 py-1 text-amber-900">
                    {BATCH_CONFLICT_KIND_LABELS[i.conflictKind]}
                  </span>
                )}
              </div>
              <p className="text-ink-secondary">
                {[
                  i.journal,
                  i.year,
                  i.doi && "DOI " + i.doi,
                  i.pmid && "PMID " + i.pmid,
                  i.attachment && "附件 " + i.attachment,
                  i.collectionName && "收藏夹 " + i.collectionName,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              {i.reason && <p>{i.reason}</p>}
              {hardConflict(i) ? (
                <ConflictPanel
                  key={`${i.itemId}:${i.doi}:${i.pmid}:${i.title}`}
                  item={i}
                  attachments={data.attachments ?? []}
                  busy={correcting !== null}
                  correct={(patch) => void correct(i, patch)}
                />
              ) : allowed(i) ? (
                <ReviewFields item={i} value={v} change={change} />
              ) : (
                <p>
                  默认跳过 · {SOURCE_TYPE_LABELS[i.sourceType]} ·{" "}
                  {EVIDENCE_LEVEL_LABELS[i.evidenceLevel]}
                </p>
              )}
            </article>
          );
        })}
      </div>
      {invalid >= 0 && <p role="alert">请复核第 {invalid + 1} 篇的标题、年份与关联或升级授权。</p>}
      {correctError && <p role="alert">{correctError}</p>}
      <Button
        size="sm"
        disabled={!count || invalid >= 0}
        onClick={() =>
          submit({
            importMode: online ? mode : "PREFER_FULLTEXT",
            enrichMissingFulltext: online,
            preserveCollection: hasCollection && keep,
            // Defence in depth: a hard conflict is never submitted as selected.
            items: rows.map((r, n) =>
              hardConflict(data.items[n]) ? { ...r, selected: false } : r,
            ),
          })
        }
      >
        确认导入（{count}）
      </Button>
    </>
  );
}

type Request = { files?: File[]; uid?: string };
function finished(s: Summary) {
  return ["COMPLETED", "FAILED", "CANCELLED", "EXPIRED"].includes(s.status);
}
function uploadPercent(s: Summary) {
  const total = s.files.reduce((n, f) => n + f.totalChunks, 0);
  return total
    ? Math.floor((100 * s.files.reduce((n, f) => n + f.receivedChunks.length, 0)) / total)
    : 0;
}
function stage(s: Summary) {
  return BATCH_STAGE_LABELS[s.status] ?? "处理中";
}
/** True while the backend reports a submitted selection being imported. */
function importing(s: Summary) {
  const active = s.status === "QUEUED" || s.status === "RUNNING" || s.status === "COMPLETED";
  const ended = s.status === "FAILED" || s.status === "CANCELLED";
  return (
    active ||
    (ended && s.retryTarget !== "PARSING" && s.selectedItems !== null && s.selectedItems > 0)
  );
}
/** Real counts of the current parse stage, or null while the server reports no countable total. */
function parseCounts(s: Summary) {
  const p = s.parseProgress;
  return p && p.completed !== null && p.total !== null && p.total > 0
    ? { completed: Math.min(p.completed, p.total), total: p.total }
    : null;
}
function parseText(s: Summary) {
  const p = s.parseProgress;
  if (!p?.label) return "正在解析…";
  const c = parseCounts(s);
  return c ? `${p.label} · ${c.completed} / ${c.total}` : p.label;
}
/** One wording for the recovery bar, the task list and the detail window. */
function progressText(s: Summary) {
  if (s.status === "UPLOADING") return `${stage(s)} · ${uploadPercent(s)}%`;
  if (s.status === "PARSING") return `${stage(s)} · ${parseText(s)}`;
  if (s.status === "PREVIEW")
    return s.totalItems === null ? stage(s) : `${stage(s)} · ${s.totalItems} 篇`;
  if (importing(s) && s.completed !== null && s.total !== null)
    return `${stage(s)} · ${s.completed} / ${s.total} 篇`;
  return stage(s);
}

export function BatchTasks({
  request,
  open,
  refresh,
  disabled,
}: {
  request?: Request;
  open: (r?: Request) => void;
  refresh: () => void;
  disabled: boolean;
}) {
  const [sessions, setSessions] = useState<Summary[]>([]);
  const [hidden, setHidden] = useState<string[]>([]);
  const [offline, setOffline] = useState(false);
  const latest = useRef(refresh);
  latest.current = refresh;
  const known = useRef(new Map<string, Summary>());
  function observe(s: Summary) {
    const prev = known.current.get(s.sessionUid);
    known.current.set(s.sessionUid, s);
    if (
      prev &&
      ((!finished(prev) && finished(s)) || prev.success < s.success || prev.upgraded < s.upgraded)
    )
      latest.current();
  }
  useEffect(() => {
    if (request) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const rows = await listBatchSessionsApi();
        if (!live) return;
        rows.forEach(observe);
        setOffline(false);
        setSessions(rows);
        if (rows.some((s) => !finished(s) && s.status !== "PREVIEW" && s.status !== "UPLOADING"))
          timer = setTimeout(load, 5000);
      } catch {
        if (live) {
          setOffline(true);
          timer = setTimeout(load, 15000);
        }
      }
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [request]);
  return (
    <>
      {offline && (
        <p role="status" className="text-xs text-ink-secondary">
          暂时无法加载导入任务，稍后自动重试。
        </p>
      )}
      <div className="max-h-32 overflow-auto space-y-1">
        {sessions
          .filter((s) => !hidden.includes(s.sessionUid) && s.status !== "EXPIRED")
          .map((s) => (
            <div
              key={s.sessionUid}
              className="flex gap-2 items-center bg-brand-soft p-2 rounded-lg text-xs tabular-nums"
            >
              <button
                disabled={disabled || !!request}
                className="flex-1 text-left flex gap-2 flex-wrap min-w-0 [overflow-wrap:anywhere]"
                onClick={() => open({ uid: s.sessionUid })}
              >
                <strong>{s.files[0]?.filename || "文献任务 " + s.sessionUid.slice(-6)}</strong>
                <span>{progressText(s)}</span>
                <span className="ml-auto underline">查看详情</span>
              </button>
              {finished(s) && (
                <button
                  aria-label="隐藏已结束任务"
                  onClick={() => setHidden([...hidden, s.sessionUid])}
                >
                  隐藏
                </button>
              )}
            </div>
          ))}
      </div>
      {request && <BatchImportModal request={request} close={() => open()} observe={observe} />}
    </>
  );
}

/** Real server-side parse progress; never a made-up percentage. */
function Parsing({ data: d }: { data: Detail }) {
  const p = d.parseProgress;
  const c = parseCounts(d);
  return (
    <>
      <p role="status">{p?.label || "正在解析文件…"}</p>
      {c ? (
        <>
          <progress className="w-full accent-brand" value={c.completed} max={c.total} />
          <p className="text-ink-secondary">
            {c.completed} / {c.total}
          </p>
        </>
      ) : (
        // No server total for this stage: an indeterminate bar instead of a guessed percentage.
        <progress className="w-full accent-brand" aria-label="解析进行中" />
      )}
      <p className="text-ink-secondary">
        解析在后台继续，可关闭此窗口，稍后在任务条查看。
      </p>
    </>
  );
}

function Progress({ data: d }: { data: Detail }) {
  const counted = importing(d) && d.completed !== null && d.total !== null;
  const completed = d.completed ?? 0;
  const total = d.total ?? 0;
  return (
    <>
      <p role="status">
        {counted
          ? `已完成 ${completed} / ${total} · 成功 ${d.success} · 升级 ${d.upgraded} · 跳过 ${d.skipped} · 失败 ${d.failed}`
          : stage(d)}
      </p>
      {counted && (
        <progress className="w-full accent-brand" value={completed} max={total || 1} />
      )}
      <ul className="max-h-[48vh] overflow-y-auto divide-y divide-hairline">
        {d.items.map((i) => (
          <li key={i.itemId} className="py-2 space-y-1">
            <strong>{i.title || i.attachment || "未识别标题"}</strong>
            {i.titleZh && <p className="text-ink-secondary">{i.titleZh}</p>}
            <div className="flex flex-wrap gap-2 items-center">
              <span>{BATCH_ITEM_LABELS[i.status]}</span>
              <EvidenceScope scope={i.contentScope} />
              {i.fulltextSourceChannel === "LOCAL_PDF"
                ? "本地 PDF"
                : i.fulltextSourceChannel && PUBMED_CHANNEL_LABELS[i.fulltextSourceChannel]}
              {i.retryable && <span>可重试</span>}
            </div>
            {i.reason && (
              <p className="text-ink-secondary">
                {i.downgraded && "已降级入库 · "}
                {i.reason}
              </p>
            )}
          </li>
        ))}
      </ul>
    </>
  );
}

export function BatchImportModal({
  request,
  close,
  observe,
}: {
  request: Request;
  close: () => void;
  observe: (s: Summary) => void;
}) {
  const [data, setData] = useState<Detail>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [progress, setProgress] = useState({ name: "", percent: 0 });
  const controller = useRef<AbortController | null>(null);
  const files = useRef(request.files);
  const [key] = useState(
    () => crypto.randomUUID?.() ?? crypto.getRandomValues(new Uint32Array(4)).join("-"),
  );
  const uid = useRef(request.uid);
  function apply(s: Detail) {
    uid.current = s.sessionUid;
    setData(s);
    observe(s);
  }
  async function run(
    label: string,
    action: (signal: AbortSignal) => Promise<Detail>,
  ): Promise<Detail | null> {
    controller.current?.abort();
    const c = new AbortController();
    controller.current = c;
    setBusy(label);
    setError("");
    try {
      const next = await action(c.signal);
      if (c.signal.aborted) return null;
      apply(next);
      return next;
    } catch (e) {
      if (c.signal.aborted) return null;
      const msg = e instanceof Error ? e.message : "";
      if (msg.includes("原始文件")) files.current = undefined;
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] ?? msg;
      setError(
        !detail.startsWith("API ") && /[\u4e00-\u9fff]/.test(detail)
          ? detail
          : "操作未完成，请检查网络或文件格式后重试。",
      );
      return null;
    } finally {
      if (!c.signal.aborted) setBusy("");
    }
  }
  function resume() {
    void run(files.current ? "正在上传" : "正在读取任务", async (signal) => {
      const session = uid.current
        ? await fetchBatchSessionApi(uid.current, signal)
        : await createBatchSessionApi(files.current!, key, signal);
      signal.throwIfAborted();
      if (session.status !== "UPLOADING") return session;
      setBusy("正在上传");
      if (
        !files.current &&
        session.files.length &&
        session.files.every((f) => f.totalChunks === f.receivedChunks.length)
      ) {
        apply(session);
        setProgress({ name: "", percent: 100 });
        return finalizeBatchSessionApi(session.sessionUid, signal);
      }
      if (!files.current) {
        setProgress({ name: "", percent: uploadPercent(session) });
        return session;
      }
      apply(session);
      return uploadBatchFiles(session, files.current, signal, (name, percent) => {
        if (!signal.aborted) setProgress({ name, percent });
      });
    });
  }
  useEffect(() => {
    const timer = setTimeout(resume, 0);
    return () => {
      clearTimeout(timer);
      controller.current?.abort();
    };
  }, []);
  const uploading = !data || data.status === "UPLOADING";
  const preview = data?.status === "PREVIEW";
  const parsing = data?.status === "PARSING";
  const parseFailed = data?.status === "FAILED" && data.retryTarget === "PARSING";
  useEffect(() => {
    if (!data || finished(data) || preview || uploading || busy) return;
    const operation = controller.current;
    const pollController = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await fetchBatchSessionApi(uid.current!, pollController.signal);
        if (active && controller.current === operation) {
          setError("");
          apply(next);
        }
      } catch {
        if (active && controller.current === operation) {
          setError("获取进度失败，正在重新连接…");
          timer = setTimeout(poll, 4000);
        }
      }
    }
    timer = setTimeout(poll, 1500);
    return () => {
      active = false;
      pollController.abort();
      clearTimeout(timer);
    };
  }, [data, busy, preview, uploading]);
  function cancel() {
    if (!uid.current) {
      controller.current?.abort();
      close();
      return;
    }
    void run("正在取消", (signal) => cancelBatchSessionApi(uid.current!, signal));
  }
  return (
    <Dialog
      open
      maxWidth="max-w-5xl"
      title={preview ? "批量导入预览" : "文献导入任务"}
      closeDisabled={!!busy}
      onClose={close}
    >
      <div className="space-y-3 text-xs [[data-theme=roadshow-dark]_&]:[color-scheme:dark] text-ink-primary tabular-nums accent-brand [overflow-wrap:anywhere]">
        {error && (
          <p role="alert" className="bg-subtle p-2 rounded-lg">
            {error}
          </p>
        )}
        {data?.error && (
          <p
            role={parseFailed ? "alert" : "status"}
            className={parseFailed ? "bg-subtle p-2 rounded-lg" : undefined}
          >
            {parseFailed ? "解析失败：" : ""}
            {data.error}
          </p>
        )}
        {parseFailed && !data?.error && (
          <p role="alert" className="bg-subtle p-2 rounded-lg">
            解析失败：未能完成解析，请重试。
          </p>
        )}
        {!preview && (
          <strong role="status">
            {busy === "正在上传" && progress.percent === 100
              ? "正在解析"
              : busy || (data ? stage(data) : "读取任务")}
          </strong>
        )}
        {uploading && (
          <>
            <p>
              {progress.percent === 100 && busy
                ? "正在解析文件…"
                : progress.name || data?.files.map((f) => f.filename).join("、")}{" "}
              · {progress.percent}%
            </p>
            <progress className="accent-brand w-full" value={progress.percent} max={100} />
            {!busy &&
              (files.current || !data || progress.percent === 100 ? (
                <Button size="sm" onClick={resume}>
                  {files.current ? "断点续传" : progress.percent === 100 ? "重新解析" : "重新加载"}
                </Button>
              ) : (
                <label className="block">
                  请重新选择全部原文件以断点续传
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.zip,.xlsx"
                    className="block max-w-full"
                    onChange={(e) => {
                      if (e.target.files?.length) {
                        files.current = Array.from(e.target.files);
                        resume();
                      }
                      e.target.value = "";
                    }}
                  />
                </label>
              ))}
          </>
        )}
        <fieldset className="min-w-0 space-y-3" disabled={!!busy}>
          {preview && data && (
            <Preview
              data={data}
              submit={(s) => void run("正在提交", () => submitBatchSessionApi(data.sessionUid, s))}
              patchItem={(itemId, patch) =>
                run("正在重新核验", (signal) =>
                  patchBatchItemApi(data.sessionUid, itemId, patch, signal),
                ).then((next) => {
                  // Surface a failed re-verification next to the item as well.
                  if (!next) throw new Error("重新核验未完成，条目保持原状，请稍后重试。");
                  return next;
                })
              }
            />
          )}
          {parsing && data && <Parsing data={data} />}
          {data && !preview && !uploading && !parsing && !parseFailed && <Progress data={data} />}
        </fieldset>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {busy && preview && <span role="status">{busy}</span>}
          {parseFailed && data && (
            <Button
              size="sm"
              disabled={!!busy}
              onClick={() =>
                void run("正在重新解析", (signal) =>
                  retryBatchSessionApi(data.sessionUid, signal),
                )
              }
            >
              重试解析
            </Button>
          )}
          {data &&
            (data.retryTarget === "IMPORT" ||
              (data.retryTarget === undefined &&
                ["COMPLETED", "FAILED"].includes(data.status) &&
                data.items.some(
                  (i) => i.status === "FAILED" || (i.status === "SKIPPED" && i.retryable),
                ))) && (
              <Button
                size="sm"
                disabled={!!busy}
                onClick={() =>
                  void run("正在重试", (signal) =>
                    retryBatchSessionApi(data.sessionUid, signal),
                  )
                }
              >
                重试可重试篇目
              </Button>
            )}
          {(!data || !finished(data)) && (
            <Button
              size="sm"
              variant="outline"
              disabled={!!busy && busy !== "正在上传"}
              onClick={cancel}
            >
              {uploading ? "取消" : "取消任务"}
            </Button>
          )}
          <Button size="sm" disabled={!!busy} variant="secondary" onClick={close}>
            {data && !finished(data) && !preview && !uploading ? "转入后台" : "关闭"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
