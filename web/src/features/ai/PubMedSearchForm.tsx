import { useState } from "react";
import { Search, Languages, Loader2 } from "lucide-react";
import { translatePubMedQueryApi } from "@/api/service";
import {
  PUBMED_STUDY_TYPE_LABELS,
  PUBMED_TRANSLATION_LABELS,
  type PubMedQueryTranslation,
  type PubMedSearchParams,
  type PubMedTranslationFallbackReason,
} from "@/api/types";
import { Button } from "@/components/ui/Primitives";

export const GENERATING_QUERY = "正在生成英文检索式…";

const fallbackMessages: Record<PubMedTranslationFallbackReason, string> = {
  ai_timeout: "AI 辅助转换超时。",
  ai_service_error: "AI 辅助转换服务暂时不可用。",
  ai_invalid_response: "AI 返回的检索式无效。",
  dictionary_uncovered: "医学词典未覆盖输入的术语。",
};

function generationError(message: string, retained: boolean) {
  return new Error(
    [
      message,
      retained ? "已保留当前检索式。" : "",
      message.includes("请重新生成") ? "" : "请重新生成。",
    ].filter(Boolean).join(" "),
  );
}

const field =
  "border border-hairline rounded-lg bg-surface focus:border-brand outline-none px-2 py-1.5";
type Filters = Pick<
  PubMedSearchParams,
  "yearFrom" | "yearTo" | "sort" | "studyTypes" | "fulltextOnly"
>;

export function PubMedSearchForm({
  generating,
  search,
  reset,
  run,
}: {
  generating: boolean;
  search: (params: PubMedSearchParams) => Promise<void>;
  reset: () => void;
  run: (label: string, task: () => Promise<void>) => void;
}) {
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<PubMedQueryTranslation>();
  const [expression, setExpression] = useState("");
  const [manualEdited, setManualEdited] = useState(false);
  const [retryGeneration, setRetryGeneration] = useState(false);
  const [ai, setAi] = useState(false);
  const [filters, setFilters] = useState<Filters>({
    sort: "relevance",
    studyTypes: [],
    fulltextOnly: false,
  });
  function change(patch: Partial<Filters>) {
    setFilters({ ...filters, ...patch });
    reset();
  }
  function clear() {
    setPreview(undefined);
    setExpression("");
    setManualEdited(false);
    setRetryGeneration(false);
    reset();
  }
  function submit(onlyTranslate: boolean) {
    const translate = !preview || onlyTranslate;
    run(translate ? GENERATING_QUERY : "正在检索 PubMed…", async () => {
      let term = expression.trim().replace(/\s+/g, " ");
      if (translate) {
        let result: PubMedQueryTranslation;
        try {
          result = await translatePubMedQueryApi(query.trim(), ai);
        } catch (error) {
          setRetryGeneration(true);
          const message = error instanceof Error && !(error instanceof TypeError)
            ? error.message
            : "检索式生成服务暂时不可用。";
          throw generationError(message, !!term);
        }
        const nextTerm = result.translatedQuery.trim();
        const aiFailed = result.fallbackReason?.startsWith("ai_");
        if (!nextTerm || (aiFailed && term)) {
          setRetryGeneration(true);
          const message =
            result.warnings[0]?.trim() ||
            (result.fallbackReason && fallbackMessages[result.fallbackReason]) ||
            "未生成有效的英文检索式。";
          throw generationError(message, !!term);
        }
        setRetryGeneration(false);
        setPreview(result);
        setExpression(nextTerm);
        setManualEdited(false);
        term = nextTerm;
      }
      if (onlyTranslate) return;
      if (!term) throw new Error("请补充英文检索式后再检索。");
      if (filters.yearFrom && filters.yearTo && filters.yearFrom > filters.yearTo)
        throw new Error("起始年不能晚于结束年。");
      await search({
        ...filters,
        query: query.trim(),
        translatedQuery: term,
        page: 1,
        pageSize: 10,
      });
    });
  }
  function regenerate() {
    reset();
    submit(true);
  }
  const aiFallback = preview?.fallbackReason?.startsWith("ai_");
  return (
    <form
      className="space-y-2"
      autoComplete="off"
      onSubmit={(e) => {
        e.preventDefault();
        submit(false);
      }}
    >
      <p className="text-ink-secondary">
        仅输入医学关键词或文献标识符，请勿输入患者姓名、床号或病历信息。
      </p>
      <div className="flex gap-2 flex-wrap items-center">
        <input
          aria-label="PubMed 检索词"
          className={field + " flex-1 min-w-48"}
          placeholder="中英文医学关键词、PMID、DOI 或 PubMed 链接"
          value={query}
          maxLength={500}
          required
          onChange={(e) => {
            setQuery(e.target.value);
            clear();
          }}
        />
        <label>
          <input
            type="checkbox"
            checked={ai}
            onChange={(e) => {
              setAi(e.target.checked);
              reset();
            }}
          />{" "}
          AI 辅助转换
        </label>
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={generating || !query.trim()}
          onClick={regenerate}
        >
          {generating ? <Loader2 size={15} className="animate-spin" /> : <Languages size={15} />}
          {generating ? "生成中…" : "生成英文检索式"}
        </Button>
        <Button type="submit" size="sm" disabled={!query.trim()}>
          <Search size={15} />
          {preview ? "按当前检索式检索" : "检索"}
        </Button>
      </div>
      {generating && (
        <p role="status" aria-busy="true" className="text-brand">
          {ai ? "正在通过 AI 生成英文检索式，请稍候…" : GENERATING_QUERY}
        </p>
      )}
      {preview && (
        <details open className="bg-subtle rounded-xl p-2">
          <summary className="cursor-pointer text-brand">
            检索式预览 · {PUBMED_TRANSLATION_LABELS[preview.translationMode] ?? "医学词转换"}
            {manualEdited && " · 已手动编辑"}
            {[...new Set(preview.matchedTerms)].map((term) => (
              <span key={term} className="inline-block ml-2 bg-brand-soft px-2 rounded-full">
                {term}
              </span>
            ))}
          </summary>
          <textarea
            className={field + " w-full mt-2"}
            aria-label="英文检索式"
            rows={2}
            maxLength={2000}
            value={expression}
            onChange={(e) => {
              setExpression(e.target.value);
              setManualEdited(true);
              reset();
            }}
          />
          {preview.translationMode === "direct_identifier" &&
            expression === preview.translatedQuery && (
              <p>按标识符直接定位文献，不应用关键词筛选条件。</p>
            )}
        </details>
      )}
      {!generating && (retryGeneration || aiFallback || !!preview?.warnings.length) && (
        <div className="space-y-1 rounded-lg bg-amber-50 p-2 text-amber-900">
          {aiFallback && <strong>AI 转换未完成，已采用医学词典结果，请核对检索范围。</strong>}
          {preview?.warnings.map((warning, index) => <p key={index}>{warning}</p>)}
          {aiFallback && preview?.fallbackReason && !preview.warnings.length && (
            <p>{fallbackMessages[preview.fallbackReason]}</p>
          )}
          {(retryGeneration || aiFallback) && (
            <Button type="button" size="xs" variant="outline" onClick={regenerate}>
              重新生成
            </Button>
          )}
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap">
        <span>发表年份</span>
        <input
          type="number"
          className={field + " w-20"}
          aria-label="起始年"
          placeholder="起始年"
          min="1000"
          max="9999"
          onChange={(e) => change({ yearFrom: Number(e.target.value) || undefined })}
        />{" "}
        至
        <input
          type="number"
          className={field + " w-20"}
          aria-label="结束年"
          placeholder="结束年"
          min="1000"
          max="9999"
          onChange={(e) => change({ yearTo: Number(e.target.value) || undefined })}
        />
        <label>
          <input
            type="checkbox"
            checked={filters.fulltextOnly}
            onChange={(e) => change({ fulltextOnly: e.target.checked })}
          />{" "}
          优先筛选开放全文
        </label>
        <select
          className={field + " ml-auto"}
          aria-label="排序"
          onChange={(e) => change({ sort: e.target.value as Filters["sort"] })}
        >
          <option value="relevance">相关性</option>
          <option value="pub_date">发表时间降序</option>
        </select>
      </div>
      <div className="flex gap-2 flex-wrap items-center">
        研究类型
        {(Object.keys(PUBMED_STUDY_TYPE_LABELS) as Filters["studyTypes"])
          .filter((k) => k !== "OTHER")
          .map((k) => (
            <label key={k}>
              <input
                type="checkbox"
                checked={filters.studyTypes.includes(k)}
                onChange={(e) =>
                  change({
                    studyTypes: e.target.checked
                      ? [...filters.studyTypes, k]
                      : filters.studyTypes.filter((t) => t !== k),
                  })
                }
              />{" "}
              {PUBMED_STUDY_TYPE_LABELS[k]}
            </label>
          ))}
      </div>
    </form>
  );
}
