import { useState } from "react";
import { Search, Languages } from "lucide-react";
import { translatePubMedQueryApi } from "@/api/service";
import {
  PUBMED_STUDY_TYPE_LABELS,
  PUBMED_TRANSLATION_LABELS,
  type PubMedQueryTranslation,
  type PubMedSearchParams,
} from "@/api/types";
import { Button } from "@/components/ui/Primitives";

const field =
  "border border-hairline rounded-lg bg-surface focus:border-brand outline-none px-2 py-1.5";
type Filters = Pick<
  PubMedSearchParams,
  "yearFrom" | "yearTo" | "sort" | "studyTypes" | "fulltextOnly"
>;

export function PubMedSearchForm({
  search,
  reset,
  run,
}: {
  search: (params: PubMedSearchParams) => Promise<void>;
  reset: () => void;
  run: (label: string, task: () => Promise<void>) => void;
}) {
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<PubMedQueryTranslation>();
  const [expression, setExpression] = useState("");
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
    reset();
  }
  function submit(onlyTranslate: boolean) {
    run(onlyTranslate ? "正在生成检索式…" : "正在检索 PubMed…", async () => {
      let term = expression.trim().replace(/\s+/g, " ");
      if (!preview || onlyTranslate) {
        const result = await translatePubMedQueryApi(query.trim(), ai);
        setPreview(result);
        setExpression(result.translatedQuery);
        term = result.translatedQuery.trim();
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
              clear();
            }}
          />{" "}
          AI 辅助转换
        </label>
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={!query.trim()}
          onClick={() => {
            reset();
            submit(true);
          }}
        >
          <Languages size={15} />
          生成英文检索式
        </Button>
        <Button type="submit" size="sm" disabled={!query.trim()}>
          <Search size={15} />
          {preview ? "按当前检索式检索" : "检索"}
        </Button>
      </div>
      {preview && (
        <details open className="bg-subtle rounded-xl p-2">
          <summary className="cursor-pointer text-brand">
            检索式预览 · {PUBMED_TRANSLATION_LABELS[preview.translationMode] ?? "医学词转换"}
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
              reset();
            }}
          />
          {preview.warnings.length > 0 && (
            <p className="text-amber-800">部分术语未覆盖，请核对检索式。</p>
          )}
          {preview.translationMode === "direct_identifier" &&
            expression === preview.translatedQuery && (
              <p>按标识符直接定位文献，不应用关键词筛选条件。</p>
            )}
        </details>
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
