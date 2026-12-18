import { useEffect, useState } from "react";
import {
  AlertOctagon,
  CheckCircle2,
  Clock,
  Loader2,
  PhoneCall,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import type { PatientRecord } from "@/api/types";
import { Button, Switch } from "@/components/ui/Primitives";
import { formatFullDateTime } from "@/lib/formatters";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

type SosPhase =
  | "IDLE"
  | "CONFIRMING"
  | "SUBMITTING"
  | "SUBMITTED"
  | "WAITING_ACK"
  | "ACKNOWLEDGED"
  | "FAILED";

const SYMPTOM_TAGS = [
  "创面明显跳痛",
  "渗液浸出增多",
  "周围发红发热",
  "贴片边缘翘起",
  "体温升高/寒战",
];

export function PatientSosFlow({
  woundId,
  patient,
}: {
  woundId: number;
  patient: PatientRecord | undefined;
}) {
  const user = useAuthStore((s) => s.user);
  const alerts = useTelemetryStore((s) => s.alerts);
  const submitPatientSos = useTelemetryStore((s) => s.submitPatientSos);
  const acknowledgeAlert = useTelemetryStore((s) => s.acknowledgeAlert);

  const [phase, setPhase] = useState<SosPhase>("IDLE");
  const [selectedTags, setSelectedTags] = useState<string[]>(["创面明显跳痛"]);
  const [note, setNote] = useState("");
  const [simulateFailure, setSimulateFailure] = useState(false);
  const [activeAlertId, setActiveAlertId] = useState<number | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);

  const liveAlert = alerts.find((a) => a.id === activeAlertId);

  // Sync automatically when clinician clicks ACKNOWLEDGED in Triage Queue
  useEffect(() => {
    if (
      liveAlert &&
      (liveAlert.status === "ACKNOWLEDGED" || liveAlert.status === "RESOLVED") &&
      (phase === "SUBMITTED" || phase === "WAITING_ACK")
    ) {
      setPhase("ACKNOWLEDGED");
    }
  }, [liveAlert, phase]);

  // Brief transition from SUBMITTED -> WAITING_ACK + live elapsed timer
  useEffect(() => {
    if (phase === "SUBMITTED") {
      const t = window.setTimeout(() => setPhase("WAITING_ACK"), 1100);
      return () => window.clearTimeout(t);
    }
    if (phase === "WAITING_ACK") {
      const id = window.setInterval(() => setElapsedSec((s) => s + 1), 1000);
      return () => window.clearInterval(id);
    }
    return undefined;
  }, [phase]);

  const toggleTag = (tag: string) => {
    setSelectedTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag],
    );
  };

  const handleSubmit = async (retryForceSuccess = false) => {
    setPhase("SUBMITTING");
    setErrorMsg(null);
    setElapsedSec(0);
    try {
      const created = await submitPatientSos({
        woundId,
        symptomTags: selectedTags,
        note,
        simulateFailure: retryForceSuccess ? false : simulateFailure,
      });
      setActiveAlertId(created.id);
      setPhase("SUBMITTED");
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "网络异常，SOS 提交失败。",
      );
      setPhase("FAILED");
    }
  };

  const resetFlow = () => {
    setPhase("IDLE");
    setActiveAlertId(null);
    setErrorMsg(null);
    setElapsedSec(0);
    setNote("");
  };

  const formatTimer = (sec: number) => {
    const mm = String(Math.floor(sec / 60)).padStart(2, "0");
    const ss = String(sec % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  };

  return (
    <div className="space-y-2.5">
      {/* Phase 1: IDLE */}
      {phase === "IDLE" ? (
        <button
          type="button"
          onClick={() => setPhase("CONFIRMING")}
          className="w-full py-3.5 px-4 rounded-2xl bg-red-600 hover:bg-red-700 text-white font-semibold text-sm shadow-md flex items-center justify-center gap-2 transition-colors"
        >
          <PhoneCall className="w-4 h-4" />
          <span>一键 SOS 紧急求助值班医护</span>
        </button>
      ) : null}

      {/* Phase 2: Secondary Confirmation with Symptom Tags */}
      {phase === "CONFIRMING" ? (
        <div className="rounded-2xl bg-red-50/80 border border-red-200 p-3.5 space-y-3">
          <div className="flex items-start gap-2">
            <AlertOctagon className="w-4 h-4 text-red-600 shrink-0 mt-0.5" />
            <div>
              <div className="text-xs font-bold text-red-900">
                二次确认：即将向主管医护推送紧急求助
              </div>
              <p className="text-[11px] text-red-800/90 mt-0.5">
                可选附带当前症状标签，帮助值班医护第一时间判断处置：
              </p>
            </div>
          </div>

          <div className="flex flex-wrap gap-1.5">
            {SYMPTOM_TAGS.map((tag) => {
              const active = selectedTags.includes(tag);
              return (
                <button
                  key={tag}
                  type="button"
                  onClick={() => toggleTag(tag)}
                  className={cn(
                    "px-2.5 py-1 rounded-full text-[11px] font-medium border transition-colors",
                    active
                      ? "bg-red-600 text-white border-red-600"
                      : "bg-white text-ink-primary border-red-200 hover:border-red-400",
                  )}
                >
                  {tag}
                </button>
              );
            })}
          </div>

          <input
            type="text"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="可选补充说明（如疼痛持续时间）..."
            className="w-full px-3 py-1.5 rounded-xl bg-white border border-red-200 text-xs focus:outline-none focus:border-red-500"
          />

          <div className="flex items-center justify-between bg-white/80 rounded-xl px-2.5 py-1.5 border border-red-100">
            <Switch
              checked={simulateFailure}
              onCheckedChange={setSimulateFailure}
              label="演示弱网发送失败分支"
            />
          </div>

          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              className="flex-1"
              onClick={() => setPhase("IDLE")}
            >
              取消
            </Button>
            <Button
              size="sm"
              variant="danger"
              className="flex-1"
              onClick={() => void handleSubmit(false)}
            >
              确认发送 SOS
            </Button>
          </div>
        </div>
      ) : null}

      {/* Phase 3: SUBMITTING */}
      {phase === "SUBMITTING" ? (
        <div className="rounded-2xl bg-red-50 border border-red-200 p-4 flex items-center justify-center gap-2.5 text-xs font-semibold text-red-800">
          <Loader2 className="w-4 h-4 animate-spin text-red-600" />
          <span>正在提交 SOS 紧急工单（按钮已锁定防重复）...</span>
        </div>
      ) : null}

      {/* Phase 4 & 5: SUBMITTED -> WAITING_ACK */}
      {phase === "SUBMITTED" || phase === "WAITING_ACK" ? (
        <div className="rounded-2xl bg-amber-50 border border-amber-300 p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold text-amber-900">
              <Clock className="w-4 h-4 text-amber-600" />
              {phase === "SUBMITTED" ? "已提交至科室值班站" : "等待医护确认（实时监听中）"}
            </span>
            <span className="font-mono text-xs font-bold text-amber-800 tabular-nums">
              {formatTimer(elapsedSec)}
            </span>
          </div>
          <div className="text-[11px] text-amber-900/90 space-y-0.5 tabular-nums">
            <div>
              工单编号：#{activeAlertId} · 提交时间：
              {liveAlert ? formatFullDateTime(liveAlert.createdAt) : "刚刚"}
            </div>
            <div>症状标签：{selectedTags.join("、") || "紧急呼叫"}</div>
          </div>
          <div className="flex items-center justify-between gap-2 pt-1 border-t border-amber-200/80">
            <span className="text-[10px] text-amber-800">
              医护在分诊队列点击「确认」后此处立即变绿
            </span>
            {user?.role === "DOCTOR" && activeAlertId ? (
              <button
                type="button"
                onClick={() =>
                  acknowledgeAlert(
                    activeAlertId,
                    user.userId,
                    user.fullName,
                  )
                }
                className="px-2 py-1 rounded-lg bg-emerald-600 text-white text-[10px] font-semibold hover:bg-emerald-700 shrink-0"
              >
                演示医护立即确认
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* Phase 6: ACKNOWLEDGED (Green confirmation receipt with Doctor name & timestamp) */}
      {phase === "ACKNOWLEDGED" ? (
        <div className="rounded-2xl bg-emerald-50 border border-emerald-300 p-3.5 space-y-2">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-bold text-emerald-900">
              <CheckCircle2 className="w-4 h-4 text-emerald-600" />
              医护已确认您的 SOS 求助
            </span>
            <button
              type="button"
              onClick={resetFlow}
              className="text-[11px] text-emerald-700 hover:underline"
            >
              完成
            </button>
          </div>
          <div className="rounded-xl bg-white/80 border border-emerald-200 p-2.5 text-[11px] text-emerald-950 space-y-1 tabular-nums">
            <div>
              确认医护：
              <span className="font-semibold">
                {liveAlert?.acknowledgedByName ?? "林舒言 副主任医师"}
              </span>
            </div>
            <div>
              确认时间：
              <span className="font-mono">
                {liveAlert?.acknowledgedAt
                  ? formatFullDateTime(liveAlert.acknowledgedAt)
                  : formatFullDateTime(new Date().toISOString())}
              </span>
            </div>
            <p className="text-emerald-800">
              值班医护已收到您的症状反馈，即将通过电话与您联系，请保持手机畅通并静卧观察。
            </p>
          </div>
        </div>
      ) : null}

      {/* Phase 7: FAILED -> One-click Retry + Offline Emergency Contacts & 120 Guidance */}
      {phase === "FAILED" ? (
        <div className="rounded-2xl bg-red-50 border-2 border-red-300 p-3.5 space-y-2.5">
          <div className="flex items-start gap-2">
            <ShieldAlert className="w-4 h-4 text-red-600 shrink-0 mt-0.5" />
            <div>
              <div className="text-xs font-bold text-red-900">SOS 发送失败</div>
              <p className="text-[11px] text-red-800 mt-0.5">{errorMsg}</p>
            </div>
          </div>

          <div className="rounded-xl bg-white border border-red-200 p-2.5 text-[11px] space-y-1 text-ink-primary">
            <div className="font-semibold text-red-800">离线应急联系兜底指引</div>
            <div className="tabular-nums">
              • 科室 24h 值班电话：
              <span className="font-semibold">
                {patient?.departmentPhone ?? "021-64041990 转 312"}
              </span>
            </div>
            <div className="tabular-nums">
              • 紧急联系人：
              <span className="font-semibold">
                {patient?.emergencyContact ?? "家属联系电话"}
              </span>
            </div>
            <div className="text-red-700 font-semibold">
              • 如伴高热、大量出血或意识模糊，请立即拨打 120 急救！
            </div>
          </div>

          <div className="flex gap-2">
            <Button
              size="sm"
              variant="danger"
              className="flex-1"
              onClick={() => void handleSubmit(true)}
            >
              <RefreshCw className="w-3.5 h-3.5" />
              <span>一键重试发送</span>
            </Button>
            <Button size="sm" variant="outline" onClick={resetFlow}>
              返回
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
