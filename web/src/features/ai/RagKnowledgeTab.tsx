import { AcademicLinks, EvidenceScope } from "./AcademicInfo";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, Database, Search, Sparkles } from "lucide-react";
import { searchRagApi, subscribeToRagImports } from "@/api/service";
import {
  EVIDENCE_LEVEL_LABELS,
  type RagSearchHit,
  type RagSearchResult,
  type RagTranslationSource,
} from "@/api/types";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { DocumentLibrary, documentError, type SourceChange } from "./DocumentLibrary";

const sources: Record<RagTranslationSource, string> = {
  none: "",
  dictionary: "词典",
  ai: "AI",
  cache: "缓存",
  fallback: "回退",
};

function retrievalLabel({ mode, crossLingual }: RagSearchResult) {
  const name = mode.toLowerCase();
  if (name === "hybrid" || name.startsWith("hybrid_"))
    return crossLingual ? "中英文混合检索" : "混合检索";
  if (name === "bm25" || name.startsWith("bm25_"))
    return crossLingual ? "中英文离线 BM25 检索" : "离线 BM25 检索";
  return "未提供";
}

function SearchDiagnostics({ result }: { result: RagSearchResult }) {
  const { originalQuery, translatedQuery, translationSource, recallSources, latencyMs } = result;
  const english = /[A-Za-z]/.test(originalQuery) && !/[\u3400-\u9fff]/.test(originalQuery);
  const converted = translatedQuery?.trim();
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 rounded-xl border border-brand/15 bg-brand-soft/40 p-3 text-[11px] leading-relaxed text-ink-primary [&_dt]:text-ink-secondary [overflow-wrap:anywhere]">
      <dt>原始检索词</dt>
      <dd>{originalQuery}</dd>
      <dt>英文转换词</dt>
      <dd>
        {converted ||
          (english && translationSource === "none" ? "无需转换" : "未生成（使用原始检索词）")}
        {converted && sources[translationSource] && (
          <span className="ml-2 inline-block rounded-full bg-brand-soft px-2 text-brand">
            {sources[translationSource]}
          </span>
        )}
      </dd>
      <dt>检索方式</dt>
      <dd>{retrievalLabel(result)}</dd>
      <dt>召回来源</dt>
      <dd>{recallSources.join(" + ") || "未提供"}</dd>
      <dt>检索耗时</dt>
      <dd>{latencyMs} ms</dd>
    </dl>
  );
}

function groupHits(hits: RagSearchHit[]) {
  const groups = new Map<number, RagSearchHit[]>();
  for (const hit of hits) {
    const group = groups.get(hit.docId);
    if (group) group.push(hit);
    else groups.set(hit.docId, [hit]);
  }
  // Preserve first appearance across documents and rank only within each document.
  return Array.from(groups.values(), (group) =>
    group.sort((a, b) => b.rerankScore - a.rerankScore),
  );
}

function Passage({
  hit,
  additional = false,
  scoreLabel,
}: {
  hit: RagSearchHit;
  additional?: boolean;
  scoreLabel: string;
}) {
  const location = [hit.sectionTitle, hit.pageRef].filter(Boolean).join(" · ");
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-secondary">
        {location && <span>{location}</span>}
        {additional && (
          <span className="text-brand">
            {scoreLabel} {hit.rerankScore.toFixed(3)}
          </span>
        )}
      </div>
      <div className="rounded-lg bg-surface border border-hairline p-2 text-[11px]">
        <div className="font-semibold text-brand mb-0.5">命中片段</div>
        <p className="text-ink-primary leading-relaxed">{hit.childSnippet}</p>
      </div>
      <div className="rounded-lg bg-surface/60 border border-hairline/70 p-2 text-[11px] text-ink-secondary">
        <div className="font-semibold mb-0.5">扩展上下文</div>
        <p className="leading-relaxed">{hit.parentContext}</p>
      </div>
    </div>
  );
}

function DocumentHits({ hits, mode }: { hits: RagSearchHit[]; mode: string }) {
  const [expanded, setExpanded] = useState(false);
  const [first, ...others] = hits;
  // LiteratureEvidence supplies a single final relevance score.
  const scoreLabel = mode.endsWith("_rerank") ? "重排" : mode === "hybrid_rrf" ? "融合" : "相关性";
  return (
    <article className="rounded-xl bg-subtle/50 border border-hairline p-3 space-y-2 text-xs [overflow-wrap:anywhere]">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h4 className="font-semibold text-ink-primary leading-snug">{first.docTitle}</h4>
          {first.titleZh && <p className="mt-1 text-ink-secondary">{first.titleZh}</p>}
        </div>
        <span className="px-1.5 py-0.5 rounded bg-brand-soft text-brand font-mono text-[10px] shrink-0 tabular-nums">
          {scoreLabel} {first.rerankScore.toFixed(3)}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-secondary">
        <span>{EVIDENCE_LEVEL_LABELS[first.evidenceLevel] ?? "证据等级未标注"}</span>
        <EvidenceScope scope={first.contentScope} />
        <AcademicLinks article={first} compact />
      </div>
      <Passage hit={first} scoreLabel={scoreLabel} />
      {others.length > 0 && (
        <Button
          variant="ghost"
          size="xs"
          className="w-full text-brand"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          <ChevronDown size={14} className={expanded ? "rotate-180" : ""} />
          {expanded ? "收起其余片段" : "展开其余 " + others.length + " 个命中片段"}
        </Button>
      )}
      {expanded &&
        others.map((hit) => (
          <div key={hit.chunkId} className="border-t border-hairline pt-2">
            <Passage hit={hit} additional scoreLabel={scoreLabel} />
          </div>
        ))}
    </article>
  );
}

export function RagKnowledgeTab({ onSourceChange }: { onSourceChange: SourceChange }) {
  const doctor = useAuthStore((s) => s.user?.role === "DOCTOR");
  const [error, setError] = useState("");
  const [retrievalMode, setRetrievalMode] = useState<"HYBRID" | "BM25_ONLY">("HYBRID");
  const [query, setQuery] = useState("糖尿病足 pH 7.5 4% LACS 释药率");
  const [result, setResult] = useState<RagSearchResult>();
  const [searching, setSearching] = useState(false);

  const searchVersion = useRef(0);
  const clearResults = useCallback(() => {
    searchVersion.current++;
    setResult(undefined);
    setError("");
    setSearching(false);
  }, []);
  useEffect(() => subscribeToRagImports(clearResults), [clearResults]);

  const handleSearch = async () => {
    if (!doctor || searching || !query.trim()) return;
    setResult(undefined);
    setError("");
    const version = ++searchVersion.current;
    setSearching(true);
    try {
      const res = await searchRagApi(query, retrievalMode);
      if (version !== searchVersion.current) return;
      setResult(res);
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
        <div className="min-w-0 xl:col-span-5 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3.5">
          <div>
            <h3 className="text-sm font-semibold text-ink-primary flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-brand" />
              混合检索效果调试器
            </h3>
            <p className="text-[11px] text-ink-secondary mt-0.5">
              {result ? "实际模式" : "请求模式"}：
              <span className="font-semibold text-brand">
                {result
                  ? retrievalLabel(result)
                  : retrievalMode === "HYBRID"
                    ? "混合检索"
                    : "离线 BM25 检索"}
                {result?.mode.endsWith("_rerank") && " · 已重排"}
              </span>
            </p>
          </div>

          <div className="flex gap-2">
            <input
              type="text"
              value={query}
              aria-label="调试检索词"
              onChange={(e) => {
                clearResults();
                setQuery(e.target.value);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) void handleSearch();
              }}
              placeholder="输入医学术语或纳米酶实验关键词..."
              className="min-w-0 flex-1 px-3 py-2 rounded-xl bg-subtle border border-hairline text-xs focus:outline-none focus:border-brand"
            />
            <Button
              size="sm"
              onClick={() => void handleSearch()}
              disabled={searching || !query.trim()}
            >
              <Search className="w-3.5 h-3.5" />
              <span>{searching ? "检索中" : "调试检索"}</span>
            </Button>
          </div>

          {result && <SearchDiagnostics result={result} />}
          <div className="space-y-2.5 max-h-[460px] overflow-y-auto pr-1">
            {error ? (
              <p role="alert" className="text-xs text-red-600">
                {error}
              </p>
            ) : searching ? (
              <p role="status" className="text-xs text-ink-secondary">
                正在检索相关文献…
              </p>
            ) : !result?.hits.length ? (
              <div className="rounded-xl bg-subtle/50 border border-hairline p-6 text-center text-xs text-ink-secondary">
                {!result
                  ? "点击「调试检索」查看命中片段、上下文与相关性评分。"
                  : "未检索到相关文献。"}
              </div>
            ) : (
              groupHits(result.hits).map((hits) => (
                <DocumentHits key={hits[0].docId} hits={hits} mode={result.mode} />
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
