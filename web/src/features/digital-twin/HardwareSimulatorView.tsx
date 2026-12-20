import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { useAuthStore } from "@/stores/authStore";
import { DemoDataManagerDialog } from "./DemoDataManagerDialog";
import { useState } from "react";
import { SimulatorStreamSwitch } from "./SimulatorStreamSwitch";
import {
  AlertTriangle,
  CheckCircle2,
  Play,
  ShieldAlert,
  Terminal,
  Zap,
} from "lucide-react";
import type { SimulatorScenario } from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { Button, Switch } from "@/components/ui/Primitives";
import { METRIC_REGISTRY } from "@/config/metrics";
import { formatShortTime } from "@/lib/formatters";
import { conductivityToHumidity, humidityToConductivity, SCENARIO_PRESETS, useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

const SCENARIO_CARDS: Array<{
  key: SimulatorScenario;
  title: string;
  desc: string;
  badge: string;
  tone: string;
}> = [
  {
    key: "NORMAL_HEALING",
    title: "正常增殖愈合",
    desc: "pH 6.72 · ROS 32 · 温度 36.45°C · SOD 促愈主导",
    badge: "稳态缓释 ~26%",
    tone: "border-emerald-200 hover:border-emerald-400 bg-emerald-50/40",
  },
  {
    key: "MRSA_INFECTION",
    title: "MRSA 细菌感染恶化",
    desc: "pH 8.28 · ROS 420 · 温度 38.45°C · 触发高危红警",
    badge: "POD 抗菌 + 爆发释药",
    tone: "border-red-200 hover:border-red-400 bg-red-50/40",
  },
  {
    key: "DIABETIC_OXIDATIVE",
    title: "糖尿病高糖氧化应激",
    desc: "pH 7.68 · ROS 265 · 血糖 18.4 mmol/L · 三因子耦合",
    badge: "高糖炎症预警",
    tone: "border-amber-200 hover:border-amber-400 bg-amber-50/40",
  },
  {
    key: "LACS_THERAPY_RESPONSE",
    title: "贴片响应给药好转",
    desc: "pH 7.05 · ROS 95 · 温度 36.85°C · 风险显著回落",
    badge: "治疗有效过渡",
    tone: "border-teal-200 hover:border-teal-400 bg-teal-50/40",
  },
];

export function HardwareSimulatorView({ selectedWoundId }: { selectedWoundId: number }) {
  const doctor = useAuthStore(s => s.user?.role === "DOCTOR");
  const [manage, setManage] = useState(false);
  const session = useTelemetryStore(s => s.sessions.find(v => v.woundId === selectedWoundId && v.status === "ACTIVE"));
  const patch = useTelemetryStore(s => s.patches.find(p => p.id === session?.patchId));
  const injectScenario = useTelemetryStore((s) => s.injectScenario);
  const injectSimulatedReading = useTelemetryStore((s) => s.injectSimulatedReading);
  const hexLogs = useTelemetryStore((s) => s.hexLogs).filter((log) => log.woundId === selectedWoundId);

  const initial = SCENARIO_PRESETS.NORMAL_HEALING;
  const [ph, setPh] = useState(initial.ph);
  const [ros, setRos] = useState(initial.ros);
  const [glucose, setGlucose] = useState(initial.glucose);
  const [temp, setTemp] = useState(initial.temp);
  const [{ ideControl, value }, setIde] = useState<{
    ideControl: "conductivity" | "humidity";
    value: number;
  }>({ ideControl: "conductivity", value: initial.conductivity });
  const humidity = ideControl === "humidity" ? value : conductivityToHumidity(value);
  const conductivity = ideControl === "conductivity" ? value : humidityToConductivity(value);

  const [faultSuspect, setFaultSuspect] = useState(false);
  const [faultCrcFail, setFaultCrcFail] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const [injecting, setInjecting] = useState(false);
  const inject = async (send: () => ReturnType<typeof injectSimulatedReading>) => {
    if (injecting) return;
    setInjecting(true);
    setFeedback(null);
    try {
      const result = await send();
      setFeedback({ ok: result.accepted, text: result.reason });
    } catch {
      setFeedback({ ok: false, text: "仿真数据提交失败，请检查设备、输入和网络连接后重试。" });
    } finally {
      setInjecting(false);
    }
  };

  const triggerManualInject = () =>
    inject(() => injectSimulatedReading({
      woundId: selectedWoundId,
      ph,
      ros,
      glucose,
      temp,
      humidity,
      conductivity,
      ideControl,
      faultSuspect,
      faultCrcFail,
      scenarioLabel: faultCrcFail
        ? "CRC 故障注入"
        : faultSuspect
          ? "电极高阻待核验"
          : "手动微调注入",
    }));

  return (
    <div className="space-y-4">
      {/* 4 One-Click Clinical Scenario Cards */}
      <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Zap className="w-4 h-4 text-brand" />
            <h3 className="text-sm font-semibold text-ink-primary">
              临床场景仿真
            </h3>
          </div>
          <div className="flex gap-2 items-center">
            <DataProvenanceBadge kind="SIMULATED" />
            {doctor && <Button size="sm" variant="secondary" onClick={() => setManage(true)}>演示数据管理</Button>}
          </div>
        </div>
        {doctor && manage && <DemoDataManagerDialog onClose={() => setManage(false)} />}
        <div className="flex gap-2 items-center flex-wrap text-xs">
          贴片 {patch?.patchSn || session?.patchSn || "未登记"}
          <PatchLifecycleBadge snapshot={session} shelfLifeHours={patch?.shelfLifeHours} detailed />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {SCENARIO_CARDS.map((card) => (
            <button
              key={card.key}
              type="button"
              disabled={injecting}
              onClick={() => void inject(() => injectScenario(selectedWoundId, card.key))}
              className={cn(
                "text-left rounded-2xl border p-3.5 transition-all space-y-1.5",
                card.tone,
              )}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="text-xs font-bold text-ink-primary">{card.title}</span>
                <span className="px-1.5 py-0.5 rounded-md bg-white/80 text-[10px] font-medium text-ink-secondary">
                  {card.badge}
                </span>
              </div>
              <p className="text-[11px] text-ink-secondary leading-relaxed">{card.desc}</p>
            </button>
          ))}
        </div>
      </div>

      {/* Manual 5-Dim Sliders + Fault Injection + Stream Control */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3.5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-ink-primary">五维手动微调与故障注入</h3>
            <SimulatorStreamSwitch woundId={selectedWoundId} />
          </div>

          <div className="space-y-2.5 text-xs">
            {(
              [
                { key: "ph" as const, val: ph, set: setPh, min: 5.2, max: 8.8, step: 0.01 },
                { key: "ros" as const, val: ros, set: setRos, min: 10, max: 480, step: 1 },
                { key: "glucose" as const, val: glucose, set: setGlucose, min: 3.5, max: 22, step: 0.1 },
                { key: "temp" as const, val: temp, set: setTemp, min: 34.0, max: 39.5, step: 0.05 },
                {
                  key: "humidity" as const,
                  val: humidity,
                  set: (value: number) => setIde({ ideControl: "humidity", value }),
                  min: conductivityToHumidity(0.4),
                  max: conductivityToHumidity(26),
                  step: "any",
                },
                {
                  key: "conductivity" as const,
                  val: conductivity,
                  set: (value: number) => setIde({ ideControl: "conductivity", value }),
                  min: 0.4,
                  max: 26,
                  step: "any",
                },
              ] as const
            ).map((item) => {
              const spec = METRIC_REGISTRY[item.key];
              return (
                <div key={item.key} className="space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 text-ink-secondary">
                      <span
                        className="w-2 h-2 rounded-full"
                        style={{ backgroundColor: spec.color }}
                      />
                      {spec.label}
                    </span>
                    <span className="font-mono font-semibold text-ink-primary tabular-nums">
                      {item.val.toFixed(spec.precision)} {spec.unit}
                    </span>
                  </div>
                  <input
                    type="range"
                    aria-label={spec.label}
                    min={item.min}
                    max={item.max}
                    step={item.step}
                    value={item.val}
                    onChange={(e) => item.set(Number(e.target.value))}
                    className="w-full accent-emerald-600 h-1.5 rounded-lg bg-subtle cursor-pointer"
                  />
                </div>
              );
            })}
            <p className="text-ink-secondary">湿润度与电导率由同组 IDE 电极阻抗耦合测定</p>
          </div>

          <div className="rounded-xl bg-subtle/70 border border-hairline p-3 space-y-2">
            <div className="text-[11px] font-semibold text-ink-primary flex items-center gap-1.5">
              <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
              质控门禁故障注入开关
            </div>
            <div className="flex flex-wrap gap-3">
              <Switch
                checked={faultSuspect}
                onCheckedChange={(v) => {
                  setFaultSuspect(v);
                  if (v) setFaultCrcFail(false);
                }}
                label="模拟电极接触不良（待核验）"
              />
              <Switch
                checked={faultCrcFail}
                onCheckedChange={(v) => {
                  setFaultCrcFail(v);
                  if (v) setFaultSuspect(false);
                }}
                label="模拟 CRC-16 帧校验失败拦截"
              />
            </div>
          </div>

          {feedback ? (
            <div
              role={feedback.ok ? "status" : "alert"}
              className={cn(
                "rounded-xl px-3 py-2 text-xs font-medium flex items-center gap-2 border",
                feedback.ok
                  ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                  : "bg-red-50 text-red-800 border-red-200",
              )}
            >
              {feedback.ok ? (
                <CheckCircle2 className="w-4 h-4 shrink-0" />
              ) : (
                <ShieldAlert className="w-4 h-4 shrink-0" />
              )}
              <span>{feedback.text}</span>
            </div>
          ) : null}

          <Button size="md" className="w-full" disabled={injecting} onClick={triggerManualInject}>
            <Play className="w-4 h-4" />
            <span>封装 20B 十六进制帧并注入流水线</span>
          </Button>
        </div>

        {/* Monospace HexFrameTerminal */}
        <div className="lg:col-span-7 rounded-2xl bg-[#071A16] border border-emerald-500/25 shadow-clinical p-4 flex flex-col text-emerald-100">
          <div className="flex items-center justify-between gap-2 pb-2.5 border-b border-emerald-500/20">
            <div className="flex items-center gap-2 text-xs font-mono font-semibold text-emerald-300">
              <Terminal className="w-4 h-4" />
              <span>实时遥测数据帧</span>
            </div>
            <span className="text-[10px] font-mono text-emerald-400/80 tabular-nums">
              最近 {hexLogs.length} 帧
            </span>
          </div>

          <div className="flex-1 mt-2.5 space-y-2 max-h-[380px] overflow-y-auto pr-1 font-mono text-[11px]">
            {hexLogs.map((log) => (
              <div
                key={log.id}
                className={cn(
                  "rounded-xl p-2.5 border space-y-1",
                  log.crcValid
                    ? "bg-emerald-950/50 border-emerald-500/20"
                    : "bg-red-950/60 border-red-500/40",
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[10px]">
                  <span className="text-emerald-400 tabular-nums">
                    [{formatShortTime(log.timestamp)}] {log.deviceUid} · 序号 {log.seqNo}
                  </span>
                  <div className="flex items-center gap-1.5">
                    <span
                      className={cn(
                        "px-1.5 py-0.2 rounded font-semibold",
                        log.crcValid
                          ? "bg-emerald-500/20 text-emerald-300"
                          : "bg-red-500/30 text-red-200",
                      )}
                    >
                      {log.crcValid ? "校验通过" : "校验失败"}
                    </span>
                    <span className="px-1.5 py-0.2 rounded bg-teal-500/15 text-teal-200">
                      {log.dedupStatus === "ACCEPTED" ? "已接收" : "已拦截"}
                    </span>
                    {log.latencyMs != null && <span className="text-emerald-400/70 tabular-nums">{log.latencyMs}ms</span>}
                  </div>
                </div>
                <div className="text-emerald-200 tracking-wider break-all">
                  {log.hexFrame}
                </div>
                <div className="text-[10px] text-emerald-300/75">{log.summary}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
