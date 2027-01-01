import { BatteryCharging, Cpu, Layers, Sparkles } from "lucide-react";
import {
  CHARGING_LABELS,
  VERIFICATION_META,
  type AiReport,
  type DeviceRecord,
  type KineticsAssessment,
  type LiteratureCitation,
  type MonitoringSession,
  type PatchRecord,
} from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import type { RailTab } from "@/features/monitoring/woundDetailData";
import { cn } from "@/lib/utils";

interface WoundRightRailProps {
  railTab: RailTab;
  onRailTabChange: (tab: RailTab) => void;
  device: DeviceRecord | undefined;
  patch: PatchRecord | undefined;
  activeSession: MonitoringSession | undefined;
  latestKinetics: KineticsAssessment | undefined;
  latestAiReport: AiReport | undefined;
  onCitationClick: (citation: LiteratureCitation) => void;
  onOpenAiCenter: () => void;
}

function DeviceRailTab({
  device,
  patch,
  activeSession,
}: {
  device: DeviceRecord | undefined;
  patch: PatchRecord | undefined;
  activeSession: MonitoringSession | undefined;
}) {
  return (
    <div className="space-y-3 text-xs flex-1">
      <div className="flex items-center justify-between">
        <span className="font-semibold text-ink-primary">硬件与耗材状态</span>
        <DataProvenanceBadge kind={device?.isOnline ? "LIVE_DEVICE" : "DEVICE_OFFLINE"} />
      </div>

      <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
        <div className="flex justify-between">
          <span className="text-ink-secondary">主控板 UID</span>
          <span className="font-mono font-semibold">{device?.deviceUid}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-ink-secondary">固件 / 通信</span>
          <span className="font-mono">
            {device?.firmwareVersion} ·{" "}
            {device?.commMode === "BLE_5_0" ? "蓝牙" : device ? "无线网络" : "--"}
          </span>
        </div>
        <div className="flex justify-between items-center">
          <span className="text-ink-secondary">MAX17048 电量</span>
          <span className="font-semibold tabular-nums inline-flex items-center gap-1">
            <BatteryCharging className="w-3.5 h-3.5 text-brand" />
            {device?.batteryPct}% ({device?.batteryMv} mV)
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-ink-secondary">TP4056 充电状态</span>
          <span className="font-mono">
            {device ? CHARGING_LABELS[device.chargingState] : "--"}
          </span>
        </div>
      </div>

      <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
        <div className="font-semibold text-ink-primary">一次性智能贴片</div>
        <div className="flex justify-between">
          <span className="text-ink-secondary">序列号 / 批次</span>
          <span className="font-mono">
            {patch?.patchSn ?? "--"} / {patch?.batchNo ?? "--"}
          </span>
        </div>
        <PatchLifecycleBadge
          snapshot={activeSession}
          shelfLifeHours={patch?.shelfLifeHours}
          detailed
        />
      </div>

      <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
        <div className="font-semibold text-ink-primary">双 TMUX1108 四路电极接触自检</div>
        <div className="grid grid-cols-2 gap-2">
          {(
            [
              ["葡萄糖 WE_G", device?.muxChannelHealth.glucose],
              ["ROS WE_R", device?.muxChannelHealth.ros],
              ["pH OPA377", device?.muxChannelHealth.ph],
              ["IDE 叉指电极", device?.muxChannelHealth.ide],
            ] as const
          ).map(([label, st]) => (
            <div
              key={label}
              className="rounded-lg bg-surface border border-hairline px-2.5 py-1.5 flex items-center justify-between"
            >
              <span className="text-[11px] text-ink-secondary">{label}</span>
              <span
                className={cn(
                  "text-[10px] font-semibold",
                  st === "OK" ? "text-emerald-600" : "text-amber-600",
                )}
              >
                {st === "OK" ? "正常" : "高阻待核验"}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function ModelRailTab({
  latestKinetics,
  activeSession,
}: {
  latestKinetics: KineticsAssessment | undefined;
  activeSession: MonitoringSession | undefined;
}) {
  const riskScore = latestKinetics?.riskScore ?? 0;
  return (
    <div className="space-y-3.5 text-xs flex-1">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-ink-primary">LACS / ZFMs 动力学推演</span>
        <DataProvenanceBadge kind="MODEL_INFERENCE" detail={latestKinetics?.modelVersion} />
      </div>

      {/* Risk Score */}
      <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5">
        <div className="flex items-center justify-between">
          <span className="text-ink-secondary">综合感染风险评分</span>
          <span className="text-xl font-bold text-ink-primary tabular-nums">
            {latestKinetics?.riskScore ?? "--"}
            <span className="text-xs font-normal text-ink-secondary"> / 100</span>
          </span>
        </div>
        <div className="w-full h-2.5 rounded-full bg-surface border border-hairline mt-2 overflow-hidden">
          <div
            className={cn(
              "h-full rounded-full transition-all",
              riskScore >= 70 ? "bg-red-500" : riskScore >= 45 ? "bg-amber-500" : "bg-emerald-500",
            )}
            style={{ width: `${riskScore}%` }}
          />
        </div>
      </div>

      {/* LACS Release */}
      <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5 space-y-2">
        <div className="flex items-center justify-between">
          <span className="font-medium text-ink-primary">4% LACS 24h 实时推演释药率</span>
          <span className="text-base font-bold text-indigo-700 tabular-nums">
            {latestKinetics?.lacsReleaseRatePct.toFixed(1) ?? "--"}%
          </span>
        </div>
        <div className="flex items-center justify-between text-[11px] text-ink-secondary">
          <span>会话累计释药估算</span>
          <span className="font-semibold text-ink-primary tabular-nums">
            {activeSession?.cumulativeLacsReleasePct.toFixed(1) ?? "--"}%
          </span>
        </div>
        <p className="text-[11px] text-ink-secondary leading-relaxed">
          基于 pH/ROS/高糖三因子耦合模型推演（生理基准 25%–28%，强刺激最高 86.3%）。
        </p>
      </div>

      {/* ZFMs POD vs SOD Dual-Enzyme Balance */}
      <div className="rounded-xl bg-subtle/70 border border-hairline p-3.5 space-y-2.5">
        <div className="font-medium text-ink-primary">ZFMs 双酶活性平衡 (POD vs SOD)</div>
        <div className="space-y-1.5">
          <div className="flex justify-between text-[11px]">
            <span className="text-amber-700 font-medium">POD 类过氧化物酶（产 ·OH 抗菌）</span>
            <span className="font-semibold tabular-nums">
              {latestKinetics?.zfmsPodActivity.toFixed(1) ?? "--"}%
            </span>
          </div>
          <div className="w-full h-2 rounded-full bg-surface overflow-hidden">
            <div
              className="h-full bg-amber-500 rounded-full"
              style={{ width: `${latestKinetics?.zfmsPodActivity ?? 0}%` }}
            />
          </div>
        </div>
        <div className="space-y-1.5">
          <div className="flex justify-between text-[11px]">
            <span className="text-emerald-700 font-medium">SOD 类超氧化物歧化酶（清除 ROS 促愈）</span>
            <span className="font-semibold tabular-nums">
              {latestKinetics?.zfmsSodActivity.toFixed(1) ?? "--"}%
            </span>
          </div>
          <div className="w-full h-2 rounded-full bg-surface overflow-hidden">
            <div
              className="h-full bg-emerald-500 rounded-full"
              style={{ width: `${latestKinetics?.zfmsSodActivity ?? 0}%` }}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

function AiRailTab({
  latestAiReport,
  onCitationClick,
  onOpenAiCenter,
}: {
  latestAiReport: AiReport | undefined;
  onCitationClick: (citation: LiteratureCitation) => void;
  onOpenAiCenter: () => void;
}) {
  return (
    <div className="space-y-3 text-xs flex-1 flex flex-col justify-between">
      <div className="space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <span className="font-semibold text-ink-primary">最新已校验 AI 摘要</span>
          {latestAiReport ? (
            <span
              className={cn(
                "px-2 py-0.5 rounded-full text-[10px] font-semibold border",
                VERIFICATION_META[latestAiReport.verification.status].tone === "emerald" &&
                  "bg-emerald-50 text-emerald-700 border-emerald-200",
                VERIFICATION_META[latestAiReport.verification.status].tone === "amber" &&
                  "bg-amber-50 text-amber-700 border-amber-200",
                VERIFICATION_META[latestAiReport.verification.status].tone === "red" &&
                  "bg-red-50 text-red-700 border-red-200",
              )}
            >
              {VERIFICATION_META[latestAiReport.verification.status].shortLabel}
            </span>
          ) : null}
        </div>
        {latestAiReport ? (
          <div className="rounded-xl bg-subtle/60 border border-hairline p-3 max-h-60 overflow-y-auto">
            <SafeMarkdown
              content={latestAiReport.summaryMd}
              citations={latestAiReport.citations}
              onCitationClick={onCitationClick}
            />
          </div>
        ) : (
          <p className="text-ink-secondary">暂无持久化报告。</p>
        )}
      </div>

      <Button size="sm" variant="primary" className="w-full" onClick={onOpenAiCenter}>
        <Sparkles className="w-3.5 h-3.5" />
        <span>进入完整 AI 分析中心</span>
      </Button>
    </div>
  );
}

export function WoundRightRail({
  railTab,
  onRailTabChange,
  device,
  patch,
  activeSession,
  latestKinetics,
  latestAiReport,
  onCitationClick,
  onOpenAiCenter,
}: WoundRightRailProps) {
  return (
    <aside className="xl:col-span-4 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 flex flex-col">
      <div className="flex items-center justify-between mb-3">
        <SegmentedTabs<RailTab>
          layoutGroup="wound-right-rail"
          size="sm"
          value={railTab}
          onChange={onRailTabChange}
          items={[
            { value: "device", label: "设备", icon: <Cpu className="w-3.5 h-3.5" /> },
            { value: "model", label: "模型", icon: <Layers className="w-3.5 h-3.5" /> },
            { value: "ai", label: "AI", icon: <Sparkles className="w-3.5 h-3.5" /> },
          ]}
        />
      </div>

      {railTab === "device" ? (
        <DeviceRailTab device={device} patch={patch} activeSession={activeSession} />
      ) : null}
      {railTab === "model" ? (
        <ModelRailTab latestKinetics={latestKinetics} activeSession={activeSession} />
      ) : null}
      {railTab === "ai" ? (
        <AiRailTab
          latestAiReport={latestAiReport}
          onCitationClick={onCitationClick}
          onOpenAiCenter={onOpenAiCenter}
        />
      ) : null}
    </aside>
  );
}
