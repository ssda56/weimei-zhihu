/** Alerts, patient SOS, wound measurements, care events, and AI reports slice. */

import {
  createCareEventApi,
  createMeasurementApi,
  triggerSosApi,
  updateAlertStatusApi,
  USE_MOCK_DATA,
} from "@/api/service";
import type { AlertRecord, CareEvent } from "@/api/types";
import { useAuthStore } from "@/stores/authStore";
import { isValidAlertRecord, updateAlertInList, upsertAlert } from "@/stores/telemetryReducers";
import type {
  TelemetryGet,
  TelemetryRuntimeContext,
  TelemetrySet,
  TelemetryState,
} from "@/stores/telemetryTypes";

type ClinicalSlice = Pick<
  TelemetryState,
  | "acknowledgeAlert"
  | "resolveAlert"
  | "submitPatientSos"
  | "addWoundMeasurement"
  | "addCareEvent"
  | "addAiReport"
  | "removeAiReport"
>;

async function changeAlertStatus(
  alertId: number,
  status: "ACKNOWLEDGED" | "RESOLVED",
  set: TelemetrySet,
  get: TelemetryGet,
  ctx: TelemetryRuntimeContext,
): Promise<void> {
  const { alerts, pendingAlerts } = get();
  const current = alerts.find((a) => a.id === alertId);
  const user = useAuthStore.getState().user;
  if (
    !current ||
    !isValidAlertRecord(current) ||
    current.status === "RESOLVED" ||
    pendingAlerts[alertId] ||
    user?.role !== "DOCTOR"
  ) {
    throw new Error("当前无法处理此告警");
  }

  const version = ctx.getLoadVersion();
  set({ pendingAlerts: { ...pendingAlerts, [alertId]: status } });
  try {
    const updated = USE_MOCK_DATA
      ? {
          ...current,
          status,
          acknowledgedByUserId: current.acknowledgedByUserId ?? user.userId,
          acknowledgedByName: current.acknowledgedByName ?? user.fullName,
          acknowledgedAt: current.acknowledgedAt ?? new Date().toISOString(),
          resolvedAt: status === "RESOLVED" ? new Date().toISOString() : null,
        }
      : await updateAlertStatusApi(alertId, status);
    if (updated.id !== alertId || updated.woundId !== current.woundId || updated.status !== status) {
      throw new Error("告警状态未确认");
    }
    if (version !== ctx.getLoadVersion()) return;
    set((state) => ({ alerts: updateAlertInList(state.alerts, updated) }));
  } finally {
    if (version === ctx.getLoadVersion()) {
      const pending = { ...get().pendingAlerts };
      delete pending[alertId];
      set({ pendingAlerts: pending });
    }
  }
}

async function submitMockSos(
  params: { woundId: number; symptomTags: string[]; note?: string },
  set: TelemetrySet,
  get: TelemetryGet,
  ctx: TelemetryRuntimeContext,
): Promise<AlertRecord> {
  await new Promise((r) => setTimeout(r, 650));
  const state = get();
  const wound = state.wounds.find((w) => w.id === params.woundId) ?? state.wounds[3];
  const patient = state.patients.find((p) => p.id === wound.patientId);
  const session = state.sessions.find((s) => s.woundId === wound.id && s.status === "ACTIVE");
  const nowIso = new Date().toISOString();
  const alert: AlertRecord = {
    id: ctx.nextId("alert"),
    woundId: wound.id,
    patientName: patient?.name ?? "患者",
    patientCode: patient?.patientCode ?? wound.woundCode,
    woundSite: wound.woundSite,
    sessionId: session?.id ?? 504,
    readingId: null,
    alertType: "SOS",
    severity: "CRITICAL",
    metricName: "sos",
    metricValue: params.symptomTags.length > 0 ? params.symptomTags.join(" / ") : "紧急人工呼叫",
    thresholdDesc: "患者移动端一键 SOS 紧急呼救",
    title: `患者 ${patient?.name ?? ""} 发起紧急 SOS 求助`,
    recommendation:
      params.note?.trim() ||
      `主诉症状：${params.symptomTags.join("、") || "创面突发不适"}。请立即电话回访并评估来院处置。`,
    status: "OPEN",
    symptomTags: params.symptomTags,
    acknowledgedByUserId: null,
    acknowledgedByName: null,
    acknowledgedAt: null,
    createdAt: nowIso,
    resolvedAt: null,
  };
  const sosEvent: CareEvent = {
    id: ctx.nextId("careEvent"),
    woundId: wound.id,
    sessionId: session?.id ?? null,
    operatorName: patient?.name ?? "患者本人",
    operatorRole: "PATIENT",
    eventType: "SOS_RESPONSE",
    title: "患者发起一键 SOS 紧急求助",
    detail: `症状标签：${params.symptomTags.join("、") || "无附带标签"}${params.note ? `；补充说明：${params.note}` : ""}`,
    occurredAt: nowIso,
  };
  set({
    alerts: [alert, ...state.alerts],
    careEventsByWound: {
      ...state.careEventsByWound,
      [wound.id]: [sosEvent, ...(state.careEventsByWound[wound.id] ?? [])],
    },
  });
  return alert;
}

export function createClinicalSlice(
  set: TelemetrySet,
  get: TelemetryGet,
  ctx: TelemetryRuntimeContext,
): ClinicalSlice {
  return {
    acknowledgeAlert: (alertId) => changeAlertStatus(alertId, "ACKNOWLEDGED", set, get, ctx),
    resolveAlert: (alertId) => changeAlertStatus(alertId, "RESOLVED", set, get, ctx),

    submitPatientSos: async ({ woundId, symptomTags, note }) => {
      if (!USE_MOCK_DATA) {
        const alert = await triggerSosApi(woundId, symptomTags, note);
        if (!alert.id || alert.woundId !== woundId || alert.alertType !== "SOS") {
          throw new Error("求助回执不匹配");
        }
        set((state) => ({ alerts: upsertAlert(state.alerts, alert) }));
        return alert;
      }
      return submitMockSos({ woundId, symptomTags, note }, set, get, ctx);
    },

    addWoundMeasurement: async (woundId, entry) => {
      // Only confirmed measurements belong on the clinical timeline.
      const item = USE_MOCK_DATA
        ? { ...entry, id: ctx.nextId("measurement"), woundId }
        : await createMeasurementApi(woundId, entry);
      if (!item.id || item.woundId !== woundId) throw new Error("无法确认测量记录归属");
      set((state) => ({
        measurementsByWound: {
          ...state.measurementsByWound,
          [woundId]: [...(state.measurementsByWound[woundId] ?? []), item],
        },
      }));
    },

    addCareEvent: async (woundId, entry) => {
      const item = USE_MOCK_DATA
        ? {
            ...entry,
            id: ctx.nextId("careEvent"),
            woundId,
            sessionId:
              get().sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE")?.id ??
              null,
            occurredAt: new Date().toISOString(),
          }
        : await createCareEventApi(woundId, entry);
      if (!item.id || item.woundId !== woundId) throw new Error("无法确认护理记录归属");
      set((state) => ({
        careEventsByWound: {
          ...state.careEventsByWound,
          [woundId]: [item, ...(state.careEventsByWound[woundId] ?? [])],
        },
      }));
    },

    addAiReport: (woundId, report) => {
      set((state) => {
        const existing = state.aiReportsByWound[woundId] ?? [];
        const next = existing.some((item) => item.id === report.id)
          ? existing.map((item) => (item.id === report.id ? report : item))
          : [report, ...existing];
        return {
          aiReportsByWound: {
            ...state.aiReportsByWound,
            [woundId]: next,
          },
        };
      });
    },

    removeAiReport: (woundId, reportId) => {
      set((state) => {
        const existing = state.aiReportsByWound[woundId];
        if (!existing) return state;
        return {
          aiReportsByWound: {
            ...state.aiReportsByWound,
            [woundId]: existing.filter((item) => item.id !== reportId),
          },
        };
      });
    },
  };
}
