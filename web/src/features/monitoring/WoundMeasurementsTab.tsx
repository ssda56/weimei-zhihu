import type { EChartsOption } from "echarts";
import { Plus } from "lucide-react";
import { MODEL_VERSION } from "@/api/mockData";
import { EXUDATE_LEVEL_LABELS, type WoundMeasurement } from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { EChartCard } from "@/components/shared/EChartCard";
import { Button } from "@/components/ui/Primitives";
import { formatDateOnly } from "@/lib/formatters";
import { cn } from "@/lib/utils";

interface WoundMeasurementsTabProps {
  measurements: WoundMeasurement[];
  initialAreaCm2: number;
  hasForecast: boolean;
  chartOption: EChartsOption;
  onOpenMeasure: () => void;
}

export function WoundMeasurementsTab({
  measurements,
  initialAreaCm2,
  hasForecast,
  chartOption,
  onOpenMeasure,
}: WoundMeasurementsTabProps) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div className="lg:col-span-7">
        <EChartCard
          title="创面面积与肉芽覆盖率纵向追踪"
          subtitle="遵循 BMJ 预测模型验证规范：动物/文献研究中的愈合周期缩短比例仅作科研参考，不作为个体患者固定对照线"
          option={chartOption}
          height={260}
          provenance="MANUAL_ENTRY"
          modelVersion={hasForecast ? MODEL_VERSION : undefined}
          exportUnits="面积(cm²), 肉芽(%)"
        />
      </div>
      <div className="lg:col-span-5 space-y-2.5">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-ink-primary">人工测量随访明细</span>
          <Button size="xs" variant="secondary" onClick={onOpenMeasure}>
            <Plus className="w-3 h-3" />
            <span>补录测量</span>
          </Button>
        </div>
        <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
          {[...measurements].reverse().map((m) => {
            const deltaPct = (((m.areaCm2 - initialAreaCm2) / initialAreaCm2) * 100).toFixed(1);
            return (
              <div
                key={m.id}
                className="rounded-xl bg-subtle/60 border border-hairline p-3 text-xs space-y-1"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-ink-primary tabular-nums">
                    {formatDateOnly(m.measuredAt)} · 面积 {m.areaCm2} cm²
                    <span
                      className={cn(
                        "ml-1.5 text-[11px]",
                        Number(deltaPct) <= 0 ? "text-emerald-700" : "text-red-600",
                      )}
                    >
                      ({Number(deltaPct) > 0 ? `+${deltaPct}%` : `${deltaPct}%`} vs 基线)
                    </span>
                  </span>
                  <DataProvenanceBadge kind="MANUAL_ENTRY" />
                </div>
                <div className="text-[11px] text-ink-secondary tabular-nums">
                  深度 {m.depthMm} mm · 肉芽 {m.granulationPct}% · 渗出{" "}
                  {EXUDATE_LEVEL_LABELS[m.exudateLevel] ?? "未标注"} · {m.recordedByName}
                </div>
                <p className="text-[11px] text-ink-secondary">{m.notes}</p>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
