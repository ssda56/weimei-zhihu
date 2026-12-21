import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { useRouteWoundContext, WoundSelectionPrompt } from "@/components/shared/WoundRoute";
import { ClinicalDataStatus } from "@/components/shared/ClinicalDataStatus";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import {
  BatteryCharging,
  CalendarClock,
  ClipboardList,
  HeartPulse,
  LogOut,
  MessageCircleHeart,
  Plus,
  Send,
  ShieldCheck,
  Smartphone,
  Watch,
} from "lucide-react";
import { useWoundAiStream } from "@/features/ai/useWoundAiStream";
import { fetchAiSessionsApi, isAiSessionMismatch, USE_MOCK_DATA } from "@/api/service";
import { CARE_EVENT_LABELS, type AiMessage, type PatientRecord, type WoundRecord } from "@/api/types";
import { PatchLogoMark } from "@/components/brand/BrandMotifs";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button } from "@/components/ui/Primitives";
import { formatMetricValue, METRIC_REGISTRY, type MetricKey } from "@/config/metrics";
import { PatientSosFlow } from "@/features/alerts/PatientSosFlow";
import {
  formatDateOnly,
  formatFullDateTime,
  getMetricSeverity,
} from "@/lib/formatters";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";
import { cn } from "@/lib/utils";
import { useClinicalSave } from "./useClinicalSave";

type PatientTab = "overview" | "records" | "assistant";

const PATIENT_QUICK_QUESTIONS = [
  "洗澡时贴片防水吗？",
  "现在需要去医院换药吗？",
  "今天我的监测指标在参考区间吗？",
];

function getPlainMetricDesc(key: MetricKey, val: number | null | undefined): {
  title: string;
  desc: string;
  tone: "normal" | "warning" | "critical";
} {
  const sev = getMetricSeverity(key, val);
  const titleMap: Record<MetricKey, string> = {
    ph: "酸碱环境",
    ros: "氧化应激指标",
    glucose: "局部血糖",
    temp: "局部温度",
    humidity: "创面湿润度",
    conductivity: "渗出液电导率",
  };
  if (val === null || val === undefined) {
    return { title: titleMap[key], desc: "暂无有效读数", tone: "normal" };
  }
  if (sev === "critical") {
    return { title: titleMap[key], desc: "高于关注线 · 建议联系医护", tone: "critical" };
  }
  if (sev === "warning") {
    return { title: titleMap[key], desc: "轻度偏离参考区间", tone: "warning" };
  }
  return { title: titleMap[key], desc: "处于参考区间", tone: "normal" };
}

export function PatientMobileView() {
  const [tab, setTab] = useState<PatientTab>("overview");
  const user = useAuthStore((s) => s.user);
  const hydrated = useTelemetryStore((s) => s.hydrated);
  const isDoctorPreview = user?.role === "DOCTOR";
  const { wound, patient } = useRouteWoundContext();
  if (!hydrated) return <ClinicalDataStatus />;
  if (!wound || !patient) return isDoctorPreview ? <WoundSelectionPrompt /> : <ClinicalDataStatus />;

  return (
    <PatientWoundView
      key={`${user?.userId}:${patient.id}:${wound.id}`}
      wound={wound}
      patient={patient}
      isDoctorPreview={isDoctorPreview}
      tab={tab}
      setTab={setTab}
    />
  );
}

function PatientWoundView({
  patient, wound, isDoctorPreview, tab, setTab,
}: {
  patient: PatientRecord;
  wound: WoundRecord;
  isDoctorPreview: boolean;
  tab: PatientTab;
  setTab: (tab: PatientTab) => void;
}) {
  const navigate = useNavigate();
  const logout = useAuthStore((s) => s.logout);
  const setAlertSheetOpen = useUiStore((s) => s.setAlertSheetOpen);
  const devices = useTelemetryStore((s) => s.devices);
  const patches = useTelemetryStore((s) => s.patches);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const measurementsByWound = useTelemetryStore((s) => s.measurementsByWound);
  const careEventsByWound = useTelemetryStore((s) => s.careEventsByWound);
  const addCareEvent = useTelemetryStore((s) => s.addCareEvent);

  const session = sessions.find(
    (s) => s.woundId === wound.id && s.status === "ACTIVE",
  );
  const device = devices.find((d) => d.id === session?.deviceId);
  const patch = patches.find((p) => p.id === session?.patchId);

  const telemetry = useMemo(
    () =>
      selectSessionTelemetry(
        readingsByWound[wound.id] ?? [],
        kineticsByWound[wound.id] ?? [],
        session?.id,
      ),
    [readingsByWound, kineticsByWound, wound.id, session?.id],
  );
  const latestValid = telemetry.latestReading;
  const latestKinetics = telemetry.latestKinetics;
  const measurements = measurementsByWound[wound.id] ?? [];
  const latestMeasurement = measurements[measurements.length - 1];
  const careEvents = careEventsByWound[wound.id] ?? [];

  // Patient self-report symptom state
  const { saving, error, setError, save } = useClinicalSave(
    "症状提交失败，请核对护理记录后重试。已保留本次输入。",
  );
  const [symptomTitle, setSymptomTitle] = useState("");
  const [symptomDetail, setSymptomDetail] = useState("");
  const [showSymptomForm, setShowSymptomForm] = useState(false);

  // Patient AI Care Assistant (strictly Layer-5 protected)
  const [aiInput, setAiInput] = useState("");
  const { isStreaming: aiBusy, runStream } = useWoundAiStream(wound.id);
  const context = { woundId: wound.id, woundCode: wound.woundCode, patientName: patient.name };
  const aiWelcome = (): AiMessage => ({
    ...context,
    id: "pat-ai-welcome",
    role: "assistant",
    createdAt: new Date().toISOString(),
    content: `您好，${patient.name}！我是微酶智护居家护理助手。我可以帮您解读今日监测数据与日常护理解答；**不替代医生诊断或开具处方**，如遇突发不适请直接点击「一键 SOS」。`,
  });
  const [aiMessages, setAiMessages] = useState<AiMessage[]>([aiWelcome()]);
  // Conversation session of THIS wound only; null until the first answer is persisted.
  const [activeAiSessionId, setActiveAiSessionId] = useState<number | null>(null);
  const [aiHistoryError, setAiHistoryError] = useState(false);
  const [aiNotice, setAiNotice] = useState<string | null>(null);
  const aiMessageSeqRef = useRef(0);
  const aiMountedRef = useRef(true);
  const aiWoundIdRef = useRef(wound.id);
  const aiActionSeqRef = useRef(0);

  useEffect(() => {
    aiWoundIdRef.current = wound.id;
  }, [wound.id]);

  useEffect(() => {
    aiMountedRef.current = true;
    return () => {
      aiMountedRef.current = false;
    };
  }, []);

  // Mount: restore this wound's latest conversation. A late response can never land on
  // another patient or wound (key remount + abort + wound re-check).
  useEffect(() => {
    if (USE_MOCK_DATA) return;
    const seq = ++aiActionSeqRef.current;
    const controller = new AbortController();
    fetchAiSessionsApi(
      wound.id,
      { woundCode: wound.woundCode, patientName: patient.name },
      controller.signal,
    )
      .then((list) => {
        if (controller.signal.aborted || !aiMountedRef.current) return;
        if (aiWoundIdRef.current !== wound.id || aiActionSeqRef.current !== seq) return;
        const latestSession = list[0];
        if (latestSession && latestSession.messages.length > 0) {
          setAiMessages(latestSession.messages);
          setActiveAiSessionId(latestSession.id);
        }
      })
      .catch(() => {
        if (controller.signal.aborted || !aiMountedRef.current) return;
        if (aiWoundIdRef.current !== wound.id || aiActionSeqRef.current !== seq) return;
        setAiHistoryError(true);
      });
    return () => {
      aiActionSeqRef.current += 1;
      controller.abort();
    };
  }, [wound.id, wound.woundCode, patient.name]);

  const provenance = resolveSessionProvenance(latestValid, device);
  const readingHint = sessionReadingHint(session, telemetry.readings);
  const areaDeltaPct = latestMeasurement
    ? (
        ((latestMeasurement.areaCm2 - wound.initialAreaCm2) /
          wound.initialAreaCm2) *
        100
      ).toFixed(1)
    : null;

  // Coverage ring geometry (strictly TODAY'S VALID MONITORING COVERAGE %, never 100 - risk_score!)
  const coveragePct = wound.todayValidCoveragePct;
  const radius = 38;
  const circumference = 2 * Math.PI * radius;
  const strokeOffset = circumference * (1 - coveragePct / 100);

  const handleAddSymptom = async (e: FormEvent) => {
    e.preventDefault();
    if (!symptomTitle.trim()) return setError("请输入症状描述。");
    const saved = await save(() =>
      addCareEvent(wound.id, {
        eventType: "PATIENT_SYMPTOM",
        title: symptomTitle.trim(),
        detail: symptomDetail.trim(),
        operatorName: patient.name,
        operatorRole: "PATIENT",
      }),
    );
    if (!saved) return;
    setSymptomTitle("");
    setSymptomDetail("");
    setShowSymptomForm(false);
  };

  const askPatientAi = async (q: string) => {
    const clean = q.trim();
    if (!clean || aiBusy) return;
    const requestWoundId = wound.id;
    const stillCurrent = () => aiMountedRef.current && aiWoundIdRef.current === requestWoundId;
    aiMessageSeqRef.current += 1;
    const aId = `pa-${aiMessageSeqRef.current}`;
    const uId = `pu-${aiMessageSeqRef.current}`;
    const updateAnswer = (patch: Partial<AiMessage>) =>
      setAiMessages((prev) => prev.map((m) =>
        m.id === aId && m.woundId === context.woundId ? { ...m, ...patch } : m,
      ));
    await runStream(
      {
        question: clean,
        wound,
        latestReading: latestValid,
        latestKinetics,
        patientSafeMode: true,
        aiSessionId: activeAiSessionId,
      },
      {
        onStart: () => {
          // A question makes a pending history restore obsolete.
          aiActionSeqRef.current += 1;
          const base = { ...context, createdAt: new Date().toISOString() };
          setAiMessages((prev) => [
            ...prev,
            { ...base, id: uId, role: "user", content: clean },
            { ...base, id: aId, role: "assistant", content: "" },
          ]);
          setAiInput("");
          setAiNotice(null);
        },
        onVerification: (verification) => updateAnswer({ verification }),
        onChunk: (content) => updateAnswer({ content }),
        onDone: (_totalDurationMs, meta) => {
          if (!stillCurrent()) return;
          const nextSessionId = meta?.aiSessionId;
          if (nextSessionId) setActiveAiSessionId(nextSessionId);
        },
        onError: (error) => {
          if (!stillCurrent()) return;
          if (isAiSessionMismatch(error)) {
            // Never reuse a refused session: start clean and tell the patient to ask again.
            setActiveAiSessionId(null);
            setAiMessages([aiWelcome()]);
            setAiNotice("当前对话已失效，已为您开启新对话，请重新提问。");
            return;
          }
          updateAnswer({ content: "分析未完成，请重试。", verification: undefined });
        },
      },
    );
  };

  const phoneBody = (
    <div className="flex flex-col h-full bg-[#F6FAF8] text-ink-primary overflow-hidden">
      {/* Mobile Top Header */}
      <header className="px-4 py-3 bg-surface border-b border-hairline flex items-center justify-between shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <PatchLogoMark className="w-6 h-6 shrink-0" />
          <div className="min-w-0">
            <div className="text-xs font-bold text-ink-primary truncate">
              微酶智护 · 居家守护
            </div>
            <div className="text-[10px] text-ink-secondary truncate">
              {patient.name} · {wound.woundSite}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          {provenance ? (
            <DataProvenanceBadge kind={provenance} />
          ) : (
            <span className="text-[11px] text-ink-secondary whitespace-nowrap">{readingHint}</span>
          )}
          {!isDoctorPreview ? (
            <button
              type="button"
              onClick={() => {
                logout();
                navigate("/login");
              }}
              aria-label="退出登录"
              className="p-1.5 rounded-lg text-ink-secondary hover:text-red-600 hover:bg-red-50"
            >
              <LogOut className="w-3.5 h-3.5" />
            </button>
          ) : null}
        </div>
      </header>

      {/* Scrollable Mobile Content */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3.5">
        {tab === "overview" ? (
          <>
            {/* Top Monitoring Coverage Ring & Measured Area Progress Card */}
            <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex items-center gap-4">
                {/* Ring: TODAY'S VALID MONITORING COVERAGE (%) — NEVER 100 - risk_score */}
                <div className="relative w-24 h-24 shrink-0 flex items-center justify-center">
                  <svg className="w-24 h-24 -rotate-90" viewBox="0 0 96 96">
                    <circle
                      cx="48"
                      cy="48"
                      r={radius}
                      fill="none"
                      stroke="#E6F1EC"
                      strokeWidth="8"
                    />
                    <circle
                      cx="48"
                      cy="48"
                      r={radius}
                      fill="none"
                      stroke="#059669"
                      strokeWidth="8"
                      strokeLinecap="round"
                      strokeDasharray={circumference}
                      strokeDashoffset={strokeOffset}
                    />
                  </svg>
                  <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
                    <span className="text-xl font-bold text-ink-primary tabular-nums leading-none">
                      {coveragePct}%
                    </span>
                    <span className="text-[9px] text-ink-secondary mt-0.5">
                      今日有效覆盖
                    </span>
                  </div>
                </div>

                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="text-xs font-bold text-ink-primary">
                    今日有效监测覆盖率
                  </div>
                  <div className="rounded-xl bg-subtle/70 border border-hairline p-2 space-y-0.5">
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-[10px] text-ink-secondary">
                        面积较基线变化
                      </span>
                      <DataProvenanceBadge kind="MANUAL_ENTRY" />
                    </div>
                    <div className="text-sm font-bold text-emerald-700 tabular-nums">
                      {areaDeltaPct !== null
                        ? `${Number(areaDeltaPct) > 0 ? `+${areaDeltaPct}%` : `${areaDeltaPct}%`}`
                        : "--"}
                      <span className="text-[10px] font-normal text-ink-secondary ml-1">
                        ({latestMeasurement ? formatDateOnly(latestMeasurement.measuredAt) : "暂无"})
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              {/* Objective Daily Monitoring Summary */}
              <div className="rounded-xl bg-subtle/60 border border-hairline p-2.5 text-[11px] text-ink-primary leading-relaxed">
                <span className="font-semibold text-brand">今日监测摘要：</span>
                {wound.todayObjectiveSummary}
              </div>

              {/* Gated Healing Time Forecast */}
              <div className="flex items-center justify-between gap-2 text-[11px] pt-1 border-t border-hairline">
                <span className="text-ink-secondary">预计恢复参考</span>
                {wound.forecastEligible && wound.predictedHealingDays ? (
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-ink-primary tabular-nums">
                      约 {wound.predictedHealingRangeDays?.[0]}–
                      {wound.predictedHealingRangeDays?.[1]} 天
                    </span>
                    <DataProvenanceBadge
                      kind="MODEL_INFERENCE"
                      detail={wound.modelVersion}
                    />
                  </div>
                ) : (
                  <span className="text-amber-700 font-medium">
                    数据不足，暂无法预测
                  </span>
                )}
              </div>
            </section>

            {/* Plain-Language 5-Dim Microenvironment Status Cards (2x2 + 1) */}
            <section className="space-y-2">
              <div className="flex items-center justify-between px-0.5">
                <h3 className="text-xs font-bold text-ink-primary">今日微环境状态</h3>
                {provenance ? (
                  <DataProvenanceBadge kind={provenance} />
                ) : (
                  <span className="text-[11px] text-ink-secondary">{readingHint}</span>
                )}
              </div>
              <div className="grid grid-cols-2 gap-2">
                {(
                  [
                    { key: "ph" as const, val: latestValid?.phValue },
                    { key: "ros" as const, val: latestValid?.rosUmol },
                    { key: "glucose" as const, val: latestValid?.glucoseMmol },
                    { key: "temp" as const, val: latestValid?.tempC },
                  ] as const
                ).map(({ key, val }) => {
                  const spec = METRIC_REGISTRY[key];
                  const info = getPlainMetricDesc(key, val);
                  return (
                    <div
                      key={key}
                      className="rounded-xl bg-surface border border-hairline p-2.5 space-y-1"
                    >
                      <div className="flex items-center justify-between">
                        <span className="text-[11px] text-ink-secondary flex items-center gap-1">
                          <span
                            className="w-2 h-2 rounded-full"
                            style={{ backgroundColor: spec.color }}
                          />
                          {info.title}
                        </span>
                        <span className="text-xs font-bold tabular-nums text-ink-primary">
                          {formatMetricValue(key, val)}
                          <span className="text-[10px] font-normal text-ink-secondary ml-0.5">
                            {spec.unit === "pH" ? "" : spec.unit}
                          </span>
                        </span>
                      </div>
                      <div
                        className={cn(
                          "text-[10px] font-medium",
                          info.tone === "critical"
                            ? "text-red-600"
                            : info.tone === "warning"
                              ? "text-amber-700"
                              : "text-emerald-700",
                        )}
                      >
                        {info.desc}
                      </div>
                    </div>
                  );
                })}
                {/* 5th card spanning 2 cols: Humidity & Conductivity with independent units */}
                <div className="col-span-2 rounded-xl bg-surface border border-hairline p-2.5 flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[11px] text-ink-secondary">
                      创面渗出液湿润度 / 电导率
                    </div>
                    <div
                      className={cn(
                        "text-[10px] font-medium mt-0.5",
                        latestValid?.humidityPct != null && latestValid?.conductivityMs != null
                          ? "text-emerald-700"
                          : "text-ink-secondary",
                      )}
                    >
                      {latestValid?.humidityPct != null && latestValid?.conductivityMs != null
                        ? "湿润平衡处于参考范围，继续保持边缘干燥"
                        : "暂无有效读数"}
                    </div>
                  </div>
                  <div className="text-right tabular-nums text-xs font-bold text-ink-primary shrink-0">
                    <div>
                      {formatMetricValue("humidity", latestValid?.humidityPct)}{" "}
                      <span className="text-[10px] font-normal text-ink-secondary">
                        {METRIC_REGISTRY.humidity.unit}
                      </span>
                    </div>
                    <div>
                      {formatMetricValue("conductivity", latestValid?.conductivityMs)}{" "}
                      <span className="text-[10px] font-normal text-ink-secondary">
                        {METRIC_REGISTRY.conductivity.unit}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </section>

            {/* TWO SEPARATE CARDS: Patch Usage (72h ref limit) vs Clinician Dressing Schedule */}
            <section className="grid grid-cols-2 gap-2.5">
              <div className="rounded-2xl bg-surface border border-hairline p-3 space-y-1.5">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-primary">
                  <Watch className="w-3.5 h-3.5 text-brand" />
                  <span>贴片佩戴时长</span>
                </div>
                <PatchLifecycleBadge snapshot={session} shelfLifeHours={patch?.shelfLifeHours} detailed />
                <div className="text-[10px] text-ink-secondary flex items-center gap-1 tabular-nums">
                  <BatteryCharging className="w-3 h-3 text-teal-clinical" />
                  <span>主控电量 {device?.batteryPct ?? "--"}%</span>
                </div>
              </div>

              <div className="rounded-2xl bg-surface border border-hairline p-3 space-y-1.5">
                <div className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-primary">
                  <CalendarClock className="w-3.5 h-3.5 text-teal-clinical" />
                  <span>医护换药安排</span>
                </div>
                <div className="text-sm font-bold text-brand tabular-nums">
                  {wound.nextDressingDueAt ? formatFullDateTime(wound.nextDressingDueAt) : "暂无安排"}
                </div>
                <div className="text-[10px] text-ink-secondary">
                  临床医嘱复诊（与贴片 72h 上限独立）
                </div>
              </div>
            </section>

            {/* Complete 7-State One-Click SOS Closed Loop */}
            <PatientSosFlow woundId={wound.id} patient={patient} />
          </>
        ) : null}

        {tab === "records" ? (
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-bold text-ink-primary">护理与症状时间轴</h3>
              <Button
                size="xs"
                variant="secondary"
                disabled={saving}
                onClick={() => {
                  setError("");
                  setShowSymptomForm((v) => !v);
                }}
              >
                <Plus className="w-3 h-3" />
                <span>自报症状</span>
              </Button>
            </div>

            {showSymptomForm ? (
              <form
                onSubmit={handleAddSymptom}
                onInput={() => setError("")}
                className="rounded-2xl bg-surface border border-brand/30 p-3 space-y-2 text-xs"
              >
                <input
                  type="text"
                  required
                  disabled={saving}
                  maxLength={128}
                  value={symptomTitle}
                  onChange={(e) => setSymptomTitle(e.target.value)}
                  placeholder="简要描述感受（如：今日轻度瘙痒/无渗液）"
                  className="w-full px-3 py-1.5 rounded-xl bg-subtle border border-hairline"
                />
                <textarea
                  rows={2}
                  disabled={saving}
                  value={symptomDetail}
                  onChange={(e) => setSymptomDetail(e.target.value)}
                  placeholder="补充说明（选填）..."
                  className="w-full px-3 py-1.5 rounded-xl bg-subtle border border-hairline"
                />
                {error && <p role="alert" className="text-red-700">{error}</p>}
                <div className="flex justify-end gap-1.5">
                  <Button
                    type="button"
                    size="xs"
                    variant="outline"
                    disabled={saving}
                    onClick={() => setShowSymptomForm(false)}
                  >
                    取消
                  </Button>
                  <Button type="submit" size="xs" disabled={saving}>
                    {saving ? "正在提交…" : "提交给主管医护"}
                  </Button>
                </div>
              </form>
            ) : null}

            <div className="space-y-2">
              {careEvents.map((ev) => (
                <div
                  key={ev.id}
                  className="rounded-2xl bg-surface border border-hairline p-3 text-xs space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="px-2 py-0.5 rounded-full bg-brand-soft text-brand text-[10px] font-semibold">
                      {CARE_EVENT_LABELS[ev.eventType]}
                    </span>
                    <span className="text-[10px] text-ink-secondary tabular-nums">
                      {formatFullDateTime(ev.occurredAt)}
                    </span>
                  </div>
                  <div className="font-semibold text-ink-primary">{ev.title}</div>
                  <p className="text-[11px] text-ink-secondary leading-relaxed">
                    {ev.detail}
                  </p>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        {tab === "assistant" ? (
          <div className="flex flex-col h-full space-y-3">
            <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-3 py-2 text-[11px] text-emerald-900 flex items-center gap-2">
              <ShieldCheck className="w-4 h-4 text-emerald-600 shrink-0" />
              <span>护理建议仅供参考，不能替代医生诊断或处方。</span>
            </div>
            {aiHistoryError ? (
              <p role="alert" className="text-[11px] text-amber-800">
                历史对话加载失败，已为您开启新对话。
              </p>
            ) : null}
            {aiNotice ? (
              <p role="alert" className="text-[11px] text-amber-800">{aiNotice}</p>
            ) : null}

            <div className="space-y-2.5 flex-1">
              {aiMessages.filter((msg) => msg.woundId === wound.id).map((msg) => (
                <div
                  key={msg.id}
                  className={cn(
                    "flex",
                    msg.role === "user" ? "justify-end" : "justify-start",
                  )}
                >
                  <div
                    className={cn(
                      "max-w-[90%] rounded-2xl px-3.5 py-2.5 text-xs",
                      msg.role === "user"
                        ? "bg-brand text-white rounded-tr-sm"
                        : "bg-surface border border-hairline text-ink-primary rounded-tl-sm shadow-sm",
                    )}
                  >
                    {msg.role === "assistant" && (
                      <div className="mb-1 text-[11px] text-ink-secondary">
                        {msg.patientName} · {msg.woundCode}
                      </div>
                    )}
                    {msg.role === "user" ? (
                      msg.content
                    ) : msg.content ? (
                      <SafeMarkdown content={msg.content} />
                    ) : (
                      <span className="text-ink-secondary">正在核验护理建议…</span>
                    )}
                  </div>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap gap-1.5">
              {PATIENT_QUICK_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  disabled={aiBusy}
                  onClick={() => void askPatientAi(q)}
                  className="px-2.5 py-1 rounded-full bg-surface border border-hairline text-[11px] text-ink-primary hover:border-brand"
                >
                  {q}
                </button>
              ))}
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                void askPatientAi(aiInput);
              }}
              className="flex gap-1.5"
            >
              <input
                type="text"
                value={aiInput}
                onChange={(e) => setAiInput(e.target.value)}
                placeholder="输入居家护理问题..."
                className="flex-1 px-3 py-2 rounded-xl bg-surface border border-hairline text-xs focus:outline-none focus:border-brand"
              />
              <Button size="sm" type="submit" disabled={aiBusy || !aiInput.trim()}>
                <Send className="w-3.5 h-3.5" />
              </Button>
            </form>
          </div>
        ) : null}
      </div>

      {/* Bottom 3-Tab Navigation */}
      <nav className="h-14 bg-surface border-t border-hairline grid grid-cols-3 shrink-0">
        {(
          [
            { key: "overview" as const, label: "健康概览", icon: HeartPulse },
            { key: "records" as const, label: "护理记录", icon: ClipboardList },
            { key: "assistant" as const, label: "AI 助手", icon: MessageCircleHeart },
          ] as const
        ).map((item) => {
          const Icon = item.icon;
          const active = tab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => setTab(item.key)}
              className={cn(
                "flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors",
                active ? "text-brand" : "text-ink-secondary",
              )}
            >
              <Icon className="w-4 h-4" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>
    </div>
  );

  // DOCTOR previews inside centered 390x844 phone bezel; PATIENT gets full-screen responsive shell
  if (!isDoctorPreview) {
    return (
      <div className="min-h-screen bg-[#F6FAF8] flex justify-center">
        <div className="w-full max-w-md min-h-screen bg-[#F6FAF8] shadow-clinical flex flex-col">
          {phoneBody}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-ink-primary tracking-tight flex items-center gap-2">
            <Smartphone className="w-5 h-5 text-brand" />
            <span>患者移动端预览</span>
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            此处提交的求助会发送至医护分诊队列。
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={() => setAlertSheetOpen(true)}>
          打开医护分诊队列
        </Button>
      </div>

      <div className="flex justify-center py-2">
        {/* Sleek 390x844 Phone Simulation Frame */}
        <div className="w-[390px] h-[844px] rounded-[44px] bg-[#0F2922] p-3 shadow-2xl border-4 border-[#1D3E35] relative flex flex-col">
          {/* Dynamic Island Notch */}
          <div className="w-28 h-5 bg-[#0F2922] rounded-full mx-auto absolute top-4 left-1/2 -translate-x-1/2 z-20" />
          <div className="flex-1 rounded-[34px] overflow-hidden bg-[#F6FAF8] pt-4 flex flex-col">
            {phoneBody}
          </div>
        </div>
      </div>
    </div>
  );
}
