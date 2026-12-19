import { Fragment, type ReactNode } from "react";
import { limitedScopeLabel, type LiteratureCitation } from "@/api/types";
import { cn } from "@/lib/utils";

interface SafeMarkdownProps {
  content: string;
  citations?: LiteratureCitation[];
  onCitationClick?: (citation: LiteratureCitation) => void;
  className?: string;
}

/**
 * Pure React Markdown renderer with ZERO `dangerouslySetInnerHTML` (XSS-safe).
 * Supports headings, blockquotes, unordered/ordered lists, bold, inline code,
 * and interactive clickable `[1][2]` citation pills with hover snippet tooltips.
 */
export function SafeMarkdown({
  content,
  citations = [],
  onCitationClick,
  className,
}: SafeMarkdownProps) {
  const citationMap = new Map<number, LiteratureCitation>(
    citations.map((c) => [c.id, c]),
  );

  const renderInline = (text: string): ReactNode[] => {
    // Match **bold**, `code`, or [1] citation markers
    const regex = /(\*\*[^*]+\*\*|`[^`]+`|\[\d+\])/g;
    const parts = text.split(regex);
    return parts.map((part, idx) => {
      if (!part) return null;
      if (part.startsWith("**") && part.endsWith("**")) {
        return (
          <strong key={idx} className="font-semibold text-ink-primary">
            {part.slice(2, -2)}
          </strong>
        );
      }
      if (part.startsWith("`") && part.endsWith("`")) {
        return (
          <code
            key={idx}
            className="px-1.5 py-0.5 mx-0.5 rounded-md bg-subtle border border-hairline font-mono text-[12px] text-ink-primary"
          >
            {part.slice(1, -1)}
          </code>
        );
      }
      const citeMatch = /^\[(\d+)\]$/.exec(part);
      if (citeMatch) {
        const citeId = Number(citeMatch[1]);
        const cite = citationMap.get(citeId);
        if (!cite) {
          return (
            <span
              key={idx}
              className="inline-flex items-center px-1.5 py-0.2 mx-0.5 rounded-full text-[11px] font-medium bg-blue-50 text-blue-700 border border-blue-200"
            >
              [{citeId}]
            </span>
          );
        }
        return (
          <span key={idx} className="relative inline-block group align-baseline mx-0.5">
            <button
              type="button"
              onClick={() => onCitationClick?.(cite)}
              className="inline-flex items-center px-1.5 py-0.2 rounded-full text-[11px] font-semibold bg-blue-50 text-blue-700 border border-blue-200 hover:bg-blue-600 hover:text-white transition-colors cursor-pointer"
            >
              [{citeId}]
              {limitedScopeLabel(cite.contentScope) && (
                <span className="ml-1 rounded bg-amber-50 px-1 text-amber-900">
                  {limitedScopeLabel(cite.contentScope)}
                </span>
              )}
              {cite.sourceRemoved && <span className="ml-1 rounded bg-amber-50 text-amber-800 px-1">已移出</span>}
            </button>
            <span className="pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity duration-150 absolute z-30 left-1/2 -translate-x-1/2 bottom-full mb-1.5 w-64 p-2.5 rounded-xl bg-surface border border-hairline shadow-lg text-left">
              <span className="block text-[11px] font-semibold text-ink-primary line-clamp-2">
                {cite.title}
              </span>
              <span className="block text-[10px] text-ink-secondary mt-1 line-clamp-3 leading-relaxed">
                {cite.excerpt}
              </span>
              <span className="block text-[10px] text-blue-600 mt-1 font-medium">
                点击查看原文高亮抽屉 →
              </span>
            </span>
          </span>
        );
      }
      return <Fragment key={idx}>{part}</Fragment>;
    });
  };

  const lines = content.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    if (trimmed.startsWith("### ")) {
      blocks.push(
        <h4
          key={`h3-${i}`}
          className="text-sm font-semibold text-ink-primary mt-3 first:mt-0 mb-1.5"
        >
          {renderInline(trimmed.slice(4))}
        </h4>,
      );
      i += 1;
      continue;
    }

    if (trimmed.startsWith("## ")) {
      blocks.push(
        <h3
          key={`h2-${i}`}
          className="text-base font-semibold text-ink-primary mt-3 first:mt-0 mb-1.5"
        >
          {renderInline(trimmed.slice(3))}
        </h3>,
      );
      i += 1;
      continue;
    }

    if (trimmed.startsWith("> ")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith("> ")) {
        quoteLines.push(lines[i].trim().slice(2));
        i += 1;
      }
      blocks.push(
        <blockquote
          key={`bq-${i}`}
          className="my-2 px-3.5 py-2.5 rounded-xl bg-amber-50/70 border-l-4 border-amber-500 text-xs text-ink-primary leading-relaxed"
        >
          {quoteLines.map((ql, qIdx) => (
            <p key={qIdx}>{renderInline(ql)}</p>
          ))}
        </blockquote>,
      );
      continue;
    }

    if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      const items: string[] = [];
      while (
        i < lines.length &&
        (lines[i].trim().startsWith("- ") || lines[i].trim().startsWith("* "))
      ) {
        items.push(lines[i].trim().slice(2));
        i += 1;
      }
      blocks.push(
        <ul key={`ul-${i}`} className="my-1.5 space-y-1.5 pl-4 list-disc marker:text-brand">
          {items.map((item, idx) => (
            <li key={idx} className="text-sm text-ink-primary/90 leading-relaxed">
              {renderInline(item)}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    if (/^\d+\.\s/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s/, ""));
        i += 1;
      }
      blocks.push(
        <ol
          key={`ol-${i}`}
          className="my-1.5 space-y-1.5 pl-5 list-decimal marker:text-brand marker:font-semibold"
        >
          {items.map((item, idx) => (
            <li key={idx} className="text-sm text-ink-primary/90 leading-relaxed">
              {renderInline(item)}
            </li>
          ))}
        </ol>,
      );
      continue;
    }

    blocks.push(
      <p key={`p-${i}`} className="text-sm text-ink-primary/90 leading-relaxed my-1.5">
        {renderInline(trimmed)}
      </p>,
    );
    i += 1;
  }

  return <div className={cn("space-y-1", className)}>{blocks}</div>;
}
