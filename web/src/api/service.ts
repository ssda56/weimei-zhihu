import { PUBMED_IMPORT_ITEM_STATUS_LABELS } from "@/api/types";
import { apiFetch } from "@/api/client";
import {
  mapAiReport,
  mapAiText,
  mapAiSession,
  mapPipelineSteps,
  mapAlert,
  mapAuthUser,
  mapBackendChart,
  mapCareEvent,
  mapDevice,
  mapEvidenceToCitation,
  mapEvidenceToRagHit,
  mapKnowledgeDoc,
  mapBatchSession,
  mapPubMedHit,
  mapPubMedFulltext,
  mapMeasurement,
  mapPatch,
  mapPatchSnapshot,
  mapPatientsPayload,
  mapReading,
  mapSession,
  mapVerification,
} from "@/api/mappers";
import { buildAiDemoPayload, MOCK_RAG_SEARCH_HITS } from "@/api/mockData";
import type {
  AiChartSpec,
  AiPipelineStep,
  AiSessionRecord,
  AiStreamDoneMeta,
  AiReport,
  AlertRecord,
  CareEvent,
  CareEventType,
  DemoLifecycleOverview,
  DemoPatchLifecycleItem,
  DemoAiReadiness,
  DemoScenarioMode,
  DeviceRecord,
  KineticsAssessment,
  KnowledgeDocument,
  KnowledgeDocumentPage,
  BatchSubmission,
  BatchItemPatch,
  BatchImportSessionDetail,
  PubMedImportJob,
  PubMedImportRequestItem,
  PubMedImportItemProgress,
  PubMedQueryTranslation,
  PubMedTranslationFallbackReason,
  PubMedSearchParams,
  PubMedSearchResult,
  PubMedSearchItem,
  PubMedImportMode,
  PubMedVerifyStrategy,
  DocumentLifecycleResult,
  BatchDeleteResult,
  UploadKnowledgeResult,
  LiteratureCitation,
  MonitoringSession,
  PatchRecord,
  PatientRecord,
  RagSearchResult,
  RagTranslationSource,
  SensorReading,
  SimulatorScenario,
  VerificationResult,
  VerificationStatus,
  WoundMeasurement,
  WoundRecord,
} from "@/api/types";
import { useAuthStore, type AuthUser, type UserRole } from "@/stores/authStore";

/**
 * Global toggle: `false` routes all auth, telemetry, RAG & AI traffic to live FastAPI backend.
 */
export const USE_MOCK_DATA = false;

export const DEMO_ACCOUNTS: Record<
  UserRole,
  { username: string; password: string; user: AuthUser }
> = {
  DOCTOR: {
    username: "dr.lin",
    password: "WeimeiDoctor#2026",
    user: {
      userId: 1,
      username: "dr.lin",
      fullName: "林舒言 副主任医师",
      role: "DOCTOR",
      linkedPatientId: null,
    },
  },
  PATIENT: {
    username: "patient.li",
    password: "WeimeiPatient#2026",
    user: {
      userId: 2,
      username: "patient.li",
      fullName: "李婉清",
      role: "PATIENT",
      linkedPatientId: 4,
    },
  },
};

function currentToken(): string | null {
  return useAuthStore.getState().token;
}

export async function loginApi(
  username: string,
  password: string,
): Promise<{ token: string; user: AuthUser }> {
  if (!USE_MOCK_DATA) {
    const raw = await apiFetch<{ token: string; access_token?: string; user: Record<string, unknown> }>(
      "/auth/login",
      {
        method: "POST",
        body: JSON.stringify({ username: username.trim(), password }),
      },
    );
    return {
      token: raw.token || raw.access_token || "",
      user: mapAuthUser(raw.user),
    };
  }
  await new Promise((r) => setTimeout(r, 320));
  if (username.trim().toLowerCase().includes("patient") || username === "李婉清") {
    return { token: "mock-jwt-patient-weimei-2026", user: DEMO_ACCOUNTS.PATIENT.user };
  }
  return { token: "mock-jwt-doctor-weimei-2026", user: DEMO_ACCOUNTS.DOCTOR.user };
}

export async function registerApi(payload: {
  username: string;
  password: string;
  fullName: string;
  role: UserRole;
}): Promise<{ token: string; user: AuthUser }> {
  const raw = await apiFetch<{ token: string; access_token?: string; user: Record<string, unknown> }>(
    "/auth/register",
    {
      method: "POST",
      body: JSON.stringify({
        username: payload.username.trim(),
        password: payload.password,
        full_name: payload.fullName.trim(),
        role: payload.role,
      }),
    },
  );
  return {
    token: raw.token || raw.access_token || "",
    user: mapAuthUser(raw.user),
  };
}

export interface BootstrapBundle {
  patients: PatientRecord[];
  wounds: WoundRecord[];
  devices: DeviceRecord[];
  patches: PatchRecord[];
  sessions: MonitoringSession[];
  readingsByWound: Record<number, SensorReading[]>;
  kineticsByWound: Record<number, KineticsAssessment[]>;
  readingsBySession: Record<number, SensorReading[]>;
  kineticsBySession: Record<number, KineticsAssessment[]>;
  /** False when the backend has no GET /wounds/{id}/sessions yet (active session only). */
  sessionHistoryAvailable: boolean;
  measurementsByWound: Record<number, WoundMeasurement[]>;
  careEventsByWound: Record<number, CareEvent[]>;
  aiReportsByWound: Record<number, AiReport[]>;
  alerts: AlertRecord[];
}

const demoPath = "/demo/patch-lifecycle";

/** Present-only keys: a field the caller leaves out is never sent. */
const defined = (o: Record<string, unknown>) =>
  Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined));
const optBool = (v: unknown) => (typeof v === "boolean" ? v : undefined);
const optNum = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : undefined);
/** Absent -> undefined, explicit null -> null, string -> string. */
const optText = (v: unknown) => (typeof v === "string" ? v : v === null ? null : undefined);

function mapDemoAiReadiness(v: unknown): DemoAiReadiness | undefined {
  if (!v || typeof v !== "object") return undefined;
  const r = v as Record<string, unknown>;
  const status = r.status;
  // An unknown status is never shown as a readiness state.
  if (status !== "READY" && status !== "PARTIAL" && status !== "INSUFFICIENT") return undefined;
  // Every displayed number, flag and list must come from the backend: an incomplete payload is
  // omitted instead of being shown as real zeros, "none" or "unavailable".
  const num = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? x : NaN);
  const list = (x: unknown) =>
    Array.isArray(x) && x.every((s) => typeof s === "string") ? (x as string[]) : null;
  const recent = num(r.recent_24h_valid_count);
  const requiredRecent = num(r.required_24h_valid_count);
  const measurements = num(r.measurement_count);
  const requiredMeasurements = num(r.required_measurement_count);
  const span = num(r.measurement_span_hours);
  const requiredSpan = num(r.required_measurement_span_hours);
  const missingItems = list(r.missing_items);
  const supportedTasks = list(r.supported_tasks);
  const limitedTasks = list(r.limited_tasks);
  if (
    typeof r.label !== "string" ||
    typeof r.kinetics_available !== "boolean" ||
    typeof r.forecast_eligible !== "boolean" ||
    typeof r.forecast_status !== "string" ||
    [recent, requiredRecent, measurements, requiredMeasurements, span, requiredSpan].some((n) =>
      Number.isNaN(n),
    ) ||
    !missingItems ||
    !supportedTasks ||
    !limitedTasks
  )
    return undefined;
  return {
    status,
    label: r.label,
    recent24hValidCount: recent,
    required24hValidCount: requiredRecent,
    latestValidReadingAt: optText(r.latest_valid_reading_at),
    measurementCount: measurements,
    requiredMeasurementCount: requiredMeasurements,
    measurementSpanHours: span,
    requiredMeasurementSpanHours: requiredSpan,
    kineticsAvailable: r.kinetics_available,
    forecastEligible: r.forecast_eligible,
    forecastStatus: r.forecast_status,
    missingItems,
    supportedTasks,
    limitedTasks,
  };
}

async function demoRequest(
  path: string,
  method = "GET",
  payload?: object,
): Promise<DemoLifecycleOverview> {
  if (useAuthStore.getState().user?.role !== "DOCTOR") {
    throw new Error("仅医护账号可管理演示数据。");
  }
  const raw = await apiFetch<
    Record<string, unknown> & {
      global_auto_rotate_enabled: boolean;
      server_time: string;
      items: Record<string, unknown>[];
    }
  >(demoPath + path, {
    token: currentToken(),
    method,
    body: payload && JSON.stringify(payload),
    signal: AbortSignal.timeout(30000),
  });
  return mapDemoOverview(raw);
}

/** Validate and map the demo overview; Phase 21 fields stay undefined when absent. */
export function mapDemoOverview(raw: Record<string, unknown>): DemoLifecycleOverview {
  if (
    typeof raw.global_auto_rotate_enabled !== "boolean" ||
    typeof raw.server_time !== "string" ||
    !raw.server_time ||
    !Array.isArray(raw.items)
  )
    throw new Error("演示数据不完整。");
  return {
    globalAutoRotateEnabled: raw.global_auto_rotate_enabled,
    serverTime: raw.server_time,
    globalAutoTelemetryEnabled: optBool(raw.global_auto_telemetry_enabled),
    telemetryIntervalMinutes: optNum(raw.telemetry_interval_minutes),
    monitorRunning: optBool(raw.monitor_running),
    monitorLastError: optText(raw.monitor_last_error),
    items: raw.items.map((item): DemoPatchLifecycleItem => {
      if (
        !Number.isInteger(item.wound_id) ||
        item.is_simulated === false ||
        typeof item.auto_rotate_enabled !== "boolean" ||
        !Number.isFinite(item.remaining_seconds)
      )
        throw new Error("模拟贴片资料不完整。");
      return {
        ...mapPatchSnapshot({
          ...item,
          server_time: raw.server_time,
          is_simulated: true,
          patch_lifecycle_status: item.lifecycle_status ?? item.patch_lifecycle_status,
        }),
        patientId: Number(item.patient_id),
        patientCode: String(item.patient_code ?? ""),
        patientName: String(item.patient_name ?? "姓名未登记"),
        woundId: Number(item.wound_id),
        woundCode: String(item.wound_code ?? ""),
        woundType: item.wound_type as DemoPatchLifecycleItem["woundType"],
        sessionId: Number(item.session_id),
        patchId: Number(item.patch_id),
        deviceId: Number(item.device_id),
        deviceUid: String(item.device_uid ?? "未登记"),
        autoRotateEnabled: item.auto_rotate_enabled,
        holdExpired: item.hold_expired === true,
        nextAutoRotateAt: item.next_auto_rotate_at ? String(item.next_auto_rotate_at) : null,
        rotationCount: Number(item.rotation_count),
        lastRotatedAt: item.last_rotated_at ? String(item.last_rotated_at) : null,
        defaultUsedHours: Number(item.default_used_hours),
        defaultScenario: String(item.default_scenario ?? ""),
        autoTelemetryEnabled: optBool(item.auto_telemetry_enabled),
        highFreqStreaming: optBool(item.high_freq_streaming),
        lastSampledAt: optText(item.last_sampled_at),
        nextSampleAt: optText(item.next_sample_at),
        lastSampleError: optText(item.last_sample_error),
        demoScenarioMode:
          item.demo_scenario_mode === "STANDARD" || item.demo_scenario_mode === "INSUFFICIENT_DEMO"
            ? item.demo_scenario_mode
            : undefined,
        aiReadiness: mapDemoAiReadiness(item.ai_readiness),
      };
    }),
  };
}

export const fetchDemoPatchLifecycleApi = () => demoRequest("");
/** A plain boolean keeps the original single-switch behaviour. */
export const updateDemoLifecycleSettingsApi = (
  settings:
    | boolean
    | {
        globalAutoRotateEnabled?: boolean;
        globalAutoTelemetryEnabled?: boolean;
        telemetryIntervalMinutes?: number;
      },
) =>
  demoRequest(
    "/settings",
    "PATCH",
    typeof settings === "boolean"
      ? { global_auto_rotate_enabled: settings }
      : defined({
          global_auto_rotate_enabled: settings.globalAutoRotateEnabled,
          global_auto_telemetry_enabled: settings.globalAutoTelemetryEnabled,
          telemetry_interval_minutes: settings.telemetryIntervalMinutes,
        }),
  );
export const updateDemoPatientSettingsApi = (
  id: number,
  settings: { autoRotateEnabled?: boolean; autoTelemetryEnabled?: boolean },
) =>
  demoRequest(
    "/patients/" + id,
    "PATCH",
    defined({
      auto_rotate_enabled: settings.autoRotateEnabled,
      auto_telemetry_enabled: settings.autoTelemetryEnabled,
    }),
  );
export const updateDemoPatientAutoRotateApi = (id: number, enabled: boolean) =>
  updateDemoPatientSettingsApi(id, { autoRotateEnabled: enabled });
/** Initialise one simulated patient (or all of them with null) into a demo scenario. */
export const initializeDemoScenarioApi = (woundId: number | null, mode?: DemoScenarioMode) =>
  demoRequest("/initialize-demo", "POST", defined({ wound_id: woundId, mode }));
export const rotateDemoPatchApi = (id: number) =>
  demoRequest("/patients/" + id + "/rotate", "POST");
export const setDemoPatchProgressApi = (
  id: number,
  usedHours: number,
  holdExpired = usedHours === 72,
) =>
  demoRequest("/patients/" + id + "/progress", "POST", {
    used_hours: usedHours,
    hold_expired: holdExpired,
  });
export const resetDemoScenarioApi = (id: number | null = null) =>
  demoRequest("/reset", "POST", { wound_id: id });

export async function fetchActivePatchSessionsApi() {
  const token = currentToken();
  const [sessions, patches] = await Promise.all([
    apiFetch<Record<string, unknown>[]>("/patients", {
      token,
      signal: AbortSignal.timeout(30000),
    }).then((rows) => mapPatientsPayload(rows).sessions),
    apiFetch<Record<string, unknown>[]>("/patches", { token, signal: AbortSignal.timeout(30000) }),
  ]);
  return { sessions, patches: patches.map(mapPatch) };
}

export interface SessionTelemetry {
  readings: SensorReading[];
  kinetics: KineticsAssessment[];
}

function mapSessionTelemetry(
  rows: Record<string, unknown>[],
  sessionId: number,
): SessionTelemetry {
  const readings: SensorReading[] = [];
  const kinetics: KineticsAssessment[] = [];
  for (const item of rows) {
    const mapped = mapReading(item);
    if (mapped.reading.sessionId !== sessionId) {
      throw new Error("读数与会话归属不一致");
    }
    readings.push(mapped.reading);
    if (mapped.kinetics) {
      if (
        mapped.kinetics.sessionId !== sessionId ||
        mapped.kinetics.readingId !== mapped.reading.id
      ) {
        throw new Error("动力学评估与读数归属不一致");
      }
      kinetics.push(mapped.kinetics);
    }
  }
  return { readings, kinetics };
}

/**
 * True only for FastAPI's default 404/405 of an unregistered route. A missing or
 * unauthorized wound carries its own detail and keeps failing closed.
 */
export function isMissingSessionsRoute(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return (
    /^API 404:\s*\{"detail":\s*"Not Found"\}\s*$/.test(message) ||
    /^API 405:\s*\{"detail":\s*"Method Not Allowed"\}\s*$/.test(message)
  );
}

/** All ACTIVE + CLOSED monitoring sessions of one wound. */
export async function fetchWoundSessionsApi(
  woundId: number,
  token = currentToken(),
): Promise<MonitoringSession[]> {
  const rows = await apiFetch<Record<string, unknown>[]>(`/wounds/${woundId}/sessions`, { token });
  return rows.map(mapSession);
}

/** Authoritative readings + kinetics of exactly one session (never another session's). */
export async function fetchSessionReadingsApi(
  woundId: number,
  sessionId: number,
  limit = 120,
  token = currentToken(),
): Promise<SessionTelemetry> {
  const rows = await apiFetch<Record<string, unknown>[]>(
    `/wounds/${woundId}/readings?session_id=${sessionId}&limit=${limit}`,
    { token },
  );
  return mapSessionTelemetry(rows, sessionId);
}

export async function fetchBootstrapData(
  token: string,
  role: UserRole,
): Promise<BootstrapBundle> {
  const [rawPatients, rawAlerts, rawDevices, rawPatches] = await Promise.all([
    apiFetch<Record<string, unknown>[]>("/patients", { token }),
    apiFetch<Record<string, unknown>[]>("/alerts", { token }),
    role === "DOCTOR"
      ? apiFetch<Record<string, unknown>[]>("/devices", { token })
      : Promise.resolve([]),
    role === "DOCTOR"
      ? apiFetch<Record<string, unknown>[]>("/patches", { token })
      : Promise.resolve([]),
  ]);

  const { patients, wounds, sessions } = mapPatientsPayload(rawPatients);
  const devices = rawDevices.map(mapDevice);
  const patches = rawPatches.map(mapPatch);
  const alerts = rawAlerts.map(mapAlert);

  const sessionsByWound: Record<number, MonitoringSession[]> = {};
  const readingsBySession: Record<number, SensorReading[]> = {};
  const kineticsBySession: Record<number, KineticsAssessment[]> = {};
  const readingsByWound: Record<number, SensorReading[]> = {};
  const kineticsByWound: Record<number, KineticsAssessment[]> = {};
  const measurementsByWound: Record<number, WoundMeasurement[]> = {};
  const careEventsByWound: Record<number, CareEvent[]> = {};
  const aiReportsByWound: Record<number, AiReport[]> = {};
  let sessionHistoryAvailable = true;

  await Promise.all(
    wounds.map(async (w) => {
      const knownActive = sessions.find(
        (s) => s.woundId === w.id && s.status === "ACTIVE",
      );
      const [listedSessions, rawMeasurements, rawEvents, rawReports, telemetry] =
        await Promise.all([
          fetchWoundSessionsApi(w.id, token).catch((error) => {
            if (!isMissingSessionsRoute(error)) throw error;
            sessionHistoryAvailable = false;
            return [] as MonitoringSession[];
          }),
        apiFetch<Record<string, unknown>[]>(`/wounds/${w.id}/measurements`, { token }),
        apiFetch<Record<string, unknown>[]>(`/wounds/${w.id}/care-events`, { token }),
        apiFetch<Record<string, unknown>[]>(`/ai/reports/${w.id}`, { token }),
          // Only the current patch's session is loaded up front; a wound without an active
          // session never shows closed-session readings as live data.
          knownActive
            ? fetchSessionReadingsApi(w.id, knownActive.id, 120, token)
            : Promise.resolve({ readings: [], kinetics: [] }),
        ]);
      if (listedSessions.some((s) => s.woundId !== w.id)) {
        throw new Error("会话与创面归属不一致");
      }
      const byId = new Map(listedSessions.map((s) => [s.id, s]));
      // The session list is authoritative; fall back to the overview snapshot only without it.
      if (listedSessions.length === 0 && knownActive) byId.set(knownActive.id, knownActive);
      sessionsByWound[w.id] = [...byId.values()].sort((a, b) => b.id - a.id);
      if (knownActive) {
        readingsBySession[knownActive.id] = telemetry.readings;
        kineticsBySession[knownActive.id] = telemetry.kinetics;
      }
      const active = sessionsByWound[w.id].find((s) => s.status === "ACTIVE");
      // A rotation between the two requests can make the list's ACTIVE session differ from the
      // overview snapshot: load that session's readings instead of showing an empty live view.
      if (active && active.id !== knownActive?.id) {
        const current = await fetchSessionReadingsApi(w.id, active.id, 120, token);
        readingsBySession[active.id] = current.readings;
        kineticsBySession[active.id] = current.kinetics;
      }
      readingsByWound[w.id] = active ? readingsBySession[active.id] ?? [] : [];
      kineticsByWound[w.id] = active ? kineticsBySession[active.id] ?? [] : [];
      const mList = rawMeasurements.map(mapMeasurement);
      measurementsByWound[w.id] = mList;
      w.forecastEligible = mList.length >= 2;
      careEventsByWound[w.id] = rawEvents.map(mapCareEvent);
      aiReportsByWound[w.id] = rawReports.map(mapAiReport);
    }),
  );

  return {
    patients,
    wounds,
    devices,
    patches,
    sessions: wounds.flatMap((w) => sessionsByWound[w.id] ?? []),
    readingsByWound,
    kineticsByWound,
    readingsBySession,
    kineticsBySession,
    sessionHistoryAvailable,
    measurementsByWound,
    careEventsByWound,
    aiReportsByWound,
    alerts,
  };
}

export async function injectSimulatorApi(payload: {
  woundId: number;
  deviceUid?: string;
  scenario?: SimulatorScenario;
  ideControl?: "conductivity" | "humidity";
  customMetrics?: Record<string, number>;
  injectSuspect?: boolean;
  injectInvalid?: boolean;
  injectBadCrc?: boolean;
}): Promise<{
  accepted: boolean;
  deduplicated: boolean;
  rawHexFrame: string;
  seqNo: number;
  qualityStatus: string;
  reading?: SensorReading;
  kinetics?: KineticsAssessment;
  alertsTriggered: number;
}> {
  const token = currentToken();
  const raw = await apiFetch<Record<string, unknown>>("/simulator/inject", {
    method: "POST",
    token,
    body: JSON.stringify({
      wound_id: payload.woundId,
      device_uid: payload.deviceUid,
      scenario: payload.scenario ?? "NORMAL_HEALING",
      ide_control: payload.ideControl,
      custom_metrics: payload.customMetrics,
      inject_suspect: Boolean(payload.injectSuspect),
      inject_invalid: Boolean(payload.injectInvalid),
      inject_bad_crc: Boolean(payload.injectBadCrc),
    }),
  });
  const reading = raw.reading as Record<string, unknown> | undefined;
  const mapped = reading ? mapReading({ ...reading, kinetics: raw.kinetics ?? reading.kinetics }) : undefined;
  return {
    accepted: raw.accepted === true,
    deduplicated: Boolean(raw.deduplicated),
    rawHexFrame: String(raw.raw_hex_frame ?? ""),
    seqNo: Number(raw.seq_no ?? 0),
    qualityStatus: String(raw.quality_status ?? "VALID"),
    reading: mapped?.reading,
    kinetics: mapped?.kinetics,
    alertsTriggered: Number(raw.alerts_triggered ?? 0),
  };
}

export async function toggleSimulatorStreamApi(
  action: "start" | "stop",
  woundId: number,
  deviceUid: string,
): Promise<string[]> {
  const result = await apiFetch<{ active_devices: string[] }>("/simulator/stream", {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({ action, wound_id: woundId, device_uid: deviceUid, interval_seconds: 3.0 }),
  });
  if (!Array.isArray(result.active_devices) || result.active_devices.includes(deviceUid) !== (action === "start")) {
    throw new Error("设备推送状态未确认");
  }
  return result.active_devices;
}

export async function updateAlertStatusApi(
  alertId: number,
  status: "ACKNOWLEDGED" | "RESOLVED",
): Promise<AlertRecord> {
  const raw = await apiFetch<Record<string, unknown>>(`/alerts/${alertId}`, {
    method: "PATCH",
    token: currentToken(),
    body: JSON.stringify({ status }),
  });
  return mapAlert(raw);
}

export async function triggerSosApi(
  woundId: number,
  symptomTags: string[],
  note?: string,
): Promise<AlertRecord> {
  const raw = await apiFetch<Record<string, unknown>>(`/wounds/${woundId}/sos`, {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({ symptom_tags: symptomTags, note: note ?? "" }),
  });
  return mapAlert(raw);
}

export async function createMeasurementApi(
  woundId: number,
  entry: Omit<WoundMeasurement, "id" | "woundId">,
): Promise<WoundMeasurement> {
  const raw = await apiFetch<Record<string, unknown>>(`/wounds/${woundId}/measurements`, {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({
      measured_at: entry.measuredAt,
      area_cm2: entry.areaCm2,
      depth_mm: entry.depthMm,
      exudate_level: entry.exudateLevel,
      granulation_pct: entry.granulationPct,
      stage_label: entry.stageLabel,
      data_source: entry.dataSource,
      notes: entry.notes,
    }),
  });
  return mapMeasurement(raw);
}

export async function createCareEventApi(
  woundId: number,
  entry: { eventType: CareEventType; title: string; detail: string },
): Promise<CareEvent> {
  const raw = await apiFetch<Record<string, unknown>>(`/wounds/${woundId}/care-events`, {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({
      event_type: entry.eventType,
      title: entry.title,
      detail: entry.detail,
    }),
  });
  return mapCareEvent(raw);
}

export async function fetchCareEventsApi(woundId: number): Promise<CareEvent[]> {
  const rows = await apiFetch<Record<string, unknown>[]>(`/wounds/${woundId}/care-events`, {
    token: currentToken(),
  });
  return rows.map(mapCareEvent);
}

export async function createMonitoringSessionApi(payload: {
  woundId: number;
  deviceId: number;
  patchId: number;
  detail?: string;
}): Promise<MonitoringSession & { patchSn: string }> {
  const raw = await apiFetch<Record<string, unknown>>("/monitoring-sessions", {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({
      wound_id: payload.woundId,
      device_id: payload.deviceId,
      patch_id: payload.patchId,
      end_reason: "PATCH_CHANGE",
      detail: payload.detail,
    }),
  });
  return { ...mapSession(raw), patchSn: String(raw.patch_sn ?? "") };
}

export async function deleteAiReportApi(woundId: number, reportId: number): Promise<void> {
  if (!Number.isInteger(woundId) || woundId <= 0 || !Number.isInteger(reportId) || reportId <= 0) {
    throw new Error("无效的 AI 报告。");
  }
  if (USE_MOCK_DATA) return;
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}/${reportId}`, {
    method: "DELETE",
    token: currentToken(),
  });
  if (positiveInt(raw?.id) !== reportId || raw?.deleted !== true) {
    throw new Error("无法确认报告删除结果，请刷新 AI 报告列表核对。");
  }
}

export async function generateAiReportApi(woundId: number): Promise<AiReport> {
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}`, {
    method: "POST",
    token: currentToken(),
  });
  return mapAiReport(raw);
}

/** Persist a complete verified report message without rerunning AI/RAG when its snapshot exists. */
export async function archiveAiReportFromMessageApi(
  woundId: number,
  messageId: number,
): Promise<AiReport> {
  if (!Number.isInteger(messageId) || messageId <= 0) {
    throw new Error("无效的 AI 会话消息。");
  }
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}/archive`, {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({ message_id: messageId }),
  });
  return mapAiReport(raw);
}

// Uploads and PubMed imports can change retrieval without a deletion/restoration callback.
const ragIndexEvents = new EventTarget();

export function subscribeToRagImports(reset: () => void) {
  ragIndexEvents.addEventListener("import", reset);
  return () => ragIndexEvents.removeEventListener("import", reset);
}

export async function searchRagApi(
  query: string,
  mode: "HYBRID" | "BM25_ONLY",
): Promise<RagSearchResult> {
  if (!USE_MOCK_DATA) {
    const raw = await apiFetch<{
      mode?: string;
      latency_ms?: number;
      original_query?: string;
      translated_query?: string | null;
      translation_source?: RagTranslationSource;
      cross_lingual?: boolean;
      recall_sources?: string[];
      hits?: Record<string, unknown>[];
    }>("/rag/search", {
      method: "POST",
      token: currentToken(),
      body: JSON.stringify({ query, mode, top_k: 8 }),
    });
    return {
      mode: raw.mode ?? "",
      latencyMs: Number.isFinite(raw.latency_ms) ? Number(raw.latency_ms) : 0,
      originalQuery: raw.original_query ?? query,
      translatedQuery: raw.translated_query ?? null,
      translationSource: raw.translation_source ?? "none",
      crossLingual: raw.cross_lingual === true,
      recallSources: Array.isArray(raw.recall_sources) ? raw.recall_sources : [],
      hits: Array.isArray(raw.hits) ? raw.hits.map(mapEvidenceToRagHit) : [],
    };
  }
  await new Promise((r) => setTimeout(r, 260));
  const q = query.trim().toLowerCase();
  const filtered = q
    ? MOCK_RAG_SEARCH_HITS.filter(
        (h) =>
          h.docTitle.toLowerCase().includes(q) ||
          h.childSnippet.toLowerCase().includes(q) ||
          h.parentContext.toLowerCase().includes(q),
      )
    : MOCK_RAG_SEARCH_HITS;
  return {
    mode,
    latencyMs: 34,
    originalQuery: query,
    translatedQuery: null,
    translationSource: "none",
    crossLingual: false,
    recallSources: [],
    hits: filtered.length > 0 ? filtered : MOCK_RAG_SEARCH_HITS,
  };
}

export async function uploadKnowledgeDocApi(
  fileOrName: File | string,
  sourceType: KnowledgeDocument["sourceType"],
  evidenceLevel: KnowledgeDocument["evidenceLevel"],
  /** Re-submit only after the user confirmed upgrading an existing metadata/abstract record. */
  allowContentUpgrade = false,
): Promise<UploadKnowledgeResult> {
  const form = new FormData();
  const file =
    fileOrName instanceof File
      ? fileOrName
      : new File(
          [
            `# ${fileOrName.replace(/\.(pdf|md|docx)$/i, "")}\n` +
              "慢性难愈合创面纳米酶敷料微环境监测与临床转化专家共识核心要点。\n",
          ],
          fileOrName.endsWith(".md") ? fileOrName : `${fileOrName}.md`,
          { type: "text/markdown" },
        );
  form.append("file", file);
  form.append("title", file.name.replace(/\.(pdf|md|docx)$/i, ""));
  form.append("source_type", sourceType);
  form.append("evidence_level", evidenceLevel);
  form.append("year", "2026");
  if (allowContentUpgrade) form.append("allow_content_upgrade", "true");

  const raw = await apiFetch<Record<string, unknown>>("/rag/documents", {
    method: "POST",
    token: currentToken(),
    body: form,
  });
  if (!Number.isInteger(raw.doc_id) || typeof raw.title !== "string") {
    throw new Error("无法确认上传结果，请刷新文献列表核对。");
  }
  if (!raw.in_trash && (!raw.deduplicated || raw.upgraded)) {
    ragIndexEvents.dispatchEvent(new Event("import"));
  }
  return {
    docId: Number(raw.doc_id),
    title: raw.title,
    duplicate: raw.deduplicated === true,
    inTrash: raw.in_trash === true,
    upgraded: raw.upgraded === true,
    upgradable: raw.upgradable === true,
    existingContentScope: String(raw.existing_content_scope ?? "").trim() || null,
    matchedBy: String(raw.matched_by ?? ""),
    contentScope: String(raw.content_scope ?? ""),
    message: String(raw.message ?? ""),
    status: String(raw.status ?? ""),
    chunkCount: Number(raw.parent_chunks) + Number(raw.child_chunks),
  };
}

export async function fetchKnowledgeDocumentsPageApi({
  page, pageSize, q, trash,
}: { page: number; pageSize: number; q: string; trash: boolean }): Promise<KnowledgeDocumentPage> {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), q });
  const raw = await apiFetch<{
    items: Record<string, unknown>[];
    total: number; page: number; page_size: number; active_count: number; trash_count: number;
  }>(`/rag/documents${trash ? "/trash" : ""}?${params}`, { token: currentToken() });
  return {
    items: raw.items.map(mapKnowledgeDoc), total: raw.total, page: raw.page,
    pageSize: raw.page_size, activeCount: raw.active_count, trashCount: raw.trash_count,
  };
}

async function changeDocument(docId: number, suffix: "" | "/restore" | "/permanent"): Promise<DocumentLifecycleResult> {
  const raw = await apiFetch<{
    doc_id: number; is_deleted: boolean; deleted_at: string | null; deleted_by_name: string;
    deleted_by_user_id: number | null; vector_cleanup_pending: boolean; message: string;
  }>(`/rag/documents/${docId}${suffix}`, {
    token: currentToken(), method: suffix === "/restore" ? "POST" : "DELETE",
  });
  if (raw.doc_id !== docId || raw.is_deleted !== (suffix !== "/restore")) {
    throw new Error("无法确认文献状态，请刷新列表核对。");
  }
  return {
    docId, isDeleted: raw.is_deleted, deletedAt: raw.deleted_at, deletedByName: raw.deleted_by_name,
    deletedByUserId: raw.deleted_by_user_id, vectorCleanupPending: raw.vector_cleanup_pending,
    message: raw.message,
  };
}

export const softDeleteKnowledgeDocApi = (id: number) => changeDocument(id, "");
export const restoreKnowledgeDocApi = (id: number) => changeDocument(id, "/restore");
export const permanentDeleteKnowledgeDocApi = (id: number) => changeDocument(id, "/permanent");

export async function batchSoftDeleteKnowledgeDocsApi(docIds: number[]): Promise<BatchDeleteResult> {
  const raw = await apiFetch<{
    deleted_ids: number[]; already_deleted_ids: number[];
    failed: { doc_id: number; reason: string }[]; vector_cleanup_pending_ids: number[];
  }>("/rag/documents/batch-delete", {
    token: currentToken(), method: "POST", body: JSON.stringify({ doc_ids: docIds }),
  });
  const reported = [...raw.deleted_ids, ...raw.already_deleted_ids, ...raw.failed.map(f => f.doc_id)];
  if (reported.length !== docIds.length || !docIds.every(id => reported.includes(id))) {
    throw new Error("批量处理结果不完整，请刷新列表核对。");
  }
  return {
    deletedIds: raw.deleted_ids, alreadyDeletedIds: raw.already_deleted_ids,
    failed: raw.failed.map(f => ({ docId: f.doc_id, reason: f.reason })),
    vectorCleanupPendingIds: raw.vector_cleanup_pending_ids,
  };
}

export interface StreamAiCallbacks {
  onStage: (steps: AiPipelineStep[]) => void;
  onVerification: (verification: VerificationResult) => void;
  onChunk: (accumulatedText: string) => void;
  onCharts: (charts: AiChartSpec[]) => void;
  onCitations: (citations: LiteratureCitation[]) => void;
  onDone: (totalDurationMs: number, meta?: AiStreamDoneMeta) => void;
  onError?: (error: Error) => void;
}

/** The server refused a reused AI session because it does not belong to this wound. */
export class AiSessionMismatchError extends Error {
  readonly sessionMismatch = true;
  constructor() {
    super("当前对话与该创面不匹配，已开启新对话，请重新提问。");
    this.name = "AiSessionMismatchError";
  }
}

export function isAiSessionMismatch(error: unknown): boolean {
  return error instanceof AiSessionMismatchError;
}

const positiveInt = (value: unknown) => {
  const n = Number(value);
  return Number.isInteger(n) && n > 0 ? n : undefined;
};

/**
 * Historical AI sessions of ONE wound, newest first. Records of any other wound are dropped
 * here as well as in the mapper, so a mixed list can never reach a wound-scoped view.
 */
export async function fetchAiSessionsApi(
  woundId: number,
  context: { woundCode: string; patientName: string },
  signal?: AbortSignal,
): Promise<AiSessionRecord[]> {
  if (USE_MOCK_DATA) return [];
  const rows = await apiFetch<Record<string, unknown>[]>(`/ai/sessions?wound_id=${woundId}`, {
    token: currentToken(),
    signal,
  });
  return rows
    .map((row) => mapAiSession(row, { woundId, ...context }))
    .filter((session) => session.woundId === woundId);
}

/** Permanently delete one owned AI conversation; the server confirms this exact session id. */
export async function deleteAiSessionApi(aiSessionId: number): Promise<void> {
  if (!Number.isInteger(aiSessionId) || aiSessionId <= 0) {
    throw new Error("无效的 AI 会话。");
  }
  if (USE_MOCK_DATA) return;
  const raw = await apiFetch<Record<string, unknown>>(`/ai/sessions/${aiSessionId}`, {
    token: currentToken(),
    method: "DELETE",
  });
  if (positiveInt(raw?.id) !== aiSessionId || raw?.deleted !== true) {
    throw new Error("无法确认会话删除结果，请刷新历史会话核对。");
  }
}

export async function streamAiAnalysis(
  params: {
    question: string;
    wound: WoundRecord;
    latestReading: SensorReading | undefined;
    latestKinetics: KineticsAssessment | undefined;
    forcedStatus?: VerificationStatus;
    patientSafeMode?: boolean;
    /** Reused only within the same wound; a positive integer is sent as ai_session_id. */
    aiSessionId?: number | null;
  },
  callbacks: StreamAiCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  if (!USE_MOCK_DATA) {
    const start = performance.now();
    const token = currentToken();
    const resp = await fetch("/api/v1/ai/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        wound_id: params.wound.id,
        question: params.question,
        ...(Number.isInteger(params.aiSessionId) && Number(params.aiSessionId) > 0
          ? { ai_session_id: params.aiSessionId }
          : {}),
      }),
      signal,
    });
    if (!resp.ok || !resp.body) {
      if (resp.status === 409) throw new AiSessionMismatchError();
      throw new Error(`AI 分析请求失败 (${resp.status})`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let latestSteps: AiPipelineStep[] = [];

    let terminal = false;
    const failWith = (error: Error) => {
      terminal = true;
      if (!callbacks.onError) throw error;
      callbacks.onError(error);
    };
    const fail = (message: string) => failWith(new Error(message));
    const handleSseBlock = (block: string) => {
      if (terminal) return;
      let eventName = "message";
      const dataLines: string[] = [];
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (dataLines.length === 0) return;
      const rawData = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;

      if (eventName === "stage" && Array.isArray(rawData.steps)) {
        latestSteps = mapPipelineSteps(rawData.steps);
        callbacks.onStage(latestSteps);
      } else if (eventName === "verification") {
        callbacks.onVerification(mapVerification(rawData));
      } else if (eventName === "verified_chunk") {
        callbacks.onChunk(mapAiText(String(rawData.accumulated ?? rawData.delta ?? "")));
      } else if (eventName === "charts" && Array.isArray(rawData.charts)) {
        callbacks.onCharts((rawData.charts as Record<string, unknown>[]).map(mapBackendChart));
      } else if (eventName === "citations" && Array.isArray(rawData.citations)) {
        callbacks.onCitations(
          (rawData.citations as Record<string, unknown>[]).map(mapEvidenceToCitation),
        );
      } else if (eventName === "error") {
        if (String(rawData.code ?? "") === "session_mismatch") {
          failWith(new AiSessionMismatchError());
        } else {
          fail(String(rawData.message ?? "分析请求中断，请重试。"));
        }
      } else if (eventName === "done") {
        terminal = true;
        if (latestSteps.length > 0) {
          latestSteps = latestSteps.map((s, idx) =>
            idx === latestSteps.length - 1 ? { ...s, status: "done" } : s,
          );
          callbacks.onStage(latestSteps);
        }
        callbacks.onDone(
          Number(rawData.total_duration_ms ?? Math.round(performance.now() - start)),
          {
            aiSessionId: positiveInt(rawData.ai_session_id),
            messageId: positiveInt(rawData.message_id),
          },
        );
      }
    };

    const interrupted = "分析流连接异常中断，请重试。";
    try {
      while (!terminal) {
        const { value, done } = await reader.read();
        if (done) {
          buffer += decoder.decode();
          if (buffer.trim()) handleSseBlock(buffer);
          if (!terminal) fail(interrupted);
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split(/\r?\n\r?\n/);
        buffer = parts.pop() ?? "";
        for (const part of parts) {
          if (part.trim()) handleSseBlock(part);
        }
      }
    } catch (error) {
      if (terminal || signal?.aborted) throw error;
      fail(interrupted);
    } finally {
      void reader.cancel().catch(() => undefined);
      reader.releaseLock();
    }
    return;
  }

  // Status-scenario preview path (used only when judge selects an explicit forcedStatus demo)
  const start = performance.now();
  const steps: AiPipelineStep[] = [
    { key: "intent", label: "意图理解", sublabel: "结构化查询意图识别", status: "pending" },
    { key: "parallel_evidence", label: "三路证据分析", sublabel: "趋势分析 / 愈合评估 / 文献检索并行", status: "pending" },
    { key: "aggregate", label: "证据汇总", sublabel: "汇总监测事实与文献证据", status: "pending" },
    { key: "draft", label: "结构化草稿", sublabel: "服务端缓冲，绝不裸推未校验正文", status: "pending" },
    { key: "verify", label: "五项一致性校验", sublabel: "数值·引用·证据·充分性·红线", status: "pending" },
    { key: "emit", label: "裁决并输出", sublabel: "内容一致性门禁放行", status: "pending" },
  ];
  const sleep = (ms: number) =>
    new Promise<void>((resolve, reject) => {
      const id = window.setTimeout(resolve, ms);
      signal?.addEventListener("abort", () => {
        window.clearTimeout(id);
        reject(new DOMException("Aborted", "AbortError"));
      });
    });
  const advance = async (idx: number, ms: number, end: AiPipelineStep["status"] = "done") => {
    steps[idx] = { ...steps[idx], status: "running" };
    callbacks.onStage([...steps]);
    await sleep(ms);
    steps[idx] = { ...steps[idx], status: end, durationMs: ms };
    callbacks.onStage([...steps]);
  };

  await advance(0, 180);
  await advance(1, 320);
  await advance(2, 180);
  await advance(3, 260);
  const targetStatus: VerificationStatus = params.forcedStatus ?? "passed";
  const verifyEnd: AiPipelineStep["status"] =
    targetStatus === "passed"
      ? "done"
      : targetStatus === "partial" || targetStatus === "corrected"
        ? "warn"
        : "error";
  await advance(4, 280, verifyEnd);

  const payload = buildAiDemoPayload(
    targetStatus,
    params.wound,
    params.latestReading,
    params.latestKinetics,
  );
  callbacks.onVerification(payload.verification);
  steps[5] = { ...steps[5], status: "running" };
  callbacks.onStage([...steps]);

  const fullText = payload.content;
  for (let offset = 36; offset <= fullText.length + 36; offset += 36) {
    callbacks.onChunk(fullText.slice(0, offset));
    await sleep(20);
  }
  callbacks.onCharts(payload.charts);
  callbacks.onCitations(payload.citations);
  const totalDurationMs = Math.round(performance.now() - start);
  steps[5] = { ...steps[5], status: "done", durationMs: 120 };
  callbacks.onStage([...steps]);
  callbacks.onDone(totalDurationMs);
}

const pubMedUnavailable = "PubMed 在线服务暂时不可用，本地医学知识库与离线检索不受影响";

async function pubMedRequest<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  try {
    return await apiFetch<T>("/rag/pubmed/" + path, {
      token: currentToken(),
      method: body === undefined ? "GET" : "POST",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal
        ? AbortSignal.any([signal, AbortSignal.timeout(60000)])
        : AbortSignal.timeout(60000),
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "";
    const status = message.match(/^API (\d+):/)?.[1];
    if (status === "401" || status === "403") throw new Error("请使用医护账号重新登录。");
    if (status === "404") throw new Error("未找到导入批次，请刷新知识库核对入库情况。");
    if (status === "409") throw new Error("当前批次没有可重试的失败篇目。");
    if (status === "429") throw new Error("文献任务队列已满，请稍后重试。");
    if (status === "422")
      throw new Error(
        path === "import"
          ? "请核对文献标识符、标签或减少单批导入数量。"
          : "请仅输入医学检索词或文献标识符，并核对年份与检索式。",
      );
    throw new Error(pubMedUnavailable);
  }
}

export async function translatePubMedQueryApi(
  query: string,
  useAi = false,
): Promise<PubMedQueryTranslation> {
  const r = await pubMedRequest<{
    original_query: string;
    translated_query: string;
    translation_mode: string;
    fallback_reason?: PubMedTranslationFallbackReason | null;
    matched_terms: string[];
    direct_identifiers: Record<string, string>;
    warnings: string[];
  }>("translate-query", { query, use_ai: useAi });
  return {
    originalQuery: r.original_query,
    translatedQuery: r.translated_query,
    translationMode: r.translation_mode,
    fallbackReason: r.fallback_reason ?? null,
    matchedTerms: r.matched_terms,
    directIdentifiers: r.direct_identifiers,
    warnings: r.warnings,
  };
}

export async function searchPubMedApi(p: PubMedSearchParams): Promise<PubMedSearchResult> {
  const r = await pubMedRequest<{
    total: number;
    page: number;
    page_size: number;
    translated_query: string;
    items: Record<string, unknown>[];
  }>("search", {
    query: p.query,
    translated_query: p.translatedQuery,
    year_from: p.yearFrom,
    year_to: p.yearTo,
    study_types: p.studyTypes,
    fulltext_only: p.fulltextOnly,
    sort: p.sort,
    page: p.page,
    page_size: p.pageSize,
  });
  if (!Array.isArray(r?.items)) throw new Error(pubMedUnavailable);
  return {
    total: r.total,
    page: r.page,
    pageSize: r.page_size,
    translatedQuery: r.translated_query,
    items: r.items.map(mapPubMedHit),
  };
}

export async function verifyPubMedFulltextApi(
  items: PubMedSearchItem[],
  strategy: PubMedVerifyStrategy = "PMC_ONLY",
  signal?: AbortSignal,
) {
  if (!items.length || items.length > 20) throw new Error("每次可核验 1 至 20 篇文献。");
  const r = await pubMedRequest<{ items: Record<string, unknown>[] }>(
    "verify-fulltext",
    {
      items: items.map((a) => ({
        pmid: a.pmid,
        pmcid: a.pmcid,
        doi_normalized: a.doiNormalized,
        title: a.title,
        has_abstract: !!a.abstract.trim(),
      })),
      strategy,
    },
    signal,
  );
  const rows = new Map(r.items.map((row) => [row.pmid, row]));
  return items.map((a) => {
    const row = rows.get(a.pmid);
    if (!row || !row.fulltext_status) throw new Error("核验结果不完整，请重试。");
    return mapPubMedFulltext({
      ...row,
      pmcid: row.pmcid ?? a.pmcid,
      doi_normalized: a.doiNormalized,
      abstract: a.abstract,
    });
  });
}

async function pubMedJob(path: string, body?: unknown): Promise<PubMedImportJob> {
  const r = await pubMedRequest<{
    job_id: string;
    import_batch_id: string;
    status: PubMedImportJob["status"];
    total: number;
    completed: number;
    failed: number;
    items: {
      pmid: string;
      source_type: PubMedImportRequestItem["sourceType"];
      evidence_level: PubMedImportRequestItem["evidenceLevel"];
      wound_tags: string[] | null;
      allow_content_upgrade: boolean;
      status: PubMedImportItemProgress["status"];
      doc_id: number | null;
      content_scope: string | null;
      import_mode?: PubMedImportMode;
      fulltext_source_channel?: PubMedImportItemProgress["fulltextSourceChannel"];
      fulltext_source_url?: string;
      fulltext_reason?: string;
      fulltext_reason_code?: string;
      downgraded?: boolean;
      retryable?: boolean;
      fulltext_license: string;
      error: string;
    }[];
  }>(path, body);
  if (
    !r?.job_id ||
    !Array.isArray(r.items) ||
    !r.total ||
    r.total !== r.items.length ||
    !["QUEUED", "FETCHING", "COMPLETED", "FAILED"].includes(r.status)
  ) {
    throw new Error("未能确认导入进度，请核对知识库。");
  }
  const done = r.status === "COMPLETED" || r.status === "FAILED";
  if (
    r.items.some((i) => !Object.hasOwn(PUBMED_IMPORT_ITEM_STATUS_LABELS, i.status)) ||
    (done &&
      (r.completed !== r.total ||
        r.failed !== r.items.filter((i) => i.status === "FAILED").length ||
        r.items.some((i) => i.status === "QUEUED" || i.status === "FETCHING")))
  ) {
    throw new Error("批次结果不完整，请刷新知识库核对。");
  }
  if (done && r.items.some((i) => i.status === "IMPORTED" || i.status === "UPGRADED")) {
    ragIndexEvents.dispatchEvent(new Event("import"));
  }
  return {
    jobId: r.job_id,
    importBatchId: r.import_batch_id,
    status: r.status,
    total: r.total,
    completed: r.completed,
    failed: r.failed,
    items: r.items.map((i) => ({
      pmid: i.pmid,
      sourceType: i.source_type,
      evidenceLevel: i.evidence_level,
      woundTags: i.wound_tags,
      allowContentUpgrade: i.allow_content_upgrade,
      status: i.status,
      docId: i.doc_id,
      contentScope: i.content_scope,
      fulltextLicense: i.fulltext_license ?? "",
      importMode: i.import_mode ?? "PREFER_FULLTEXT",
      fulltextSourceChannel: i.fulltext_source_channel ?? "",
      fulltextSourceUrl: i.fulltext_source_url ?? "",
      fulltextReason: i.fulltext_reason ?? "",
      fulltextReasonCode: i.fulltext_reason_code ?? "",
      downgraded: i.downgraded === true,
      retryable: i.retryable ?? i.status === "FAILED",
      error:
        i.status !== "FAILED"
          ? ""
          : i.error === "任务中断，可重试"
            ? i.error
            : "导入失败，请核对 PMID 或稍后重试",
    })),
  };
}

export function importPubMedDocsApi(
  items: PubMedImportRequestItem[],
  mode: PubMedImportMode = "PREFER_FULLTEXT",
) {
  return pubMedJob("import", {
    async_mode: true,
    import_mode: mode,
    items: items.map((i) => ({
      pmid: i.pmid,
      source_type: i.sourceType,
      evidence_level: i.evidenceLevel,
      wound_tags: i.woundTags,
      allow_content_upgrade: i.allowContentUpgrade,
      import_mode: i.importMode ?? mode,
    })),
  });
}
export const fetchPubMedImportJobApi = (id: string) =>
  pubMedJob("import-jobs/" + encodeURIComponent(id));
export const retryPubMedImportJobApi = (id: string) =>
  pubMedJob("import-jobs/" + encodeURIComponent(id) + "/retry", {});

const batchPath = "/rag/batch-imports/sessions";
async function batchRequest(path: string, method = "GET", payload?: unknown, signal?: AbortSignal) {
  const raw = await apiFetch<Record<string, unknown>>(batchPath + path, {
    method,
    token: currentToken(),
    body: payload === undefined ? undefined : JSON.stringify(payload),
    signal,
  });
  return mapBatchSession(raw);
}
export async function listBatchSessionsApi() {
  const r = await apiFetch<{ items: Record<string, unknown>[] }>(batchPath, {
    token: currentToken(),
  });
  return r.items.map(mapBatchSession);
}
const sessionPath = (uid: string) => "/" + encodeURIComponent(uid);
export const fetchBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid), "GET", undefined, signal);
export const finalizeBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/finalize", "POST", undefined, signal);
export const cancelBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/cancel", "POST", undefined, signal);
export const retryBatchSessionApi = (uid: string, signal?: AbortSignal) =>
  batchRequest(sessionPath(uid) + "/retry", "POST", undefined, signal);
/** Correct one preview item (identity / attachment) and get the re-verified session detail. */
export function patchBatchItemApi(
  uid: string,
  itemId: number,
  patch: BatchItemPatch,
  signal?: AbortSignal,
) {
  const body: Record<string, unknown> = {};
  if (patch.title !== undefined) body.title = patch.title;
  if (patch.authors !== undefined) body.authors = patch.authors;
  if (patch.year !== undefined) body.year = patch.year;
  if (patch.doiNormalized !== undefined) body.doi_normalized = patch.doiNormalized;
  if (patch.pmid !== undefined) body.pmid = patch.pmid;
  if (patch.useAttachmentIdentity !== undefined) {
    body.use_attachment_identity = patch.useAttachmentIdentity;
  }
  if (patch.detachAttachment !== undefined) body.detach_attachment = patch.detachAttachment;
  if (patch.attachmentKey !== undefined) body.attachment_key = patch.attachmentKey;
  return batchRequest(sessionPath(uid) + "/items/" + itemId, "PATCH", body, signal);
}

export function submitBatchSessionApi(uid: string, v: BatchSubmission) {
  return batchRequest(sessionPath(uid) + "/submit", "POST", {
    import_mode: v.importMode,
    enrich_missing_fulltext: v.enrichMissingFulltext,
    preserve_collection: v.preserveCollection,
    items: v.items.map((i) => ({
      item_id: i.itemId,
      selected: i.selected,
      ...(i.selected
        ? {
            allow_upgrade: i.allowUpgrade,
            confirm_attachment: i.confirmAttachment,
            source_type: i.sourceType,
            evidence_level: i.evidenceLevel,
            wound_tags: i.tags
              .split(/[,，、；;]/)
              .map((t) => t.trim())
              .filter(Boolean),
            ...(i.confirmAttachment
              ? {
                  title: i.title.trim(),
                  authors: i.authors
                    .split(/[；;]/)
                    .map((a) => a.trim())
                    .filter(Boolean),
                  year: i.year ? Number(i.year) : null,
                }
              : {}),
          }
        : {}),
    })),
  });
}

export async function uploadBatchChunkApi(
  uid: string,
  fileIndex: number,
  index: number,
  chunk: Blob,
  signal: AbortSignal,
) {
  const body = new FormData();
  body.append("file_index", String(fileIndex));
  body.append("chunk", chunk, "chunk");
  if (crypto.subtle) {
    const digest = await crypto.subtle.digest("SHA-256", await chunk.arrayBuffer());
    body.append(
      "chunk_sha256",
      Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join(""),
    );
  }
  const token = currentToken();
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    try {
      await apiFetch(batchPath + sessionPath(uid) + "/chunks/" + index, {
        method: "PUT",
        body,
        token,
        signal: AbortSignal.any([signal, AbortSignal.timeout(90000)]),
      });
      return;
    } catch (error) {
      if (
        signal.aborted ||
        attempt >= 2 ||
        String(error).match(/API (400|401|403|404|409|413|422):/)
      )
        throw error;
      await new Promise((resolve) => setTimeout(resolve, 500 * (attempt + 1)));
    }
  }
}

export async function uploadBatchFiles(
  session: BatchImportSessionDetail,
  files: File[],
  signal: AbortSignal,
  onProgress: (name: string, percent: number) => void,
) {
  const { files: manifest, chunkSize, sessionUid } = session;
  const pool = [...files];
  if (!manifest.length || chunkSize <= 0 || pool.length !== manifest.length)
    throw new Error("请重新选择本批次全部原始文件。");
  const parts = manifest.map((f) => {
    const index = pool.findIndex((file) => file.name === f.filename && file.size === f.sizeBytes);
    if (index < 0 || Math.ceil(f.sizeBytes / chunkSize) !== f.totalChunks)
      throw new Error("文件名或大小不匹配，请选择原始文件。");
    return { f, file: pool.splice(index, 1)[0] };
  });
  const total = files.reduce((n, f) => n + f.size, 0);
  let sent = manifest.reduce(
    (sum, f) =>
      sum +
      f.receivedChunks.reduce((n, j) => n + Math.min(chunkSize, f.sizeBytes - j * chunkSize), 0),
    0,
  );
  for (const { file, f } of parts) {
    const received = new Set(f.receivedChunks);
    onProgress(file.name, Math.floor((100 * sent) / total));
    for (let j = 0; j < f.totalChunks; j++) {
      if (received.has(j)) continue;
      const chunk = file.slice(j * chunkSize, (j + 1) * chunkSize);
      await uploadBatchChunkApi(sessionUid, f.fileIndex, j, chunk, signal);
      sent += chunk.size;
      onProgress(file.name, Math.floor((100 * sent) / total));
    }
  }
  signal.throwIfAborted();
  // finalize answers as soon as the server has queued background parsing; the caller polls the
  // session for real parse progress instead of waiting for the preview here.
  return finalizeBatchSessionApi(sessionUid, signal);
}

export function createBatchSessionApi(files: File[], key: string, signal?: AbortSignal) {
  if (!files.length || files.some((file) => !file.size)) throw new Error("文件为空，请重新选择。");
  const name = files[0].name.toLowerCase();
  return batchRequest(
    "",
    "POST",
    {
      source_kind: name.endsWith(".zip")
        ? "MEDCITE_ZIP"
        : files.some((file) => /\.xlsx$/i.test(file.name))
          ? "EXCEL_LIST"
          : "MULTI_PDF",
      idempotency_key: key,
      files: files.map((file) => ({ filename: file.name, size_bytes: file.size })),
    },
    signal,
  );
}
