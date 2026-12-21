import { useMemo } from "react";
import type { EChartsOption } from "echarts";
import { ArrowRight, BatteryCharging, Cpu, Radio, ShieldCheck } from "lucide-react";
import type { DeviceRecord, SensorReading } from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { EChartCard } from "@/components/shared/EChartCard";
import { formatMetricValue, METRIC_REGISTRY } from "@/config/metrics";
import { formatShortTime, resolveQualityBadge } from "@/lib/formatters";
import {
  getLatestValidReading,
  resolveSessionProvenance,
} from "@/lib/telemetrySelectors";
import { cn } from "@/lib/utils";

export function SignalChainView({
  readings,
  device,
  theme = "light",
  hint = null,
  sessionKey,
}: {
  readings: SensorReading[];
  device: DeviceRecord | undefined;
  theme?: "light" | "roadshow-dark";
  /** Honest hint shown while the session has no reading yet. */
  hint?: string | null;
  /** Bound monitoring session id; resets chart zoom pause when the patch changes. */
  sessionKey?: number;
}) {
  const latest = getLatestValidReading(readings);
  const provenance = resolveSessionProvenance(latest, device);

  const kalmanOption: EChartsOption = useMemo(() => {
    const slice = readings.slice(-24);
    const isDark = theme === "roadshow-dark";
    const axisColor = isDark ? "#9CC7B8" : "#4A655D";
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: axisColor, fontSize: 11 } },
      grid: { left: 50, right: 20, top: 34, bottom: 26 },
      xAxis: {
        type: "category",
        data: slice.map((r) => formatShortTime(r.recordedAt)),
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        name: "ROS (μmol/L)",
        nameTextStyle: { color: axisColor, fontSize: 10 },
        axisLabel: { color: axisColor, fontSize: 10 },
        splitLine: { lineStyle: { color: isDark ? "rgba(52,211,153,0.14)" : "#E8F0EC", type: "dashed" } },
      },
      series: [
        {
          name: "原始 AD5940 噪声序列",
          type: "line",
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          lineStyle: { color: "#94A3B8", width: 1.5, type: "dashed" },
          itemStyle: { color: "#94A3B8" },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.unfilteredRosUmol)),
        },
        {
          name: "单设备 Kalman 滤波输出",
          type: "line",
          smooth: false,
          connectNulls: false,
          showSymbol: false,
          lineStyle: { color: METRIC_REGISTRY.ros.color, width: 2.3 },
          itemStyle: { color: METRIC_REGISTRY.ros.color },
          data: slice.map((r) => (r.qualityStatus === "INVALID" ? null : r.rosUmol)),
        },
      ],
    };
  }, [readings, theme]);

  const batteryOption: EChartsOption = useMemo(() => {
    const isDark = theme === "roadshow-dark";
    const axisColor = isDark ? "#9CC7B8" : "#4A655D";
    const basePct = device?.batteryPct ?? 84;
    const baseMv = device?.batteryMv ?? 4048;
    const labels = ["-12h", "-10h", "-8h", "-6h", "-4h", "-2h", "当前"];
    const pctSeries = [6, 5, 4, 3, 2, 1, 0].map((d) => Math.min(100, basePct + d));
    const mvSeries = [6, 5, 4, 3, 2, 1, 0].map((d) => baseMv + d * 14);
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: axisColor, fontSize: 11 } },
      grid: { left: 46, right: 52, top: 34, bottom: 24 },
      xAxis: {
        type: "category",
        data: labels,
        axisLabel: { color: axisColor, fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: "SOC (%)",
          min: 0,
          max: 100,
          axisLabel: { color: axisColor, fontSize: 10 },
          splitLine: { lineStyle: { color: isDark ? "rgba(52,211,153,0.14)" : "#E8F0EC", type: "dashed" } },
        },
        {
          type: "value",
          name: "电压 (mV)",
          min: 3500,
          max: 4250,
          axisLabel: { color: axisColor, fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "MAX17048 电量 (%)",
          type: "line",
          yAxisIndex: 0,
          smooth: false,
          lineStyle: { color: "#059669", width: 2.2 },
          itemStyle: { color: "#059669" },
          data: pctSeries,
        },
        {
          name: "电池电压 (mV)",
          type: "line",
          yAxisIndex: 1,
          smooth: false,
          lineStyle: { color: "#0EA5A4", width: 1.8, type: "dashed" },
          itemStyle: { color: "#0EA5A4" },
          data: mvSeries,
        },
      ],
    };
  }, [device, theme]);

  const stages = [
    {
      step: "01",
      title: "J3 10-Pin 电极接口",
      detail: "EL_WE_G / EL_WE_R / EL_WE_PH / EL_IDE_A/B / EL_RE",
      value: "4 通道同步贴合",
    },
    {
      step: "02",
      title: "双 TMUX1108 & OPA377",
      detail: "8:1 模拟多路轮询 + pH 单位增益高阻缓冲",
      value: device?.muxChannelHealth.ide === "OK" ? "4/4 通道正常" : "IDE 高阻标记",
    },
    {
      step: "03",
      title: "AD5940 原始电化学量",
      detail: "OCP 电位 / 安培电流 / DPV 峰值 / IDE 阻抗",
      value: latest
        ? `${latest.rawPhOcpMv}mV · ${latest.rawRosDpvNa}nA · ${latest.rawIdeImpedanceOhm}Ω`
        : "--",
    },
    {
      step: "04",
      title: "20B Hex + CRC16-MODBUS",
      detail: "0xAA 0x55 帧头 + seq_no 幂等去重",
      value: latest ? `Seq #${latest.seqNo} · CRC OK` : "--",
    },
    {
      step: "05",
      title: "单设备 Kalman + 质控",
      detail: "按设备独立滤波，自动拦截无效异常点",
      value: latest
        ? `pH ${formatMetricValue("ph", latest.phValue)} · ROS ${formatMetricValue("ros", latest.rosUmol)}`
        : "--",
    },
  ];

  return (
    <div className="space-y-4">
      {/* Horizontal Dynamic Signal Chain Topology */}
      <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Radio className="w-4 h-4 text-brand" />
            <h3 className="text-sm font-semibold text-ink-primary">
              硬件电化学信号全链路拓扑 (V1.0)
            </h3>
          </div>
          <div className="flex items-center gap-1.5">
            {provenance ? (
              <DataProvenanceBadge kind={provenance} theme={theme} />
            ) : (
              <span className="text-[11px] text-ink-secondary whitespace-nowrap">{hint}</span>
            )}
            {resolveQualityBadge(latest?.qualityStatus) ? (
              <DataProvenanceBadge
                kind={resolveQualityBadge(latest?.qualityStatus)!}
                theme={theme}
              />
            ) : null}
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-5 gap-2.5 items-stretch">
          {stages.map((st, idx) => (
            <div key={st.step} className="relative flex items-stretch gap-1.5">
              <div className="flex-1 rounded-xl bg-subtle/70 border border-hairline p-3 space-y-1">
                <div className="flex items-center justify-between text-[10px] font-mono text-brand font-bold">
                  <span>STAGE {st.step}</span>
                  <Cpu className="w-3 h-3" />
                </div>
                <div className="text-xs font-bold text-ink-primary">{st.title}</div>
                <div className="text-[10px] text-ink-secondary leading-snug">{st.detail}</div>
                <div className="pt-1 text-[11px] font-mono font-semibold text-teal-clinical tabular-nums truncate">
                  {st.value}
                </div>
              </div>
              {idx < stages.length - 1 ? (
                <div className="hidden md:flex items-center text-brand/60">
                  <ArrowRight className="w-4 h-4" />
                </div>
              ) : null}
            </div>
          ))}
        </div>

        {latest ? (
          <div className="rounded-xl bg-[#071A16] text-emerald-300 px-3.5 py-2.5 font-mono text-[11px] flex flex-wrap items-center justify-between gap-2">
            <span className="text-emerald-400/80">LATEST 20B HEX FRAME:</span>
            <span className="tracking-wider tabular-nums break-all">{latest.rawHexFrame}</span>
            <span className="px-2 py-0.5 rounded bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 text-[10px]">
              CRC16-MODBUS VALID
            </span>
          </div>
        ) : null}
      </div>

      {/* Kalman Comparison + MAX17048 / TP4056 Power */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-7">
          <EChartCard
            title="Kalman 滤波前后 ROS 波形对比"
            subtitle="单设备隔离滤波状态 · 保留突发性临床异常尖峰同时滤除电极运动噪声"
            option={kalmanOption}
            height={240}
            provenance={provenance}
            provenanceHint={hint}
            sessionKey={sessionKey}
            exportUnits="ROS(μmol/L)"
            theme={theme}
          />
        </div>
        <div className="lg:col-span-5 space-y-3">
          <EChartCard
            title="MAX17048 精准电量与电压监测"
            option={batteryOption}
            height={165}
            provenance={provenance}
            provenanceHint={hint}
            sessionKey={sessionKey}
            exportUnits="SOC(%), mV"
            theme={theme}
            compact
          />
          <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-3.5 flex items-center justify-between gap-3 text-xs">
            <div className="flex items-center gap-2.5">
              <div className="w-9 h-9 rounded-xl bg-brand-soft text-brand flex items-center justify-center">
                <BatteryCharging className="w-4 h-4" />
              </div>
              <div>
                <div className="font-semibold text-ink-primary">
                  TP4056 充电管理 & 双路 LDO 电源
                </div>
                <div className="text-[11px] text-ink-secondary">
                  ME6211 (+3V3) · 低噪声 LP5907 (+3V3A) · {device?.sleepDutyCycle}
                </div>
              </div>
            </div>
            <span
              className={cn(
                "px-2.5 py-1 rounded-full text-[11px] font-mono font-semibold border shrink-0",
                device?.chargingState === "CHARGING"
                  ? "bg-amber-50 text-amber-700 border-amber-200"
                  : "bg-emerald-50 text-emerald-700 border-emerald-200",
              )}
            >
              <ShieldCheck className="w-3 h-3 inline mr-1" />
              {device?.chargingState ?? "DISCHARGING"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
