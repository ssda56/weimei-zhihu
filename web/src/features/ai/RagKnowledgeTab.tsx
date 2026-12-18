import { useState, type DragEvent } from "react";
import {
  CheckCircle2,
  Database,
  FileUp,
  Search,
  Sparkles,
} from "lucide-react";
import { searchRagApi, uploadKnowledgeDocApi } from "@/api/service";
import type { KnowledgeDocument, RagSearchHit } from "@/api/types";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import { formatDateOnly } from "@/lib/formatters";
import { useTelemetryStore } from "@/stores/telemetryStore";

export function RagKnowledgeTab() {
  const docs = useTelemetryStore((s) => s.knowledgeDocs);
  const addKnowledgeDoc = useTelemetryStore((s) => s.addKnowledgeDoc);

  const [retrievalMode, setRetrievalMode] = useState<"HYBRID" | "BM25_ONLY">("HYBRID");
  const [query, setQuery] = useState("糖尿病足 pH 7.5 4% LACS 释药率");
  const [hits, setHits] = useState<RagSearchHit[]>([]);
  const [latencyMs, setLatencyMs] = useState<number | null>(null);
  const [searching, setSearching] = useState(false);

  const [uploadStatus, setUploadStatus] = useState<string | null>(null);
  const [isDragging, setIsDragging] = useState(false);

  const handleSearch = async () => {
    setSearching(true);
    try {
      const res = await searchRagApi(query, retrievalMode);
      setHits(res.hits);
      setLatencyMs(res.latencyMs);
    } finally {
      setSearching(false);
    }
  };

  const handleUpload = async (fileOrName: File | string) => {
    const label = fileOrName instanceof File ? fileOrName.name : fileOrName;
    setUploadStatus(`正在解析 ${label} 并执行指纹去重与分段索引...`);
    try {
      const res = await uploadKnowledgeDocApi(
        fileOrName,
        "SCI_PAPER",
        "LEVEL_2",
        docs,
      );
      if (res.duplicate) {
        setUploadStatus(`已触发重复文献拦截：《${res.doc.title}》已在知识库中，跳过重复入库。`);
      } else {
        addKnowledgeDoc(res.doc);
        setUploadStatus(`入库成功：《${res.doc.title}》已切分 ${res.doc.chunkCount} 个知识片段并完成索引。`);
      }
    } catch (err) {
      setUploadStatus(err instanceof Error ? `入库失败：${err.message}` : "文献入库失败，请重试。");
    }
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    const file = e.dataTransfer.files[0];
    if (file) {
      void handleUpload(file);
    }
  };

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
      {/* Left 7 Cols: Document Library + Drag & Drop Upload */}
      <div className="xl:col-span-7 space-y-4">
        <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-ink-primary flex items-center gap-2">
                <Database className="w-4 h-4 text-brand" />
                独立医学文献知识库
              </h3>
              <p className="text-[11px] text-ink-secondary mt-0.5">
                支持文献自动去重、分层切片与离线安全检索，保障临床引用可溯源
              </p>
            </div>
            <SegmentedTabs<"HYBRID" | "BM25_ONLY">
              layoutGroup="rag-mode"
              size="sm"
              value={retrievalMode}
              onChange={setRetrievalMode}
              items={[
                { value: "HYBRID", label: "Hybrid 混合检索" },
                { value: "BM25_ONLY", label: "BM25-Only 离线兜底" },
              ]}
            />
          </div>

          {/* Drag-drop upload zone */}
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setIsDragging(true);
            }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={handleDrop}
            className={`rounded-xl border-2 border-dashed p-4 text-center transition-colors ${
              isDragging
                ? "border-brand bg-brand-soft/60"
                : "border-hairline bg-subtle/40 hover:border-brand/40"
            }`}
          >
            <FileUp className="w-6 h-6 text-brand mx-auto" />
            <div className="text-xs font-medium text-ink-primary mt-1.5">
              拖拽 PDF / Markdown / DOCX 医学文献至此，或点击快速模拟入库
            </div>
            <div className="mt-2.5 flex items-center justify-center gap-2 flex-wrap">
              <label className="cursor-pointer inline-flex items-center px-3 py-1.5 rounded-xl bg-surface border border-hairline text-xs font-medium text-ink-primary hover:border-brand">
                <span>选择本地文件</span>
                <input
                  type="file"
                  accept=".pdf,.md,.docx"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) void handleUpload(f);
                  }}
                />
              </label>
              <Button
                size="xs"
                variant="secondary"
                onClick={() =>
                  void handleUpload("2026_慢性难愈合创面纳米酶敷料临床转化专家共识.md")
                }
              >
                导入示例专家共识
              </Button>
            </div>
            {uploadStatus ? (
              <div className="mt-2.5 text-[11px] text-brand font-medium">
                {uploadStatus}
              </div>
            ) : null}
          </div>

          {/* Document table */}
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="bg-subtle/80 border-b border-hairline text-[11px] text-ink-secondary">
                  <th className="py-2 px-3">文献标题与引用号</th>
                  <th className="py-2 px-2">证据等级</th>
                  <th className="py-2 px-2">分块数</th>
                  <th className="py-2 px-2">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {docs.map((doc: KnowledgeDocument) => (
                  <tr key={doc.id} className="hover:bg-subtle/40">
                    <td className="py-2.5 px-3">
                      <div className="font-semibold text-ink-primary leading-snug">
                        {doc.title}
                      </div>
                      <div className="text-[10px] text-ink-secondary mt-0.5 font-mono">
                        {doc.sourceType} · {doc.doiOrRef} · sha256:{doc.fileSha256.slice(0, 10)}… ·{" "}
                        {formatDateOnly(doc.createdAt)}
                      </div>
                    </td>
                    <td className="py-2.5 px-2 whitespace-nowrap">
                      <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-blue-50 text-blue-700 border border-blue-200">
                        {doc.evidenceLevel}
                      </span>
                    </td>
                    <td className="py-2.5 px-2 font-mono tabular-nums">
                      {doc.chunkCount}
                    </td>
                    <td className="py-2.5 px-2 whitespace-nowrap">
                      <span className="inline-flex items-center gap-1 text-[11px] text-emerald-700 font-medium">
                        <CheckCircle2 className="w-3 h-3" />
                        {doc.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Right 5 Cols: Built-in Retrieval Debugger */}
      <div className="xl:col-span-5 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3.5">
        <div>
          <h3 className="text-sm font-semibold text-ink-primary flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-brand" />
            混合检索效果调试器 (RRF + Rerank + Parent 扩展)
          </h3>
          <p className="text-[11px] text-ink-secondary mt-0.5">
            当前模式：<span className="font-mono font-semibold text-brand">{retrievalMode}</span>
            {latencyMs !== null ? ` · 最近检索耗时 ${latencyMs} ms` : ""}
          </p>
        </div>

        <div className="flex gap-2">
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void handleSearch();
            }}
            placeholder="输入医学术语或纳米酶实验关键词..."
            className="flex-1 px-3 py-2 rounded-xl bg-subtle border border-hairline text-xs focus:outline-none focus:border-brand"
          />
          <Button size="sm" onClick={() => void handleSearch()} disabled={searching}>
            <Search className="w-3.5 h-3.5" />
            <span>{searching ? "检索中" : "调试检索"}</span>
          </Button>
        </div>

        <div className="space-y-2.5 max-h-[460px] overflow-y-auto pr-1">
          {hits.length === 0 ? (
            <div className="rounded-xl bg-subtle/50 border border-hairline p-6 text-center text-xs text-ink-secondary">
              点击「调试检索」查看 Child 精准命中片段、Parent 扩展上下文以及 RRF / Rerank 分数。
            </div>
          ) : (
            hits.map((hit) => (
              <div
                key={hit.chunkId}
                className="rounded-xl bg-subtle/50 border border-hairline p-3 space-y-2 text-xs"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="font-semibold text-ink-primary leading-snug">
                    {hit.docTitle}
                  </div>
                  <span className="px-1.5 py-0.5 rounded bg-brand-soft text-brand font-mono text-[10px] shrink-0 tabular-nums">
                    Rerank {hit.rerankScore.toFixed(3)}
                  </span>
                </div>
                <div className="text-[10px] text-ink-secondary font-mono flex items-center gap-2 flex-wrap">
                  <span>{hit.evidenceLevel}</span>
                  <span>·</span>
                  <span>{hit.sectionTitle} ({hit.pageRef})</span>
                  <span>·</span>
                  <span className="tabular-nums">RRF {hit.rrfScore.toFixed(4)}</span>
                </div>
                <div className="rounded-lg bg-surface border border-hairline p-2 text-[11px]">
                  <div className="text-[10px] font-semibold text-brand mb-0.5">
                    Child 命中片段
                  </div>
                  <p className="text-ink-primary leading-relaxed">{hit.childSnippet}</p>
                </div>
                <div className="rounded-lg bg-surface/60 border border-hairline/70 p-2 text-[11px]">
                  <div className="text-[10px] font-semibold text-ink-secondary mb-0.5">
                    Parent 扩展上下文
                  </div>
                  <p className="text-ink-secondary leading-relaxed">{hit.parentContext}</p>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
