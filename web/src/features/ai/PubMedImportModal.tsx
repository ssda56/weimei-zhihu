import { useState, useEffect, useRef } from "react";
import { RefreshCw } from "lucide-react";
import {
  fetchPubMedImportJobApi,
  importPubMedDocsApi,
  restoreKnowledgeDocApi,
  retryPubMedImportJobApi,
  searchPubMedApi,
} from "@/api/service";
import {
  PUBMED_IMPORT_ITEM_STATUS_LABELS as labels,
  type PubMedImportJob,
  type PubMedImportRequestItem,
  type PubMedSearchParams,
  type PubMedSearchResult,
} from "@/api/types";
import { Button, Dialog } from "@/components/ui/Primitives";
import { GENERATING_QUERY, PubMedSearchForm } from "./PubMedSearchForm";
import { canImport, PubMedArticleCard, suggestion } from "./PubMedArticleCard";
import { EvidenceScope } from "./AcademicInfo";

function Progress({
  job,
  retry,
  titles,
}: {
  job: PubMedImportJob;
  retry: () => void;
  titles: Map<string, string>;
}) {
  const counts = new Map<string, number>();
  for (const item of job.items) counts.set(item.status, (counts.get(item.status) ?? 0) + 1);
  return (
    <section className="space-y-2 rounded-xl bg-subtle p-3">
      <div className="flex gap-2 flex-wrap items-center">
        <strong>
          导入进度 {job.completed} / {job.total}
        </strong>
        {Object.entries(labels).map(
          ([status, label]) =>
            counts.has(status) && (
              <span key={status}>
                {label} {counts.get(status)}
              </span>
            ),
        )}
        {job.status === "FAILED" && job.failed > 0 && (
          <Button className="ml-auto" size="xs" variant="outline" onClick={retry}>
            <RefreshCw size={13} />
            重试失败篇目（{job.failed}）
          </Button>
        )}
      </div>
      <progress className="w-full h-2 accent-brand" max={job.total} value={job.completed} />
      <ul className="max-h-32 overflow-auto divide-y divide-hairline">
        {job.items.map((item) => (
          <li key={item.pmid} className="flex gap-2 items-center py-1 flex-wrap">
            <span>PMID {item.pmid}</span>
            <span className="truncate flex-1 min-w-20">{titles.get(item.pmid)}</span>
            <span className={item.status === "FAILED" ? "text-red-700" : "text-ink-secondary"}>
              {labels[item.status] ?? "状态待核对"} {item.error}
            </span>
            <EvidenceScope scope={item.contentScope} />
          </li>
        ))}
      </ul>
    </section>
  );
}

export function PubMedImportModal({
  close,
  refresh,
  restored,
}: {
  close: () => void;
  refresh: () => void;
  restored: (id: number) => void;
}) {
  const [params, setParams] = useState<PubMedSearchParams>();
  const [result, setResult] = useState<PubMedSearchResult>();
  const [reviews, setReviews] = useState<Record<string, PubMedImportRequestItem>>({});
  const [selected, select] = useState<string[]>([]);
  const [job, setJob] = useState<PubMedImportJob>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [paused, setPaused] = useState(false);
  const [message, setMessage] = useState("");

  const running = job?.status === "QUEUED" || job?.status === "FETCHING";
  const locked = !!busy || (running && !paused);
  const items = result?.items ?? [];
  const eligible = items.filter(canImport).map((a) => a.pmid);
  const all = eligible.length > 0 && eligible.every((id) => selected.includes(id));
  const pages = result ? Math.ceil(result.total / result.pageSize) : 0;

  function reset() {
    setResult(undefined);
    setJob(undefined);
    setError("");
    setMessage("");
    select([]);
    setReviews({});
  }
  async function run(label: string, task: () => Promise<void>) {
    if (locked || running) return;
    setBusy(label);
    setError("");
    setMessage("");
    try {
      await task();
    } catch (e) {
      setError(
        e instanceof Error && !(e instanceof TypeError) ? e.message : "操作未完成，请稍后重试。",
      );
    } finally {
      setBusy("");
    }
  }
  async function search(request: PubMedSearchParams) {
    reset();
    setBusy((current) => current === GENERATING_QUERY ? "正在检索 PubMed…" : current);
    const data = await searchPubMedApi(request);
    setParams(request);
    setResult(data);
    setReviews(Object.fromEntries(data.items.map((a) => [a.pmid, suggestion(a)])));
  }
  function page(number: number) {
    if (params) void run("正在加载检索结果…", () => search({ ...params, page: number }));
  }
  function restore(id: number) {
    void run("正在恢复文献…", async () => {
      try {
        await restoreKnowledgeDocApi(id);
      } catch {
        throw new Error("未能确认恢复结果，请在知识库回收站核对文献后重试。");
      }
      setResult(
        (prev) =>
          prev && {
            ...prev,
            items: prev.items.map((a) =>
              a.localDocId === id ? { ...a, localStatus: "IN_LIBRARY" } : a,
            ),
          },
      );
      setMessage("文献已从回收站恢复。");
      restored(id);
    });
  }
  function submit(ids: string[]) {
    void run("正在提交导入任务…", async () => {
      const batch = await importPubMedDocsApi(ids.map((id) => reviews[id]));
      setJob(batch);
      select([]);
    });
  }
  function retry() {
    if (!job || job.status !== "FAILED") return;
    void run("正在重试失败篇目…", async () => setJob(await retryPubMedImportJobApi(job.jobId)));
  }

  useEffect(() => {
    if (!job || !running || paused) return;
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const next = await fetchPubMedImportJobApi(job.jobId);
        if (current) setJob(next);
      } catch (e) {
        if (current) {
          setPaused(true);
          setError(e instanceof Error ? e.message : "无法获取进度。");
        }
      }
    }, 1200);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [job, running, paused]);

  // Apply server-confirmed outcomes only. Retrying replaces the batch with its failed subset.
  const applied = useRef<PubMedImportJob | undefined>(undefined);
  useEffect(() => {
    if (!job || job === applied.current) return;
    const previous = applied.current;
    applied.current = job;
    const confirmed = job.items.filter((i) =>
      ["IMPORTED", "UPGRADED", "DUPLICATE", "IN_TRASH"].includes(i.status),
    );
    if (!confirmed.length) return;
    setResult(
      (prev) =>
        prev && {
          ...prev,
          items: prev.items.map((a) => {
            const item = confirmed.find((i) => i.pmid === a.pmid);
            if (!item) return a;
            return {
              ...a,
              localDocId: item.docId,
              localContentScope: item.contentScope,
              localStatus: item.status === "IN_TRASH" ? "IN_TRASH" : "IN_LIBRARY",
            };
          }),
        },
    );
    if (
      confirmed.some(
        (i) =>
          (i.status === "IMPORTED" || i.status === "UPGRADED") &&
          (job.jobId !== previous?.jobId ||
            !previous.items.some((p) => p.pmid === i.pmid && p.status === i.status)),
      )
    )
      refresh();
  }, [job, refresh]);

  return (
    <Dialog open title="从 PubMed 导入" maxWidth="max-w-5xl" closeDisabled={locked} onClose={close}>
      <div className="text-xs space-y-3 tabular-nums accent-brand">
        {busy && busy !== GENERATING_QUERY && (
          <p role="status" className="text-brand">
            {busy}
          </p>
        )}
        {message && (
          <p role="status" className="text-brand">
            {message}
          </p>
        )}
        {error && (
          <p role="alert" className="bg-amber-50 text-amber-900 p-2 rounded-lg">
            {error}
          </p>
        )}
        {paused && (
          <div>
            进度查询已暂停，后台任务可能仍在运行。
            <Button
              size="xs"
              variant="outline"
              onClick={() => {
                setPaused(false);
                setError("");
              }}
            >
              继续查询进度
            </Button>
          </div>
        )}
        <fieldset disabled={!!busy || running} className="space-y-3 min-w-0">
          <PubMedSearchForm
            generating={busy === GENERATING_QUERY}
            run={run}
            search={search}
            reset={reset}
          />
          {job && (
            <Progress
              job={job}
              retry={retry}
              titles={new Map(items.map((a) => [a.pmid, a.title]))}
            />
          )}
          {result && (
            <>
              <div className="flex flex-wrap gap-2 items-center">
                <label className="flex gap-1 items-center">
                  <input
                    type="checkbox"
                    checked={all}
                    ref={(el) => {
                      if (el) el.indeterminate = selected.length > 0 && !all;
                    }}
                    disabled={!eligible.length}
                    onChange={() => select(all ? [] : eligible)}
                  />
                  全选当前页可导入文献
                </label>
                <span>已勾选 {selected.length} 篇</span>
                <Button
                  className="ml-auto"
                  size="sm"
                  disabled={!selected.length}
                  onClick={() => submit(selected)}
                >
                  批量导入所选（{selected.length}）
                </Button>
              </div>
              <div className="max-h-[42vh] overflow-y-auto space-y-2 pr-1">
                {!items.length && (
                  <p className="py-6 text-center text-ink-secondary">
                    未找到匹配文献，请调整关键词或筛选条件。
                  </p>
                )}
                {items.map((a) => (
                  <PubMedArticleCard
                    key={a.pmid}
                    article={a}
                    review={reviews[a.pmid]}
                    change={(v) => setReviews({ ...reviews, [a.pmid]: v })}
                    checked={selected.includes(a.pmid)}
                    toggle={() =>
                      select(
                        selected.includes(a.pmid)
                          ? selected.filter((id) => id !== a.pmid)
                          : [...selected, a.pmid],
                      )
                    }
                    submit={() => submit([a.pmid])}
                    restore={restore}
                  />
                ))}
              </div>
              <div className="flex justify-end items-center gap-2">
                <span className="mr-auto">
                  共 {result.total} 条 · 第 {result.page} / {Math.max(1, pages)} 页
                </span>
                <Button
                  size="xs"
                  variant="outline"
                  disabled={result.page <= 1}
                  onClick={() => page(result.page - 1)}
                >
                  上一页
                </Button>
                <Button
                  size="xs"
                  variant="outline"
                  disabled={result.page >= pages || result.page >= 10000}
                  onClick={() => page(result.page + 1)}
                >
                  下一页
                </Button>
              </div>
            </>
          )}
        </fieldset>
      </div>
    </Dialog>
  );
}
