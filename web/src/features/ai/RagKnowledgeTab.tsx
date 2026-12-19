import { AcademicLinks, EvidenceScope } from "./AcademicInfo";
import { useRef, useState } from "react";
import { Database, Search, Sparkles } from "lucide-react";
import { searchRagApi } from "@/api/service";
import { EVIDENCE_LEVEL_LABELS, type RagSearchHit } from "@/api/types";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { DocumentLibrary, documentError, type SourceChange } from "./DocumentLibrary";

export function RagKnowledgeTab({ onSourceChange }: { onSourceChange: SourceChange }) {
  const doctor = useAuthStore((s) => s.user?.role === "DOCTOR");
  const [error, setError] = useState("");
  const [retrievalMode, setRetrievalMode] = useState<"HYBRID" | "BM25_ONLY">("HYBRID");
  const [query, setQuery] = useState("糖尿病足 pH 7.5 4% LACS 释药率");
  const [hits, setHits] = useState<RagSearchHit[]>([]);
  const [latencyMs, setLatencyMs] = useState<number | null>(null);
  const [searching, setSearching] = useState(false);

  const searchVersion = useRef(0);
  function clearResults() {
    searchVersion.current++;
    setHits([]);
    setError("");
    setLatencyMs(null);
    setSearching(false);
  }

  const handleSearch = async () => {
    if (searching || !query.trim()) return;
    setError("");
    const version = ++searchVersion.current;
    setSearching(true);
    try {
      const res = await searchRagApi(query, retrievalMode);
      if (version !== searchVersion.current) return;
      setHits(res.hits);
      setLatencyMs(res.latencyMs);
    } catch (err) {
      if (version === searchVersion.current) setError(documentError(err));
    } finally {
      if (version === searchVersion.current) setSearching(false);
    }
  };

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 tabular-nums">
      {/* Left 7 Cols: Document Library + Drag & Drop Upload */}
      <div className={doctor ? "min-w-0 xl:col-span-7" : "min-w-0 xl:col-span-12"}>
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
            {doctor && (
              <SegmentedTabs<"HYBRID" | "BM25_ONLY">
                layoutGroup="rag-mode"
                size="sm"
                value={retrievalMode}
                onChange={(mode) => {
                  clearResults();
                  setRetrievalMode(mode);
                }}
                items={[
                  { value: "HYBRID", label: "Hybrid 混合检索" },
                  { value: "BM25_ONLY", label: "BM25-Only 离线兜底" },
                ]}
              />
            )}
          </div>

          <DocumentLibrary
            key={String(doctor)}
            doctor={doctor}
            onSourceChange={(ids, removed) => {
              clearResults();
              onSourceChange(ids, removed);
            }}
          />
        </div>
      </div>
      {doctor && (
        <div className="xl:col-span-5 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3.5">
          <div>
            <h3 className="text-sm font-semibold text-ink-primary flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-brand" />
              混合检索效果调试器
            </h3>
            <p className="text-[11px] text-ink-secondary mt-0.5">
              当前模式：
              <span className="font-mono font-semibold text-brand">
                {retrievalMode === "HYBRID" ? "混合检索" : "离线检索"}
              </span>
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
            {error ? (
              <p role="alert" className="text-xs text-red-600">
                {error}
              </p>
            ) : hits.length === 0 ? (
              <div className="rounded-xl bg-subtle/50 border border-hairline p-6 text-center text-xs text-ink-secondary">
                {latencyMs === null
                  ? "点击「调试检索」查看命中片段、上下文与相关性评分。"
                  : "未检索到相关文献。"}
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
                      重排 {hit.rerankScore.toFixed(3)}
                    </span>
                  </div>
                  <EvidenceScope scope={hit.contentScope} />
                  <AcademicLinks article={hit} compact />
                  <div className="text-[10px] text-ink-secondary font-mono flex items-center gap-2 flex-wrap">
                    <span>{EVIDENCE_LEVEL_LABELS[hit.evidenceLevel] ?? "证据等级未标注"}</span>
                    {(hit.sectionTitle || hit.pageRef) && (
                      <span>· {[hit.sectionTitle, hit.pageRef].filter(Boolean).join(" · ")}</span>
                    )}
                    <span>·</span>
                    <span className="tabular-nums">融合 {hit.rrfScore.toFixed(4)}</span>
                  </div>
                  <div className="rounded-lg bg-surface border border-hairline p-2 text-[11px]">
                    <div className="text-[10px] font-semibold text-brand mb-0.5">命中片段</div>
                    <p className="text-ink-primary leading-relaxed">{hit.childSnippet}</p>
                  </div>
                  <div className="rounded-lg bg-surface/60 border border-hairline/70 p-2 text-[11px]">
                    <div className="text-[10px] font-semibold text-ink-secondary mb-0.5">
                      扩展上下文
                    </div>
                    <p className="text-ink-secondary leading-relaxed">{hit.parentContext}</p>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
