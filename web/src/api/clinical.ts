/** Clinical, monitoring session, telemetry, alert, and simulator APIs. */

import { apiFetch, currentToken } from "@/api/client";
import {
  mapAiReport,
  mapAlert,
  mapCareEvent,
  mapDevice,
  mapMeasurement,
  mapPatch,
  mapPatientsPayload,
  mapReading,
  mapSession,
} from "@/api/mappers";
import type {
  AiReport,
  AlertRecord,
  CareEvent,
  CareEventType,
  DeviceRecord,
  KineticsAssessment,
  MonitoringSession,
  PatchRecord,
  PatientRecord,
  SensorReading,
  SimulatorScenario,
  WoundMeasurement,
  WoundRecord,
} from "@/api/types";
import type { UserRole } from "@/types";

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

export interface SessionTelemetry {
  readings: SensorReading[];
  kinetics: KineticsAssessment[];
}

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

interface WoundBootstrapResult {
  sessions: MonitoringSession[];
  readingsBySession: Record<number, SensorReading[]>;
  kineticsBySession: Record<number, KineticsAssessment[]>;
  liveReadings: SensorReading[];
  liveKinetics: KineticsAssessment[];
  measurements: WoundMeasurement[];
  careEvents: CareEvent[];
  aiReports: AiReport[];
  historyAvailable: boolean;
}

async function loadWoundBootstrap(
  wound: WoundRecord,
  knownActive: MonitoringSession | undefined,
  token: string,
): Promise<WoundBootstrapResult> {
  let historyAvailable = true;
  const [listedSessions, rawMeasurements, rawEvents, rawReports, telemetry] = await Promise.all([
    fetchWoundSessionsApi(wound.id, token).catch((error) => {
      if (!isMissingSessionsRoute(error)) throw error;
      historyAvailable = false;
      return [] as MonitoringSession[];
    }),
    apiFetch<Record<string, unknown>[]>(`/wounds/${wound.id}/measurements`, { token }),
    apiFetch<Record<string, unknown>[]>(`/wounds/${wound.id}/care-events`, { token }),
    apiFetch<Record<string, unknown>[]>(`/ai/reports/${wound.id}`, { token }),
    // Only the current patch's session is loaded up front; a wound without an active
    // session never shows closed-session readings as live data.
    knownActive
      ? fetchSessionReadingsApi(wound.id, knownActive.id, 120, token)
      : Promise.resolve({ readings: [], kinetics: [] }),
  ]);

  if (listedSessions.some((s) => s.woundId !== wound.id)) {
    throw new Error("会话与创面归属不一致");
  }
  const byId = new Map(listedSessions.map((s) => [s.id, s]));
  // The session list is authoritative; fall back to the overview snapshot only without it.
  if (listedSessions.length === 0 && knownActive) byId.set(knownActive.id, knownActive);
  const sessions = [...byId.values()].sort((a, b) => b.id - a.id);

  const readingsBySession: Record<number, SensorReading[]> = {};
  const kineticsBySession: Record<number, KineticsAssessment[]> = {};
  if (knownActive) {
    readingsBySession[knownActive.id] = telemetry.readings;
    kineticsBySession[knownActive.id] = telemetry.kinetics;
  }
  const active = sessions.find((s) => s.status === "ACTIVE");
  // A rotation between the two requests can make the list's ACTIVE session differ from the
  // overview snapshot: load that session's readings instead of showing an empty live view.
  if (active && active.id !== knownActive?.id) {
    const current = await fetchSessionReadingsApi(wound.id, active.id, 120, token);
    readingsBySession[active.id] = current.readings;
    kineticsBySession[active.id] = current.kinetics;
  }

  const measurements = rawMeasurements.map(mapMeasurement);
  wound.forecastEligible = measurements.length >= 2;
  return {
    sessions,
    readingsBySession,
    kineticsBySession,
    liveReadings: active ? (readingsBySession[active.id] ?? []) : [],
    liveKinetics: active ? (kineticsBySession[active.id] ?? []) : [],
    measurements,
    careEvents: rawEvents.map(mapCareEvent),
    aiReports: rawReports.map(mapAiReport),
    historyAvailable,
  };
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
      const knownActive = sessions.find((s) => s.woundId === w.id && s.status === "ACTIVE");
      const loaded = await loadWoundBootstrap(w, knownActive, token);
      if (!loaded.historyAvailable) sessionHistoryAvailable = false;
      sessionsByWound[w.id] = loaded.sessions;
      Object.assign(readingsBySession, loaded.readingsBySession);
      Object.assign(kineticsBySession, loaded.kineticsBySession);
      readingsByWound[w.id] = loaded.liveReadings;
      kineticsByWound[w.id] = loaded.liveKinetics;
      measurementsByWound[w.id] = loaded.measurements;
      careEventsByWound[w.id] = loaded.careEvents;
      aiReportsByWound[w.id] = loaded.aiReports;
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
  const mapped = reading
    ? mapReading({ ...reading, kinetics: raw.kinetics ?? reading.kinetics })
    : undefined;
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
    body: JSON.stringify({
      action,
      wound_id: woundId,
      device_uid: deviceUid,
      interval_seconds: 3.0,
    }),
  });
  if (
    !Array.isArray(result.active_devices) ||
    result.active_devices.includes(deviceUid) !== (action === "start")
  ) {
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
