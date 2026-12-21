import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { useRouteWoundContext, WoundSelectionPrompt } from "@/components/shared/WoundRoute";
import { useEffect, useMemo, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Cpu,
  Layers,
  Radio,
  Sliders,
  Sparkles,
} from "lucide-react";
import { MODEL_VERSION } from "@/api/mockData";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { SpotlightCard } from "@/components/shared/SpotlightCard";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import { HardwareSimulatorView } from "@/features/digital-twin/HardwareSimulatorView";
import {
  PatchExplodedSvg,
  type PatchLayerId,
  type TwinOverlays,
} from "@/features/digital-twin/PatchExplodedSvg";
import { SignalChainView } from "@/features/digital-twin/SignalChainView";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

type TwinSubView = "structure" | "signal" | "simulator";

interface LayerSpec {
  id: PatchLayerId;
  code: string;
  name: string;
  material: string;
  principle: string;
  verifiedParam: string;
  sourceNote: string;
}

const LAYER_SPECS: Record<PatchLayerId, LayerSpec> = {
  1: {
    id: 1,
    code: "L1",
    name: "Parylene 医用封装层",
    material: "医用级对二甲苯气相沉积薄膜 (IP67)",
    principle: "致密针孔自由阻隔外界细菌与液态水侵入，同时保持水蒸气透过率满足创面透湿呼吸需求。",
    verifiedParam: "IP67 防护 · 厚度 ~5 μm · 生物相容性通过 ISO 10993 细胞毒性评估",
    sourceNote: "项目硬件封装规范 (V1.0)",
  },
  2: {
    id: 2,
    code: "L2",
    name: "PCB 主控与模拟前端层",
    material: "沉金柔性/半刚性 FR4 基板 (ENIG)",
    principle: "ESP32-S3 通过 SPI 驱动 AD5940，经双 TMUX1108 轮询葡萄糖/ROS/IDE 电极，OPA377 提供 pH 高阻单位增益缓冲，MAX17048 + TP4056 精准管电。",
    verifiedParam: "20B 0xAA55 + CRC16-MODBUS 透传帧 · 独立双 LDO (ME6211 / LP5907)",
    sourceNote: "微酶智护 V1.0 硬件电路设计",
  },
  3: {
    id: 3,
    code: "L3",
    name: "MXene 柔性多模态传感层",
    material: "Ti3C2Tx MXene 修饰碳膜 + 叉指电极 (IDE)",
    principle: "集成 pH 开路电位 (OCP)、葡萄糖安培法、ROS 差分脉冲伏安法 (DPV) 与 IDE 渗出液阻抗阵列，高比表面积提升信噪比。",
    verifiedParam: "五维同步采样 · 单设备隔离 Kalman 滤波降噪",
    sourceNote: "微酶智护传感标定报告 (cal-ad5940-v1.2)",
  },
  4: {
    id: 4,
    code: "L4",
    name: "4% LACS 三响应水凝胶层",
    material: "4% 接枝率硫辛酸改性壳聚糖动态共价水凝胶",
    principle: "富含动态二硫键与响应基团，在生理稳态下缓慢释放；面对感染偏碱 pH、高 ROS 与糖尿病高糖耦合刺激时自适应加速释药。",
    verifiedParam: "生理态 24h 缓释 25%–28% → 三因子强刺激最高 86.3%（约 3 倍响应）",
    sourceNote: "申报书实验数据 (WM-EXP-2026-02)",
  },
  5: {
    id: 5,
    code: "L5",
    name: "ZFMs 双酶纳米催化界面层",
    material: "Zn 掺杂 Fe-MOFs (ZFMs) 多孔纳米酶 (150 μg/mL)",
    principle: "感染高 ROS 期优先激活类过氧化物酶 (POD) 产 ·OH 抗菌；增殖修复期转向类超氧化物歧化酶 (SOD) 清除过量 ROS 促愈。",
    verifiedParam: "72h 持续稳定保持窗（相对 1min 体系为 4320 倍）· 体外 MRSA 杀菌率 ≥98% · ROS 清除率 63.9%",
    sourceNote: "申报书实验数据 (WM-EXP-2026-01 · 数学核验 72×60=4320)",
  },
};

const GUIDED_STEPS: Array<{
  step: number;
  title: string;
  explodePct: number;
  focusLayer: PatchLayerId | null;
  overlays: TwinOverlays;
  narration: string;
}> = [
  {
    step: 1,
    title: "01 整体贴片",
    explodePct: 8,
    focusLayer: null,
    overlays: { labels: true, signalPath: false, chipDesignators: false, rawSignals: false },
    narration: "完整贴合态展示：微酶智护贴片集「感知-响应-治疗-隔离」五层一体化架构，兼顾临床贴敷舒适度与 72h 连续稳定工作。",
  },
  {
    step: 2,
    title: "02 结构分解",
    explodePct: 88,
    focusLayer: null,
    overlays: { labels: true, signalPath: false, chipDesignators: false, rawSignals: false },
    narration: "沿 Z 轴展开 5 层真实物理结构：由上至下依次为 Parylene 隔菌封装、PCB 主控、MXene 传感阵列、4% LACS 响应水凝胶与 ZFMs 双酶催化界面。",
  },
  {
    step: 3,
    title: "03 电极采集",
    explodePct: 78,
    focusLayer: 3,
    overlays: { labels: true, signalPath: true, chipDesignators: false, rawSignals: true },
    narration: "聚焦 L3 MXene 传感层：IDE 叉指电极与三电极阵列实时捕获创面渗出液 pH OCP 电位、ROS DPV 峰电流、葡萄糖安培电流与阻抗原始电信号。",
  },
  {
    step: 4,
    title: "04 信号处理",
    explodePct: 72,
    focusLayer: 2,
    overlays: { labels: true, signalPath: true, chipDesignators: true, rawSignals: true },
    narration: "聚焦 L2 PCB 主控层：双 TMUX1108 + OPA377 高阻缓冲接入 AD5940，由 ESP32-S3 封装为 20 字节 0xAA55 + CRC16-MODBUS 帧上传云端并执行 Kalman 滤波。",
  },
  {
    step: 5,
    title: "05 数据可视化",
    explodePct: 68,
    focusLayer: 4,
    overlays: { labels: true, signalPath: true, chipDesignators: false, rawSignals: false },
    narration: "聚焦 L4 4% LACS 响应层：前端以统一注册表实时呈现五维曲线与动力学推演，将实测数据与模型推演通过 DataProvenanceBadge 严格分离。",
  },
  {
    step: 6,
    title: "06 AI 分析",
    explodePct: 64,
    focusLayer: 5,
    overlays: { labels: true, signalPath: true, chipDesignators: false, rawSignals: false },
    narration: "聚焦 L5 ZFMs 催化界面与 AI 闭环：三路并行分析结合微环境趋势、创面随访测量与医学文献检索，经五项内容一致性检查后输出可溯源辅助建议。",
  },
];

export function DigitalTwinPage() {
  const { wound } = useRouteWoundContext();
  if (!wound) return <WoundSelectionPrompt />;
  return <WoundTwin key={wound.id} selectedWoundId={wound.id} />;
}

function WoundTwin({ selectedWoundId }: { selectedWoundId: number }) {
  const sessions = useTelemetryStore((s) => s.sessions);
  const devices = useTelemetryStore((s) => s.devices);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);

  const [subView, setSubView] = useState<TwinSubView>("structure");
  const [explodePct, setExplodePct] = useState(65);
  const [selectedLayer, setSelectedLayer] = useState<PatchLayerId | null>(5);
  const [tourIndex, setTourIndex] = useState<number | null>(null);
  const [overlays, setOverlays] = useState<TwinOverlays>({
    labels: true,
    signalPath: true,
    chipDesignators: false,
    rawSignals: false,
  });

  const activeSession = sessions.find(
    (s) => s.woundId === selectedWoundId && s.status === "ACTIVE",
  );
  const patch = useTelemetryStore(s => s.patches.find(p => p.id === activeSession?.patchId));
  const device = devices.find((d) => d.id === activeSession?.deviceId);
  const telemetry = useMemo(
    () =>
      selectSessionTelemetry(
        readingsByWound[selectedWoundId] ?? [],
        kineticsByWound[selectedWoundId] ?? [],
        activeSession?.id,
      ),
    [readingsByWound, kineticsByWound, selectedWoundId, activeSession?.id],
  );
  const readings = telemetry.readings;
  const latestValid = telemetry.latestReading;
  const latestKinetics = telemetry.latestKinetics;

  const applyTourStep = (idx: number) => {
    const clamped = Math.max(0, Math.min(GUIDED_STEPS.length - 1, idx));
    const s = GUIDED_STEPS[clamped];
    setTourIndex(clamped);
    setExplodePct(s.explodePct);
    setSelectedLayer(s.focusLayer);
    setOverlays(s.overlays);
  };

  // Keyboard <- / -> arrow support for 6-step guided tour (works with presentation clickers!)
  useEffect(() => {
    if (subView !== "structure") return;
    const onKey = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement
      ) {
        return;
      }
      if (e.key === "ArrowRight") {
        e.preventDefault();
        applyTourStep(tourIndex === null ? 0 : (tourIndex + 1) % GUIDED_STEPS.length);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        applyTourStep(
          tourIndex === null
            ? GUIDED_STEPS.length - 1
            : (tourIndex - 1 + GUIDED_STEPS.length) % GUIDED_STEPS.length,
        );
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [subView, tourIndex]);

  const activeLayerSpec = LAYER_SPECS[selectedLayer ?? 5];
  const currentTour = tourIndex !== null ? GUIDED_STEPS[tourIndex] : null;
  const provenance = resolveSessionProvenance(latestValid, device);
  const readingHint = sessionReadingHint(activeSession, readings);

  return (
    <div className="space-y-4">
      {/* Header & 3 Sub-view Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-ink-primary tracking-tight">
            智能贴片数字孪生与硬件仿真
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            五层纳米酶智能贴片结构拆解 · 支持连续展开与键盘 ← / → 分步讲解
          </p>
        </div>

        <SegmentedTabs<TwinSubView>
          layoutGroup="digital-twin-subview"
          value={subView}
          onChange={setSubView}
          items={[
            { value: "structure", label: "贴片结构展示", icon: <Layers className="w-3.5 h-3.5" /> },
            { value: "signal", label: "传感器信号链路", icon: <Radio className="w-3.5 h-3.5" /> },
            { value: "simulator", label: "硬件仿真控制", icon: <Sliders className="w-3.5 h-3.5" /> },
          ]}
        />
      </div>

      {subView !== "simulator" && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-secondary">
          贴片 {patch?.patchSn || activeSession?.patchSn || "未登记"}
          <PatchLifecycleBadge snapshot={activeSession} shelfLifeHours={patch?.shelfLifeHours} />
        </div>
      )}
      {subView === "structure" ? (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-stretch">
          {/* Left 7 Cols: 2.5D Isometric Scientific SVG Canvas + 3 Controls */}
          <SpotlightCard className="xl:col-span-7 p-4 flex flex-col justify-between gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Cpu className="w-4 h-4 text-brand" />
                <span className="text-xs font-bold text-ink-primary">
                  五层智能贴片 2.5D 轴测数字孪生（点击任意层聚焦检视）
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {provenance ? (
                  <DataProvenanceBadge kind={provenance} />
                ) : (
                  <span className="text-[11px] text-ink-secondary whitespace-nowrap">{readingHint}</span>
                )}
                <DataProvenanceBadge kind="MODEL_INFERENCE" detail={MODEL_VERSION} />
              </div>
            </div>

            <div className="w-full h-[380px] sm:h-[420px] flex items-center justify-center">
              <PatchExplodedSvg
                explodePct={explodePct}
                selectedLayer={selectedLayer}
                onSelectLayer={(id) => {
                  setSelectedLayer(id);
                  setTourIndex(null);
                }}
                overlays={overlays}
                latestReading={latestValid}
                latestKinetics={latestKinetics}
              />
            </div>

            {/* Control 1: Continuous Explode Slider (0%-100%) */}
            <div className="rounded-xl bg-subtle/80 border border-hairline p-3 space-y-2.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-ink-primary">① 连续分解控制滑块</span>
                <span className="font-mono text-brand font-semibold tabular-nums">
                  {explodePct}%
                </span>
              </div>
              <div className="flex items-center gap-3 text-[11px] text-ink-secondary">
                <span className="shrink-0">完整结构</span>
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={explodePct}
                  onChange={(e) => {
                    setExplodePct(Number(e.target.value));
                    setTourIndex(null);
                  }}
                  aria-label="连续分解滑块"
                  className="flex-1 accent-emerald-600 h-1.5 rounded-lg bg-surface cursor-pointer"
                />
                <span className="shrink-0">分层结构</span>
              </div>

              {/* Control 2: 4 Overlay Toggles */}
              <div className="pt-2 border-t border-hairline flex flex-wrap items-center gap-2 text-xs">
                <span className="text-[11px] font-semibold text-ink-primary mr-1">
                  ② 结构标签开关：
                </span>
                {(
                  [
                    ["labels", "结构标注"],
                    ["signalPath", "信号路径"],
                    ["chipDesignators", "芯片位号"],
                    ["rawSignals", "原始电信号"],
                  ] as const
                ).map(([k, label]) => (
                  <label
                    key={k}
                    className={cn(
                      "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11px] cursor-pointer select-none transition-colors",
                      overlays[k]
                        ? "bg-brand-soft text-brand border-brand/30 font-medium"
                        : "bg-surface text-ink-secondary border-hairline",
                    )}
                  >
                    <input
                      type="checkbox"
                      checked={overlays[k]}
                      onChange={(e) =>
                        setOverlays((prev) => ({ ...prev, [k]: e.target.checked }))
                      }
                      className="accent-emerald-600 rounded"
                    />
                    <span>{label}</span>
                  </label>
                ))}
              </div>
            </div>
          </SpotlightCard>

          {/* Right 5 Cols: 6-Step Guided Tour + Layer Inspector */}
          <div className="xl:col-span-5 flex flex-col gap-4">
            {/* Control 3: 6-Step Guided Technical Tour with <- / -> keyboard shortcuts */}
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-bold text-ink-primary">
                  <Sparkles className="w-4 h-4 text-brand" />
                  <span>③ 6 步答辩技术讲解模式（键盘 ← / → 切换）</span>
                </div>
                <div className="flex items-center gap-1">
                  <Button
                    size="xs"
                    variant="outline"
                    onClick={() =>
                      applyTourStep(
                        tourIndex === null
                          ? GUIDED_STEPS.length - 1
                          : (tourIndex - 1 + GUIDED_STEPS.length) % GUIDED_STEPS.length,
                      )
                    }
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                  </Button>
                  <Button
                    size="xs"
                    variant="outline"
                    onClick={() =>
                      applyTourStep(
                        tourIndex === null ? 0 : (tourIndex + 1) % GUIDED_STEPS.length,
                      )
                    }
                  >
                    <ChevronRight className="w-3.5 h-3.5" />
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-3 gap-1.5">
                {GUIDED_STEPS.map((st, idx) => (
                  <button
                    key={st.step}
                    type="button"
                    onClick={() => applyTourStep(idx)}
                    className={cn(
                      "px-2 py-1.5 rounded-xl text-[11px] font-medium border text-left transition-colors truncate",
                      tourIndex === idx
                        ? "bg-brand text-white border-brand shadow-sm"
                        : "bg-subtle/60 text-ink-primary border-hairline hover:border-brand/40",
                    )}
                  >
                    {st.title}
                  </button>
                ))}
              </div>

              {currentTour ? (
                <div className="rounded-xl bg-brand-soft/60 border border-brand/20 p-3 text-xs text-ink-primary leading-relaxed">
                  <span className="font-bold text-brand mr-1.5">{currentTour.title}：</span>
                  {currentTour.narration}
                </div>
              ) : (
                <p className="text-[11px] text-ink-secondary">
                  点击任意讲解步骤或按键盘 `← / →` 方向键，自动联动展开比例、高亮目标层与芯片/信号标注。
                </p>
              )}
            </div>

            {/* Layer Selector Pills + Detailed Layer Inspector Card */}
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3 flex-1">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-bold text-ink-primary">物理层材质与实时参数检视</span>
                <div className="flex gap-1">
                  {([1, 2, 3, 4, 5] as PatchLayerId[]).map((id) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => {
                        setSelectedLayer(id);
                        setTourIndex(null);
                      }}
                      className={cn(
                        "px-2 py-0.5 rounded-lg text-[11px] font-mono font-semibold border transition-colors",
                        (selectedLayer ?? 5) === id
                          ? "bg-brand text-white border-brand"
                          : "bg-subtle text-ink-secondary border-hairline hover:text-ink-primary",
                      )}
                    >
                      L{id}
                    </button>
                  ))}
                </div>
              </div>

              <div className="rounded-xl bg-subtle/60 border border-hairline p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-ink-primary">
                    {activeLayerSpec.code} · {activeLayerSpec.name}
                  </h3>
                  <span className="px-2 py-0.5 rounded-full bg-surface border border-hairline text-[10px] text-ink-secondary">
                    {activeLayerSpec.sourceNote}
                  </span>
                </div>
                <div>
                  <span className="text-ink-secondary">核心材料：</span>
                  <span className="font-medium text-ink-primary">{activeLayerSpec.material}</span>
                </div>
                <p className="text-ink-secondary leading-relaxed">
                  {activeLayerSpec.principle}
                </p>
                <div className="rounded-lg bg-surface border border-hairline p-2.5 text-[11px]">
                  <div className="font-semibold text-brand mb-0.5">经核验实验与工程参数</div>
                  <div className="text-ink-primary">{activeLayerSpec.verifiedParam}</div>
                </div>
              </div>

              {/* Live Synchronized Telemetry / Kinetics */}
              <div className="grid grid-cols-2 gap-2.5 text-xs">
                <div className="rounded-xl bg-subtle/50 border border-hairline p-2.5 space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] text-ink-secondary">实时微环境输入</span>
                    {provenance ? (
                      <DataProvenanceBadge kind={provenance} />
                    ) : (
                      <span className="text-[10px] text-ink-secondary whitespace-nowrap">{readingHint}</span>
                    )}
                  </div>
                  <div className="font-mono font-bold text-ink-primary tabular-nums">
                    pH {latestValid?.phValue?.toFixed(2) ?? "--"} · ROS{" "}
                    {latestValid?.rosUmol?.toFixed(0) ?? "--"}
                  </div>
                </div>
                <div className="rounded-xl bg-subtle/50 border border-hairline p-2.5 space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] text-ink-secondary">LACS/ZFMs 推演</span>
                    <DataProvenanceBadge kind="MODEL_INFERENCE" />
                  </div>
                  <div className="font-mono font-bold text-indigo-700 tabular-nums">
                    释药 {latestKinetics?.lacsReleaseRatePct.toFixed(1) ?? "--"}% · POD{" "}
                    {latestKinetics?.zfmsPodActivity.toFixed(0) ?? "--"}%
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {subView === "signal" ? (
        <SignalChainView
          readings={readings}
          device={device}
          hint={readingHint}
          sessionKey={activeSession?.id}
        />
      ) : null}

      {subView === "simulator" ? <HardwareSimulatorView selectedWoundId={selectedWoundId} /> : null}
    </div>
  );
}
