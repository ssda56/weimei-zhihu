import type { PatchSnapshot, PatchLifecycleStatus } from "@/api/types";
import { patchLifecycle, useClockTick } from "@/lib/patchLifecycle";

const styles = {
  NORMAL: ["正常使用", "bg-emerald-50 text-emerald-800", "bg-emerald-500"],
  EXPIRING_SOON: ["即将到期", "bg-amber-50 text-amber-800", "bg-amber-500"],
  CRITICAL: ["临近到期", "bg-red-50 text-red-700", "bg-red-500"],
  EXPIRED: ["已到期", "bg-red-100 text-red-800", "bg-red-600"],
};

export function PatchLifecycleBar({
  status,
  percent,
}: {
  status: PatchLifecycleStatus;
  percent: number;
}) {
  return (
    <div
      className="h-1.5 w-full rounded-full bg-slate-200 overflow-hidden"
      role="progressbar"
      aria-label="贴片使用进度"
      aria-valuenow={Math.round(percent)}
    >
      <div
        className={"h-full rounded-full " + styles[status][2]}
        style={{ width: percent + "%" }}
      />
    </div>
  );
}

export function PatchLifecycleBadge({
  snapshot,
  shelfLifeHours,
  detailed = false,
}: {
  snapshot?: PatchSnapshot;
  shelfLifeHours?: number;
  detailed?: boolean;
}) {
  const now = useClockTick();
  const life = snapshot && patchLifecycle(snapshot, now, shelfLifeHours);
  if (!life) return <span className="text-xs text-ink-secondary">贴片时长未提供</span>;
  const [label, tone] = styles[life.status];
  return (
    <div className="space-y-1.5 text-[11px] tabular-nums">
      <div className="flex flex-wrap items-center gap-1">
        <span
          className={
            "inline-flex items-center rounded-full px-2 py-0.5 font-semibold whitespace-nowrap " +
            tone
          }
        >
          {label} · {life.remaining ? "剩余 " : ""}
          {life.remainingText}
        </span>
        {snapshot?.isSimulated && (
          <span className="rounded bg-blue-50 px-1 text-blue-800">仿真</span>
        )}
        {detailed && (
          <span className="text-ink-secondary">
            已用 {life.usedText} / {life.hours}h
          </span>
        )}
      </div>
      {detailed && <PatchLifecycleBar status={life.status} percent={life.percent} />}
    </div>
  );
}
