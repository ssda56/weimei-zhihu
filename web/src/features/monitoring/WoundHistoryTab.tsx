import { History, Loader2 } from "lucide-react";
import type { DeviceRecord, MonitoringSession, PatchRecord, SensorReading } from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { Button } from "@/components/ui/Primitives";
import { formatMetricValue } from "@/config/metrics";
import { formatPatchLabel } from "@/features/monitoring/woundDetailData";
import {
  formatFullDateTime,
  resolveQualityBadge,
  resolveSourceProvenance,
} from "@/lib/formatters";
import { cn } from "@/lib/utils";

interface WoundHistoryTabProps {
  viewedSession: MonitoringSession | undefined;
  activeSession: MonitoringSession | undefined;
  isHistoricalSession: boolean;
  patches: PatchRecord[];
  device: DeviceRecord | undefined;
  readings: SensorReading[];
  historyStatus: "loading" | "ready" | "error" | undefined;
  onReturnToActive: (activeSessionId: number) => void;
  onRetryHistory: () => void;
}

export function WoundHistoryTab({
  viewedSession,
  activeSession,
  isHistoricalSession,
  patches,
  device,
  readings,
  historyStatus,
  onReturnToActive,
  onRetryHistory,
}: WoundHistoryTabProps) {
  return (
    <div className="space-y-3">
      {isHistoricalSession && viewedSession ? (
        <div
          role="status"
          className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2"
        >
          <div className="space-y-0.5">
            <div className="font-semibold flex items-center gap-1.5">
              <History className="w-3.5 h-3.5" />
              历史已结束会话（只读）
            </div>
            <div className="tabular-nums">
              贴片 {formatPatchLabel(viewedSession, patches)} ·{" "}
              {formatFullDateTime(viewedSession.startedAt)} →{" "}
              {formatFullDateTime(viewedSession.endedAt ?? "")} · 该会话累计释药估算{" "}
              {viewedSession.cumulativeLacsReleasePct.toFixed(1)}%
            </div>
            <div className="text-[11px] text-amber-800">
              下方为该会话的只读记录，上方实时指标仍属于当前贴片。
            </div>
          </div>
          {activeSession ? (
            <Button
              size="xs"
              variant="outline"
              onClick={() => onReturnToActive(activeSession.id)}
            >
              返回当前实时会话
            </Button>
          ) : null}
        </div>
      ) : null}

      {historyStatus === "loading" ? (
        <p role="status" className="flex items-center gap-2 text-xs text-ink-secondary">
          <Loader2 className="w-3.5 h-3.5 animate-spin text-brand" />
          正在加载该历史会话的读数…
        </p>
      ) : historyStatus === "error" ? (
        <div role="alert" className="flex items-center justify-between gap-2 text-xs text-red-700">
          <span>该历史会话读数加载失败。</span>
          <Button size="xs" variant="outline" onClick={onRetryHistory}>
            重试
          </Button>
        </div>
      ) : readings.length === 0 ? (
        <p className="text-xs text-ink-secondary">该会话暂无权威读数记录。</p>
      ) : null}

      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse text-xs">
          <thead>
            <tr className="bg-subtle/80 border-b border-hairline text-[11px] text-ink-secondary">
              <th className="py-2.5 px-3">时间 / Seq</th>
              <th className="py-2.5 px-3">pH (mV OCP)</th>
              <th className="py-2.5 px-3">ROS (nA DPV)</th>
              <th className="py-2.5 px-3">葡萄糖 (nA)</th>
              <th className="py-2.5 px-3">温度 (°C)</th>
              <th className="py-2.5 px-3">湿润度 / 电导率 (Ω IDE)</th>
              <th className="py-2.5 px-3">来源与质控</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-hairline">
            {[...readings]
              .reverse()
              .slice(0, 12)
              .map((r) => {
                const qualityBadge = resolveQualityBadge(r.qualityStatus);
                return (
                  <tr
                    key={r.id}
                    className={cn(r.qualityStatus === "INVALID" && "opacity-55 bg-slate-50/70")}
                  >
                    <td className="py-2 px-3 font-mono tabular-nums">
                      <div>{formatFullDateTime(r.recordedAt)}</div>
                      <div className="text-[10px] text-ink-secondary">seq #{r.seqNo}</div>
                    </td>
                    <td className="py-2 px-3 tabular-nums">
                      <span className="font-semibold">{formatMetricValue("ph", r.phValue)}</span>
                      <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                        ({r.rawPhOcpMv} mV)
                      </span>
                    </td>
                    <td className="py-2 px-3 tabular-nums">
                      <span className="font-semibold">{formatMetricValue("ros", r.rosUmol)}</span>
                      <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                        ({r.rawRosDpvNa} nA)
                      </span>
                    </td>
                    <td className="py-2 px-3 tabular-nums">
                      <span className="font-semibold">
                        {formatMetricValue("glucose", r.glucoseMmol)}
                      </span>
                      <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                        ({r.rawGlucoseNa} nA)
                      </span>
                    </td>
                    <td className="py-2 px-3 font-semibold tabular-nums">
                      {formatMetricValue("temp", r.tempC)}
                    </td>
                    <td className="py-2 px-3 tabular-nums">
                      <span>{formatMetricValue("humidity", r.humidityPct)}%</span>
                      <span className="mx-1 text-ink-secondary">/</span>
                      <span>{formatMetricValue("conductivity", r.conductivityMs)} mS/cm</span>
                      <span className="text-[10px] text-ink-secondary ml-1 font-mono">
                        ({r.rawIdeImpedanceOhm} Ω)
                      </span>
                    </td>
                    <td className="py-2 px-3">
                      <div className="flex items-center gap-1 flex-wrap">
                        <DataProvenanceBadge
                          kind={resolveSourceProvenance(r.dataSource, device, isHistoricalSession)}
                        />
                        {qualityBadge ? (
                          <DataProvenanceBadge
                            kind={qualityBadge}
                            detail={r.qualityFlags.join("；")}
                          />
                        ) : null}
                      </div>
                    </td>
                  </tr>
                );
              })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
