import { ExternalLink } from "lucide-react";
import { safeAcademicUrl } from "@/api/mappers";
import type { AcademicMetadata } from "@/api/types";

export function AcademicLinks({
  article,
  compact = false,
}: {
  article: AcademicMetadata;
  compact?: boolean;
}) {
  const links = [
    ["PubMed 原文", article.pubmedUrl, "https://pubmed.ncbi.nlm.nih.gov/"],
    ["PMC 全文", article.pmcUrl, "https://pmc.ncbi.nlm.nih.gov/"],
    ["DOI 链接", article.doiUrl, "https://doi.org/"],
  ] as const;
  const allowed = links.filter(([, url, prefix]) => safeAcademicUrl(url)?.startsWith(prefix));
  if (!allowed.length) return null;
  return (
    <div className="flex gap-2 flex-wrap text-brand text-[11px]">
      {allowed.map(([label, url]) => (
        <a
          key={label}
          href={url!}
          target="_blank"
          rel="noopener noreferrer"
          className={
            "inline-flex gap-1 items-center hover:underline " +
            (compact ? "" : "rounded-lg px-2 py-1 border border-brand/20 bg-brand-soft")
          }
        >
          {compact ? label.split(" ")[0] : label}
          <ExternalLink size={12} />
        </a>
      ))}
    </div>
  );
}

export function Bibliography({
  article: a,
  full = false,
}: {
  article: AcademicMetadata & { year: number; doiOrRef?: string };
  full?: boolean;
}) {
  const authors = a.authors ?? [];
  const names =
    full || authors.length <= 3 ? authors.join(", ") : authors.slice(0, 3).join(", ") + " 等";
  const journal = [names, a.journal, a.year || null].filter(Boolean).join(" · ");
  const fallback = a.pmid && a.doiOrRef === "PMID:" + a.pmid ? null : a.doiOrRef;
  const doi = a.doiNormalized ? "DOI: " + a.doiNormalized : fallback;
  const ids = [a.pmid && "PMID: " + a.pmid, a.pmcid && "PMCID: " + a.pmcid, doi]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="text-ink-secondary text-[11px] leading-relaxed tabular-nums [overflow-wrap:anywhere]">
      {journal && <p>{journal}</p>}
      {ids && <p>{ids}</p>}
    </div>
  );
}

export function EvidenceScope({
  scope,
  detail = false,
}: {
  scope?: string | null;
  detail?: boolean;
}) {
  const abstract = scope === "ABSTRACT_ONLY";
  const metadata = scope === "METADATA_ONLY";
  if (!abstract && !metadata && scope !== "FULL_TEXT") return null;
  return (
    <div
      className={
        "rounded-lg px-2 py-1 text-[11px] " +
        (abstract
          ? "bg-amber-50 text-amber-900"
          : metadata
            ? "bg-slate-100 text-slate-700"
            : "bg-emerald-50 text-emerald-800")
      }
    >
      <strong>{abstract ? "仅摘要入库" : metadata ? "仅元数据线索" : "全文证据"}</strong>
      {abstract &&
        (detail ? (
          <p>
            该引用来自 PubMed
            摘要入库文献，仅覆盖摘要结论，不含全文方法学与完整数据，请跳转原文核验。
          </p>
        ) : (
          " · 不含全文方法与完整数据"
        ))}
      {metadata &&
        (detail ? (
          <p>该文献仅保存题录信息与原文链接，请点击下方入口查阅原文。</p>
        ) : (
          " · 不含摘要与全文"
        ))}
    </div>
  );
}
