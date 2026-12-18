import { useMemo } from "react";
import type { EChartsOption } from "echarts";
import type { AiChartSpec } from "@/api/types";
import { EChartCard } from "@/components/shared/EChartCard";
import { METRIC_REGISTRY } from "@/config/metrics";

/**
 * Safe whitelist ECharts renderer for AI-embedded charts.
 * Never evaluates function strings; inherits canonical METRIC_REGISTRY colors,
 * `connectNulls: false`, dashed forecast lines + confidence band + `modelVersion`.
 */
export function AiEmbeddedChart({
  spec,
  theme = "light",
  height = 240,
}: {
  spec: AiChartSpec;
  theme?: "light" | "roadshow-dark";
  height?: number;
}) {
  const option: EChartsOption = useMemo(() => {
    const isDark = theme === "roadshow-dark";
    const textColor = isDark ? "#9CC7B8" : "#4A655D";
    const gridColor = isDark ? "rgba(52,211,153,0.14)" : "#E8F0EC";

    const yAxis: EChartsOption["yAxis"] = [
      {
        type: "value",
        name: spec.yAxisLeftName,
        nameTextStyle: { color: textColor, fontSize: 11 },
        axisLabel: { color: textColor, fontSize: 11 },
        splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
      },
      ...(spec.yAxisRightName
        ? [
            {
              type: "value" as const,
              name: spec.yAxisRightName,
              nameTextStyle: { color: textColor, fontSize: 11 },
              axisLabel: { color: textColor, fontSize: 11 },
              splitLine: { show: false },
            },
          ]
        : []),
    ];

    const series: NonNullable<EChartsOption["series"]> = [];
    for (const s of spec.series) {
      const color =
        (s.metricKey ? METRIC_REGISTRY[s.metricKey].color : s.color) ?? "#0EA5A4";

      // Confidence band if provided on forecast series
      if (s.confidenceLow && s.confidenceHigh) {
        series.push({
          name: `${s.name} (区间下限)`,
          type: "line",
          yAxisIndex: s.yAxisIndex ?? 0,
          stack: `band-${s.name}`,
          symbol: "none",
          lineStyle: { opacity: 0 },
          tooltip: { show: false },
          silent: true,
          connectNulls: false,
          data: s.confidenceLow,
        });
        series.push({
          name: `${s.name} (置信区间)`,
          type: "line",
          yAxisIndex: s.yAxisIndex ?? 0,
          stack: `band-${s.name}`,
          symbol: "none",
          lineStyle: { opacity: 0 },
          areaStyle: { color: `${color}22` },
          tooltip: { show: false },
          silent: true,
          connectNulls: false,
          data: s.confidenceHigh.map((hi, idx) => {
            const lo = s.confidenceLow?.[idx];
            if (hi === null || lo === null || lo === undefined) return null;
            return Number((hi - lo).toFixed(2));
          }),
        });
      }

      series.push({
        name: s.name,
        type: s.type,
        yAxisIndex: s.yAxisIndex ?? 0,
        smooth: false,
        connectNulls: false,
        symbolSize: 6,
        itemStyle: { color },
        lineStyle: {
          color,
          width: 2.2,
          type: s.dashed ? "dashed" : "solid",
        },
        data: s.data,
      });
    }

    return {
      tooltip: { trigger: "axis" },
      legend: {
        top: 0,
        textStyle: { color: textColor, fontSize: 11 },
        data: spec.series.map((s) => s.name),
      },
      grid: {
        left: 52,
        right: spec.yAxisRightName ? 52 : 20,
        top: 36,
        bottom: 26,
      },
      xAxis: {
        type: "category",
        data: spec.xAxis,
        axisLabel: { color: textColor, fontSize: 11 },
      },
      yAxis,
      series,
    };
  }, [spec, theme]);

  return (
    <EChartCard
      title={spec.title}
      subtitle={spec.subtitle}
      option={option}
      height={height}
      provenance={spec.provenance}
      modelVersion={spec.modelVersion}
      exportUnits={spec.series.map((s) => `${s.name}(${s.unit})`).join(", ")}
      theme={theme}
      compact
    />
  );
}
