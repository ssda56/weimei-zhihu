import { BiosignalWave, NanozymeLatticeBg, PatchLogoMark } from "@/components/brand/BrandMotifs";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { METRIC_KEYS, METRIC_REGISTRY } from "@/config/metrics";

const PILLARS = [
  {
    key: "clinician",
    title: "医护工作台",
    subtitle: "多患者卡片/列表监测 · 创面详情主图优先 · AI 分析与 RAG",
    path: "/clinician/monitor",
  },
  {
    key: "patient",
    title: "患者移动端",
    subtitle: "今日监测覆盖率 · 面积较基线变化 · 7 态一键 SOS 闭环",
    path: "/patient/overview",
  },
  {
    key: "digital-twin",
    title: "智能贴片数字孪生",
    subtitle: "科研级 5 层材质 2.5D SVG · 连续分解 · 6 步方向键讲解",
    path: "/digital-twin",
  },
  {
    key: "showcase",
    title: "国创赛可视化大屏",
    subtitle: "16:9 25/50/25 视觉重心 · 明亮学术/深翠路演双主题",
    path: "/showcase",
  },
];

export default function App() {
  return (
    <div className="min-h-screen bg-canvas text-ink-primary relative overflow-hidden">
      <NanozymeLatticeBg className="absolute right-0 top-0 w-80 h-80" />
      <main className="max-w-5xl mx-auto px-6 py-12 relative z-10 space-y-8">
        <header className="flex items-center justify-between bg-surface border border-hairline rounded-2xl p-6 shadow-clinical">
          <div className="flex items-center gap-4">
            <PatchLogoMark className="w-10 h-10" />
            <div>
              <h1 className="text-xl font-semibold tracking-tight">
                微酶智护 · 智能创面微环境监测与 AI 临床决策平台
              </h1>
              <p className="text-sm text-ink-secondary mt-0.5">
                项目框架已就绪 · 16 表临床模型 · Verify-Before-Emit 五层校验 · 独立 RAG
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <DataProvenanceBadge kind="LIVE_DEVICE" />
            <DataProvenanceBadge kind="MODEL_INFERENCE" detail="lacs-zfms-v1.0" />
          </div>
        </header>

        <BiosignalWave />

        <section className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {PILLARS.map((pillar) => (
            <div
              key={pillar.key}
              className="bg-surface border border-hairline rounded-2xl p-5 shadow-clinical"
            >
              <div className="flex items-center justify-between">
                <h2 className="text-base font-semibold">{pillar.title}</h2>
                <span className="font-mono text-xs text-ink-secondary">{pillar.path}</span>
              </div>
              <p className="text-sm text-ink-secondary mt-2">{pillar.subtitle}</p>
            </div>
          ))}
        </section>

        <section className="bg-surface border border-hairline rounded-2xl p-5 shadow-clinical">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold">统一指标注册表 (src/config/metrics.ts)</h3>
            <DataProvenanceBadge kind="SIMULATED" />
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-3">
            {METRIC_KEYS.map((key) => {
              const spec = METRIC_REGISTRY[key];
              return (
                <div
                  key={spec.key}
                  className="rounded-xl bg-subtle/60 border border-hairline p-3 space-y-1"
                >
                  <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                    <span
                      className="w-2 h-2 rounded-full"
                      style={{ backgroundColor: spec.color }}
                    />
                    <span>{spec.shortLabel}</span>
                  </div>
                  <div className="text-sm font-semibold tabular-nums">
                    {spec.normalMin}–{spec.normalMax}{" "}
                    <span className="text-xs font-normal text-ink-secondary">{spec.unit}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </main>
    </div>
  );
}
