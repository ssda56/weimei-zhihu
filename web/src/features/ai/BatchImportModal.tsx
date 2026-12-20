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
  type BatchImportItem,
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
} from "@/api/service";

const field = "rounded-lg bg-surface border border-hairline p-1.5 min-w-0 max-w-full";
function allowed(item: BatchImportItem) {
  return (
    !item.identityConflict &&
    !["DUPLICATE_IN_LIBRARY", "DUPLICATE_IN_BATCH", "PARSE_FAILED"].includes(item.previewStatus)
  );
}
function initialReview(i: BatchImportItem): BatchReview {
  return {
    itemId: i.itemId,
    selected: i.previewStatus === "READY_FULLTEXT" || i.previewStatus === "MISSING_ATTACHMENT",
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
      {i.previewStatus === "UPGRADABLE_ABSTRACT" && (
        <label>
          <input
            type="checkbox"
            checked={v.allowUpgrade}
            onChange={(e) => change({ selected: e.target.checked, allowUpgrade: e.target.checked })}
          />{" "}
          允许升级为全文
        </label>
      )}
      {i.previewStatus === "NEEDS_CONFIRM" && (
        <div className="w-full grid gap-2 sm:grid-cols-[2fr_1fr_6rem]">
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

function Preview({ data, submit }: { data: Detail; submit: (s: BatchSubmission) => void }) {
  const [rows, setRows] = useState(() => data.items.map(initialReview));
  const [filter, setFilter] = useState("");
  const [online, setOnline] = useState(false);
  const [mode, setMode] = useState<PubMedImportMode>("PREFER_FULLTEXT");
  const [keep, setKeep] = useState(true);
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
        (data.items[n].previewStatus === "NEEDS_CONFIRM" &&
          (!v.confirmAttachment ||
            !v.title.trim() ||
            (v.year !== "" && (!/^\d{4}$/.test(v.year) || Number(v.year) > 2100))))),
  );
  return (
    <>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        {Object.entries({
          文献总数: s.total,
          已匹配有效全文: s.readyFulltext,
          缺失附件: s.missingAttachment,
          知识库已存在: s.duplicateInLibrary,
          包内重复: s.duplicateInBatch,
          可升级摘要: s.upgradableAbstract,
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
              {allowed(i) ? (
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
      <Button
        size="sm"
        disabled={!count || invalid >= 0}
        onClick={() =>
          submit({
            importMode: online ? mode : "PREFER_FULLTEXT",
            enrichMissingFulltext: online,
            preserveCollection: hasCollection && keep,
            items: rows,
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
        rows.forEach((s) => {
          const previous = known.current.get(s.sessionUid);
          if (
            previous &&
            previous.status !== "PREVIEW" &&
            previous.total > 0 &&
            previous.total < s.total
          )
            s.total = previous.total;
          observe(s);
        });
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
                <span>
                  {stage(s)} ·{" "}
                  {s.status === "UPLOADING"
                    ? uploadPercent(s) + "%"
                    : s.status === "PREVIEW"
                      ? s.total + " 篇"
                      : finished(s)
                        ? "已处理 " + s.completed + " 篇"
                        : s.completed + " / " + s.total}
                </span>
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

function Progress({ data: d }: { data: Detail }) {
  return (
    <>
      <p role="status">
        已完成 {d.completed} / {d.total} · 成功 {d.success} · 升级 {d.upgraded} · 跳过 {d.skipped} ·
        失败 {d.failed}
      </p>
      <progress className="w-full accent-brand" value={d.completed} max={d.total || 1} />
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
  async function run(label: string, action: (signal: AbortSignal) => Promise<Detail>) {
    controller.current?.abort();
    const c = new AbortController();
    controller.current = c;
    setBusy(label);
    setError("");
    try {
      const next = await action(c.signal);
      if (!c.signal.aborted) apply(next);
    } catch (e) {
      if (c.signal.aborted) return;
      const msg = e instanceof Error ? e.message : "";
      if (msg.includes("原始文件")) files.current = undefined;
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] ?? msg;
      setError(
        !detail.startsWith("API ") && /[\u4e00-\u9fff]/.test(detail)
          ? detail
          : "操作未完成，请检查网络或文件格式后重试。",
      );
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
    void run("正在取消", () => cancelBatchSessionApi(uid.current!));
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
        {data?.error && <p role="status">{data.error}</p>}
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
            />
          )}
          {data && !preview && !uploading && <Progress data={data} />}
        </fieldset>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {busy && preview && <span role="status">{busy}</span>}
          {data &&
            ["COMPLETED", "FAILED"].includes(data.status) &&
            data.items.some(
              (i) => i.status === "FAILED" || (i.status === "SKIPPED" && i.retryable),
            ) && (
              <Button
                size="sm"
                disabled={!!busy}
                onClick={() => void run("正在重试", () => retryBatchSessionApi(data.sessionUid))}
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
