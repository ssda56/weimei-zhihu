import { Plus } from "lucide-react";
import { CARE_EVENT_LABELS, type CareEvent } from "@/api/types";
import { Button } from "@/components/ui/Primitives";
import { formatFullDateTime } from "@/lib/formatters";

interface WoundCareEventsTabProps {
  careEvents: CareEvent[];
  onOpenEvent: () => void;
}

export function WoundCareEventsTab({ careEvents, onOpenEvent }: WoundCareEventsTabProps) {
  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between text-xs">
        <span className="text-ink-secondary">
          共 {careEvents.length} 条干预与症状记录（仅记录客观时间先后关联）
        </span>
        <Button size="xs" variant="secondary" onClick={onOpenEvent}>
          <Plus className="w-3 h-3" />
          <span>新增护理事件</span>
        </Button>
      </div>
      <div className="space-y-2">
        {careEvents.map((ev) => (
          <div
            key={ev.id}
            className="rounded-xl bg-subtle/60 border border-hairline p-3 flex items-start justify-between gap-4 text-xs"
          >
            <div>
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded-full bg-surface border border-hairline text-[10px] font-semibold text-brand">
                  {CARE_EVENT_LABELS[ev.eventType]}
                </span>
                <span className="font-semibold text-ink-primary">{ev.title}</span>
              </div>
              <p className="text-ink-secondary mt-1">{ev.detail}</p>
            </div>
            <div className="text-right shrink-0 text-[11px] text-ink-secondary tabular-nums">
              <div>{formatFullDateTime(ev.occurredAt)}</div>
              <div>{ev.operatorName}</div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
