import { create } from "zustand";
import {
  computeKineticsModel,
  encodeTelemetryHexFrame,
  physicalToRawElectrochemical,
} from "@/api/hexProtocol";
import { mapAlert, mapReading, mapSession, mapPatch, mapCareEvent } from "@/api/mappers";
import {
  createCareEventApi,
  createMeasurementApi,
  createMonitoringSessionApi,
  fetchActivePatchSessionsApi,
  fetchBootstrapData,
  fetchCareEventsApi,
  fetchSessionReadingsApi,
  fetchWoundSessionsApi,
  injectSimulatorApi,
  isMissingSessionsRoute,
  toggleSimulatorStreamApi,
  triggerSosApi,
  updateAlertStatusApi,
  USE_MOCK_DATA,
} from "@/api/service";
import { useUiStore } from "@/stores/uiStore";
import { filterReadingsBySessionAndProvenance } from "@/lib/telemetrySelectors";
import {
  generateInitialAiReports,
  generateInitialSeries,
  INITIAL_ALERTS,
  INITIAL_CARE_EVENTS,
  INITIAL_DEVICES,
  INITIAL_MEASUREMENTS,
  INITIAL_PATCHES,
  INITIAL_PATIENTS,
  INITIAL_SESSIONS,
  INITIAL_WOUNDS,
  MODEL_VERSION,
} from "@/api/mockData";
import type {
  AiReport,
  AlertRecord,
  CareEvent,
  CareEventType,
  DeviceRecord,
  HexFrameLogEntry,
  KineticsAssessment,
  MetricQualityMap,
  MonitoringSession,
  PatchRecord,
  PatientRecord,
  QualityStatus,
  SensorReading,
  SimulatorScenario,
  WoundMeasurement,
  WoundRecord,
} from "@/api/types";
import { useAuthStore, type UserRole } from "@/stores/authStore";

// cal-mxene-v1.0 uses a single IDE impedance for both measurements.
export const conductivityToHumidity = (conductivity: number) =>
  Math.max(5, Math.min(100, 160 - 31 * Math.log10(6500 / conductivity)));

export const humidityToConductivity = (humidity: number) =>
  6500 / 10 ** ((160 - humidity) / 31);

export const SCENARIO_PRESETS: Record<
  SimulatorScenario,
  {
    label: string;
    ph: number;
    ros: number;
    glucose: number;
    temp: number;
    humidity: number;
    conductivity: number;
  }
> = {
  NORMAL_HEALING: {
    label: "正常增殖愈合",
    ph: 6.72,
    ros: 32,
    glucose: 5.6,
    temp: 36.45,
    conductivity: 5.8,
    humidity: Number(conductivityToHumidity(5.8).toFixed(1)),
  },
  MRSA_INFECTION: {
    label: "MRSA 细菌感染恶化",
    ph: 8.28,
    ros: 420,
    glucose: 9.8,
    temp: 38.45,
    conductivity: 15.8,
    humidity: Number(conductivityToHumidity(15.8).toFixed(1)),
  },
  DIABETIC_OXIDATIVE: {
    label: "糖尿病高糖氧化应激",
    ph: 7.68,
    ros: 265,
    glucose: 18.4,
    temp: 37.65,
    conductivity: 11.4,
    humidity: Number(conductivityToHumidity(11.4).toFixed(1)),
  },
  LACS_THERAPY_RESPONSE: {
    label: "贴片响应给药好转",
    ph: 7.05,
    ros: 95,
    glucose: 7.2,
    temp: 36.85,
    conductivity: 7.1,
    humidity: Number(conductivityToHumidity(7.1).toFixed(1)),
  },
};

export interface InjectReadingInput {
  woundId: number;
  ph: number;
  ros: number;
  glucose: number;
  temp: number;
  humidity: number;
  conductivity: number;
  ideControl?: "conductivity" | "humidity";
  faultSuspect?: boolean;
  faultCrcFail?: boolean;
  scenarioLabel?: string;
}

interface InjectionResult {
  accepted: boolean;
  reason: string;
  hexEntry?: HexFrameLogEntry;
}

interface TelemetryState {
  wsConnected: boolean;
  hydrated: boolean;
  hydrating: boolean;
  hydrateError: string | null;
  resetClinicalData: () => void;
  autoStreamEnabled: boolean;
  streamDevices: string[];
  streamBusy: boolean;
  pendingAlerts: Record<number, "ACKNOWLEDGED" | "RESOLVED">;
  patients: PatientRecord[];
  wounds: WoundRecord[];
  devices: DeviceRecord[];
  patches: PatchRecord[];
  sessions: MonitoringSession[];
  readingsByWound: Record<number, SensorReading[]>;
  kineticsByWound: Record<number, KineticsAssessment[]>;
  /** Per-session caches (the only source of truth); the *ByWound maps mirror each wound's ACTIVE session. */
  readingsBySession: Record<number, SensorReading[]>;
  kineticsBySession: Record<number, KineticsAssessment[]>;
  historyStatusBySession: Record<number, "loading" | "ready" | "error">;
  /** False when the backend does not expose GET /wounds/{id}/sessions yet. */
  sessionHistoryAvailable: boolean;
  measurementsByWound: Record<number, WoundMeasurement[]>;
  careEventsByWound: Record<number, CareEvent[]>;
  aiReportsByWound: Record<number, AiReport[]>;
  alerts: AlertRecord[];
  hexLogs: HexFrameLogEntry[];
  /** Monotonic tick counter incremented on live pushes */
  liveTick: number;

  // Backend integration actions
  hydrateFromBackend: (token: string, role: UserRole) => Promise<void>;
  connectWebSocket: (token: string) => void;
  disconnectWebSocket: () => void;

  // Actions
  setAutoStreamEnabled: (enabled: boolean, woundId: number) => Promise<void>;
  tickLiveTelemetry: () => void;
  injectSimulatedReading: (input: InjectReadingInput) => Promise<InjectionResult>;
  injectScenario: (woundId: number, scenario: SimulatorScenario) => Promise<InjectionResult>;
  acknowledgeAlert: (alertId: number) => Promise<void>;
  resolveAlert: (alertId: number) => Promise<void>;
  submitPatientSos: (params: {
    woundId: number;
    symptomTags: string[];
    note?: string;
  }) => Promise<AlertRecord>;
  addWoundMeasurement: (
    woundId: number,
    entry: Omit<WoundMeasurement, "id" | "woundId">,
  ) => Promise<void>;
  addCareEvent: (
    woundId: number,
    entry: {
      eventType: CareEventType;
      title: string;
      detail: string;
      operatorName: string;
      operatorRole: UserRole;
    },
  ) => Promise<void>;
  refreshActiveSessions: () => Promise<void>;
  refreshWoundSessions: (woundId: number) => Promise<void>;
  loadSessionHistory: (woundId: number, sessionId: number, force?: boolean) => Promise<void>;
  replacePatchSession: (woundId: number, patchId: number, detail?: string) => Promise<void>;
  refreshPatchEvents: (woundId: number, sessionId: number) => Promise<void>;
  addAiReport: (woundId: number, report: AiReport) => void;
  removeAiReport: (woundId: number, reportId: number) => void;
}

function initialClinicalData() {
  const seed = USE_MOCK_DATA ? generateInitialSeries() : null;
  const readingsBySession: Record<number, SensorReading[]> = {};
  const kineticsBySession: Record<number, KineticsAssessment[]> = {};
  for (const list of Object.values(seed?.readingsByWound ?? {})) {
    for (const r of list) (readingsBySession[r.sessionId] ??= []).push(r);
  }
  for (const list of Object.values(seed?.kineticsByWound ?? {})) {
    for (const k of list) (kineticsBySession[k.sessionId] ??= []).push(k);
  }
  return {
    hydrated: USE_MOCK_DATA,
    hydrating: false,
    hydrateError: null,
    autoStreamEnabled: USE_MOCK_DATA,
    streamDevices: [],
    streamBusy: false,
    pendingAlerts: {},
    patients: USE_MOCK_DATA ? INITIAL_PATIENTS : [],
    wounds: USE_MOCK_DATA ? INITIAL_WOUNDS : [],
    devices: USE_MOCK_DATA ? INITIAL_DEVICES : [],
    patches: USE_MOCK_DATA ? INITIAL_PATCHES : [],
    sessions: USE_MOCK_DATA ? INITIAL_SESSIONS : [],
    readingsByWound: seed?.readingsByWound ?? {},
    kineticsByWound: seed?.kineticsByWound ?? {},
    readingsBySession,
    kineticsBySession,
    historyStatusBySession: {},
    sessionHistoryAvailable: true,
    measurementsByWound: USE_MOCK_DATA ? INITIAL_MEASUREMENTS : {},
    careEventsByWound: USE_MOCK_DATA ? INITIAL_CARE_EVENTS : {},
    aiReportsByWound: seed ? generateInitialAiReports(seed.readingsByWound, seed.kineticsByWound) : {},
    alerts: USE_MOCK_DATA ? INITIAL_ALERTS : [],
    hexLogs: seed?.hexLogs ?? [],
    liveTick: 0,
  };
}

// A superseded load must never restore a previous account's data or error.
let loadVersion = 0;
let nextReadingId = 9000;
let nextKineticsId = 19000;
let nextAlertId = 1200;
let nextCareEventId = 2000;
let nextMeasurementId = 1500;

let activeWs: WebSocket | null = null;
let wsPingTimer: number | null = null;

// In-flight history loads, keyed by load version + wound + session (one request per session).
const historyLoads = new Map<string, Promise<void>>();

// HTTP and WebSocket may deliver the same persisted observation in either order.
function appendReading(
  state: TelemetryState,
  wid: number,
  mapped: ReturnType<typeof mapReading>,
  deviceUid: string,
): Partial<TelemetryState> {
  const { reading, kinetics } = mapped;
  if (!state.wounds.some((w) => w.id === wid) || !reading.id || !reading.sessionId) return state;
  const sid = reading.sessionId;
  // The frame's session must belong to the announced wound; anything else is not trusted.
  if (!state.sessions.some((s) => s.id === sid && s.woundId === wid)) return state;
  const prevList = state.readingsBySession[sid] ?? [];
  if (prevList.some((r) => r.id === reading.id)) return state;
  const prevKin = state.kineticsBySession[sid] ?? [];
  const nextList = [...prevList.slice(-119), reading];
  const nextKinList = kinetics ? [...prevKin.slice(-119), kinetics] : prevKin;
  // A frame is live only for the wound's current patch; a late frame of a closed session
  // stays in that session's own cache and never touches the live view.
  const isActive = state.sessions.some(
    (s) => s.id === sid && s.woundId === wid && s.status === "ACTIVE",
  );
  const authoritativeReading =
    reading.qualityStatus !== "INVALID" &&
    filterReadingsBySessionAndProvenance(nextList, sid).some((r) => r.id === reading.id);
  const hexEntry: HexFrameLogEntry | null = isActive && reading.rawHexFrame
    ? {
        id: `hex-${reading.id}`,
        woundId: wid,
        timestamp: reading.recordedAt,
        deviceUid,
        seqNo: reading.seqNo,
        hexFrame: reading.rawHexFrame,
        crcValid: true,
        dedupStatus: "ACCEPTED",
        qualityStatus: reading.qualityStatus,
        summary: `pH ${reading.phValue?.toFixed(2) ?? "--"} | ROS ${reading.rosUmol?.toFixed(1) ?? "--"}`,
      }
    : null;
  return {
    readingsBySession: { ...state.readingsBySession, [sid]: nextList },
    kineticsBySession: { ...state.kineticsBySession, [sid]: nextKinList },
    readingsByWound: isActive ? { ...state.readingsByWound, [wid]: nextList } : state.readingsByWound,
    kineticsByWound: isActive ? { ...state.kineticsByWound, [wid]: nextKinList } : state.kineticsByWound,
    // The wound stage follows only kinetics that the live view actually shows.
    wounds: isActive && kinetics && authoritativeReading
      ? state.wounds.map((w) =>
          w.id === wid ? { ...w, currentStage: kinetics.woundStage } : w,
        )
      : state.wounds,
    hexLogs: hexEntry ? [hexEntry, ...state.hexLogs].slice(0, 40) : state.hexLogs,
    liveTick: state.liveTick + 1,
  };
}

function mergeActiveSession(
  state: TelemetryState,
  session: MonitoringSession,
  patch: PatchRecord,
  event?: CareEvent,
): Partial<TelemetryState> {
  const { woundId, id, patchId } = session;
  if (
    !id ||
    !session.deviceId ||
    !patchId ||
    session.status !== "ACTIVE" ||
    patch.id !== patchId ||
    !state.wounds.some((w) => w.id === woundId)
  )
    return {};
  // A session the server already closed never reopens (stale frame or replayed response).
  if (state.sessions.some((s) => s.id === id && s.status === "CLOSED")) return {};
  const old = state.sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
  // Ignore a delayed HTTP response or replayed frame from an earlier rotation.
  if (
    old &&
    (id < old.id ||
      (id === old.id &&
        old.serverTime &&
        session.serverTime &&
        Date.parse(session.serverTime) < Date.parse(old.serverTime)))
  )
    return {};
  // A duplicate delivery must not restart the elapsed interval of the same snapshot.
  if (
    old?.id === id &&
    old.serverTime &&
    old.serverTime === session.serverTime &&
    old.remainingSeconds === session.remainingSeconds &&
    old.effectiveUsedSeconds === session.effectiveUsedSeconds
  ) {
    session = { ...session, syncedAtMs: old.syncedAtMs };
  }
  const careEventsByWound =
    event?.id && event.woundId === woundId
      ? {
          ...state.careEventsByWound,
          [woundId]: [
            event,
            ...(state.careEventsByWound[woundId] ?? []).filter((e) => e.id !== event.id),
          ],
        }
      : state.careEventsByWound;
  const sessions = [
    ...state.sessions
      .filter((s) => s.id !== id)
      .map((s) =>
        s.id === old?.id
          ? {
              ...s,
              status: "CLOSED" as const,
              endedAt: session.startedAt,
              endReason: "PATCH_CHANGE" as const,
            }
          : s,
      ),
    session,
  ];
  return {
    sessions,
    patches: [
      ...state.patches
        .filter((p) => p.id !== patchId)
        .map((p) => (p.id === old?.patchId ? { ...p, status: "REPLACED" as const } : p)),
      { ...patch, status: "IN_USE" },
    ],
    careEventsByWound,
    // A new patch starts from its own (empty) cache and never inherits the old patch's readings.
    ...(old?.id !== id ? liveViewFor(state, woundId, sessions) : {}),
    liveTick: state.liveTick + 1,
  };
}

// The live view of a wound is exactly its ACTIVE session's cache (empty for a new patch).
function liveViewFor(state: TelemetryState, woundId: number, sessions: MonitoringSession[]) {
  const active = sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
  return {
    readingsByWound: {
      ...state.readingsByWound,
      [woundId]: active ? state.readingsBySession[active.id] ?? [] : [],
    },
    kineticsByWound: {
      ...state.kineticsByWound,
      [woundId]: active ? state.kineticsBySession[active.id] ?? [] : [],
    },
  };
}

// Merge a server session list without ever reviving a closed session or leaving two ACTIVE ones.
function mergeServerSessions(
  current: MonitoringSession[],
  incoming: MonitoringSession[],
): MonitoringSession[] {
  const byId = new Map(current.map((s) => [s.id, s]));
  for (const next of incoming) {
    const prev = byId.get(next.id);
    if (prev?.status === "CLOSED" && next.status === "ACTIVE") continue;
    // An older snapshot (out-of-order response) must not roll back countdown or cumulative release.
    if (
      prev?.status === "ACTIVE" &&
      next.status === "ACTIVE" &&
      prev.serverTime &&
      next.serverTime &&
      Date.parse(next.serverTime) < Date.parse(prev.serverTime)
    ) {
      continue;
    }
    byId.set(
      next.id,
      prev
        ? {
            ...prev,
            ...next,
            patchSn: next.patchSn ?? prev.patchSn,
            deviceUid: next.deviceUid ?? prev.deviceUid,
          }
        : next,
    );
  }
  const merged = [...byId.values()];
  const newestActive = new Map<number, MonitoringSession>();
  for (const s of merged) {
    const top = newestActive.get(s.woundId);
    if (s.status === "ACTIVE" && (!top || s.id > top.id)) newestActive.set(s.woundId, s);
  }
  return merged.map((s) => {
    const top = newestActive.get(s.woundId);
    if (s.status !== "ACTIVE" || !top || top.id === s.id) return s;
    return {
      ...s,
      status: "CLOSED" as const,
      endedAt: top.startedAt,
      endReason: "PATCH_CHANGE" as const,
    };
  });
}

// Merge by id and restore chronological order, so a late REST response never drops newer WS frames.
function mergeTelemetry<T extends { id: number }>(
  existing: T[],
  incoming: T[],
  timeOf: (item: T) => string,
): T[] {
  const byId = new Map<number, T>();
  for (const item of existing) byId.set(item.id, item);
  for (const item of incoming) byId.set(item.id, item);
  const time = (item: T) => {
    const parsed = Date.parse(timeOf(item));
    return Number.isFinite(parsed) ? parsed : 0;
  };
  return [...byId.values()].sort((a, b) => time(a) - time(b) || a.id - b.id);
}

export const useTelemetryStore = create<TelemetryState>((set, get) => ({
  wsConnected: USE_MOCK_DATA,
  ...initialClinicalData(),

  resetClinicalData: () => {
    loadVersion++;
    historyLoads.clear();
    get().disconnectWebSocket();
    set(initialClinicalData());
    useUiStore.setState({ selectedWoundId: 0, alertSheetOpen: false });
  },

  hydrateFromBackend: async (token, role) => {
    if (USE_MOCK_DATA) return;
    const version = ++loadVersion;
    set({ hydrating: true, hydrated: false, hydrateError: null });
    try {
      const bundle = await fetchBootstrapData(token, role);
      if (version !== loadVersion) return;
      const hexLogs: HexFrameLogEntry[] = [];
      for (const w of bundle.wounds) {
        const list = bundle.readingsByWound[w.id] ?? [];
        const session = bundle.sessions.find((s) => s.woundId === w.id && s.status === "ACTIVE");
        const device = bundle.devices.find((d) => d.id === session?.deviceId);
        for (const r of list.slice(-6)) {
          if (!r.rawHexFrame) continue;
          hexLogs.push({
            id: `hex-db-${r.id}`,
            woundId: w.id,
            timestamp: r.recordedAt,
            deviceUid: device?.deviceUid ?? "设备编号未提供",
            seqNo: r.seqNo,
            hexFrame: r.rawHexFrame,
            crcValid: true,
            dedupStatus: "ACCEPTED",
            qualityStatus: r.qualityStatus,
            summary: `pH ${r.phValue?.toFixed(2) ?? "--"} | ROS ${r.rosUmol?.toFixed(1) ?? "--"}`,
          });
        }
      }
      hexLogs.sort((a, b) => (a.timestamp < b.timestamp ? 1 : -1));
      set({
        ...bundle,
        hexLogs: hexLogs.slice(0, 40),
        hydrated: true,
        hydrating: false,
        liveTick: get().liveTick + 1,
      });
    } catch {
      if (version !== loadVersion) return;
      set({
        ...initialClinicalData(),
        hydrateError: "临床监测数据加载失败，请检查网络连接后重试。",
      });
    }
  },

  connectWebSocket: (token) => {
    if (USE_MOCK_DATA) return;
    get().disconnectWebSocket();
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/api/v1/ws/telemetry?token=${encodeURIComponent(token)}`;
    try {
      const ws = new WebSocket(url);
      activeWs = ws;
      ws.onopen = () => {
        if (activeWs !== ws) return;
        set({ wsConnected: true });
        wsPingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send("ping");
        }, 25000);
      };
      ws.onclose = () => {
        if (activeWs !== ws) return;
        set({ wsConnected: false });
        if (wsPingTimer !== null) {
          window.clearInterval(wsPingTimer);
          wsPingTimer = null;
        }
      };
      ws.onerror = () => {
        if (activeWs === ws) set({ wsConnected: false });
      };
      ws.onmessage = (evt) => {
        if (activeWs !== ws || !get().hydrated) return;
        try {
          const msg = JSON.parse(String(evt.data)) as {
            event?: string;
            wound_id?: number;
            patient_id?: number;
            data?: Record<string, unknown>;
          };
          if (!msg.event || !msg.data) return;

          if (msg.event === "session_updated" && msg.wound_id) {
            const wound = get().wounds.find(w => w.id === msg.wound_id);
            if (!wound || (msg.patient_id != null && wound.patientId !== msg.patient_id)) return;
            const session = mapSession(msg.data.session as Record<string, unknown>);
            if (session.woundId !== wound.id) return;
            const raw = msg.data.patch as Record<string, unknown>;
            if (raw.id !== session.patchId || typeof raw.patch_sn !== "string" || !raw.patch_sn) return;
            const known = get().patches.find(p => p.id === session.patchId);
            const patch: PatchRecord = raw.batch_no ? mapPatch(raw) : {
              ...known,
              id: session.patchId,
              patchSn: raw.patch_sn,
              status: "IN_USE",
              shelfLifeHours: session.shelfLifeHours ?? known?.shelfLifeHours ?? 72,
              expiresAt: known?.expiresAt ?? null,
            };
            const event = msg.data.care_event
              ? mapCareEvent({
                  wound_id: wound.id,
                  session_id: session.id,
                  operator_name: session.isSimulated ? "演示系统" : "医护人员",
                  ...(msg.data.care_event as Record<string, unknown>),
                }) : undefined;
            set(state => mergeActiveSession(state, session, patch, event));
            // The frame carries only the new session; pull the list so the closed one gets its server record.
            void get().refreshWoundSessions(wound.id).catch(() => undefined);
          } else if (msg.event === "telemetry" && msg.wound_id) {
            const wid = Number(msg.wound_id);
            const rawReading = (msg.data.reading as Record<string, unknown> | undefined) ?? msg.data;
            const mapped = mapReading({ ...rawReading, kinetics: msg.data.kinetics ?? rawReading.kinetics });
            const deviceUid = String(msg.data.device_uid ?? "设备编号未提供");
            set((state) => appendReading(state, wid, mapped, deviceUid));
          } else if (msg.event === "alert" || msg.event === "sos") {
            const alert = mapAlert({
              ...msg.data,
              wound_id: msg.data.wound_id ?? msg.wound_id,
              patient_id: msg.data.patient_id ?? msg.patient_id,
            });
            // Never insert a phantom id=0 alert that cannot be acknowledged.
            if (
              !isValidAlertRecord(alert) ||
              (msg.wound_id != null && alert.woundId !== msg.wound_id)
            ) return;
            const knownWound = get().wounds.find((wound) => wound.id === alert.woundId);
            if (msg.patient_id != null && knownWound && knownWound.patientId !== msg.patient_id) return;
            const knownPatient = knownWound
              ? get().patients.find((patient) => patient.id === knownWound.patientId)
              : undefined;
            if (knownWound && knownPatient) {
              alert.patientName ||= knownPatient.name;
              alert.patientCode ||= knownPatient.patientCode;
              alert.woundSite ||= knownWound.woundSite;
            }
            set((state) => ({
              alerts: [alert, ...state.alerts.filter((a) => a.id !== alert.id)],
              liveTick: state.liveTick + 1,
            }));
          } else if (msg.event === "alert_updated") {
            const updated = mapAlert(msg.data);
            if (!isValidAlertRecord(updated)) return;
            // The broker can echo our own update before the PATCH response arrives.
            if (get().pendingAlerts[updated.id] === updated.status) return;
            set((state) => ({
              alerts: state.alerts.map((a) =>
                a.id === updated.id && a.woundId === updated.woundId && a.status !== "RESOLVED"
                  ? updated : a,
              ),
              liveTick: state.liveTick + 1,
            }));
          }
        } catch {
          // ignore malformed frames
        }
      };
    } catch {
      set({ wsConnected: false });
    }
  },

  disconnectWebSocket: () => {
    if (wsPingTimer !== null) {
      window.clearInterval(wsPingTimer);
      wsPingTimer = null;
    }
    if (activeWs) {
      activeWs.close();
      activeWs = null;
    }
    set({ wsConnected: false });
  },

  setAutoStreamEnabled: async (enabled, woundId) => {
    if (USE_MOCK_DATA) {
      set({ autoStreamEnabled: enabled });
      return;
    }
    const state = get();
    const session = state.sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
    const device = state.devices.find((d) => d.id === session?.deviceId);
    if (state.streamBusy || !device?.deviceUid) throw new Error("无法切换当前设备的推送状态");
    const version = loadVersion;
    set({ streamBusy: true });
    try {
      const streamDevices = await toggleSimulatorStreamApi(enabled ? "start" : "stop", woundId, device.deviceUid);
      if (version === loadVersion) set({ streamDevices, autoStreamEnabled: streamDevices.length > 0 });
    } finally {
      if (version === loadVersion) set({ streamBusy: false });
    }
  },

  tickLiveTelemetry: () => {
    if (!USE_MOCK_DATA) return;
    const state = get();
    const nextReadings = { ...state.readingsByWound };
    const nextKinetics = { ...state.kineticsByWound };
    const nextSessionReadings = { ...state.readingsBySession };
    const nextSessionKinetics = { ...state.kineticsBySession };
    const nextHexLogs = [...state.hexLogs];

    for (const wound of state.wounds) {
      const session = state.sessions.find(
        (s) => s.woundId === wound.id && s.status === "ACTIVE",
      );
      if (!session) continue;
      const device = state.devices.find((d) => d.id === session.deviceId);
      if (!device || !device.isOnline) continue;

      const list = nextReadings[wound.id] ?? [];
      const prevValid = [...list].reverse().find((r) => r.qualityStatus !== "INVALID");
      if (!prevValid) continue;

      const jitter = (scale: number) => (Math.random() - 0.48) * scale;
      const ph = Number(
        Math.min(8.6, Math.max(5.6, (prevValid.phValue ?? 7.0) + jitter(0.06))).toFixed(2),
      );
      const ros = Number(
        Math.min(480, Math.max(12, (prevValid.rosUmol ?? 80) + jitter(11))).toFixed(1),
      );
      const glucose = Number(
        Math.min(22, Math.max(3.8, (prevValid.glucoseMmol ?? 7.0) + jitter(0.35))).toFixed(2),
      );
      const temp = Number(
        Math.min(39.4, Math.max(34.5, (prevValid.tempC ?? 36.8) + jitter(0.12))).toFixed(2),
      );
      const conductivity = Number(
        Math.min(18, Math.max(2.2, (prevValid.conductivityMs ?? 7.5) + jitter(0.4))).toFixed(2),
      );

      const humidity = Number(conductivityToHumidity(conductivity).toFixed(1));
      const raw = physicalToRawElectrochemical({ ph, ros, glucose, conductivity });
      const seqNo = (list[list.length - 1]?.seqNo ?? 100) + 1;
      const nowIso = new Date().toISOString();
      const hexFrame = encodeTelemetryHexFrame({
        seqNo,
        phOcpMv: raw.rawPhOcpMv,
        glucoseNa: raw.rawGlucoseNa,
        rosDpvNa: raw.rawRosDpvNa,
        ideImpedanceOhm: raw.rawIdeImpedanceOhm,
        tempC: temp,
        batteryPct: device.batteryPct,
        batteryMv: device.batteryMv,
        chrgMuxFlags: device.chargingState === "CHARGING" ? 0x05 : 0x01,
      });

      const condSuspect = device.muxChannelHealth.ide !== "OK";
      const metricQuality: MetricQualityMap = {
        ph: "VALID",
        ros: "VALID",
        glucose: "VALID",
        temp: "VALID",
        humidity: "VALID",
        conductivity: condSuspect ? "SUSPECT" : "VALID",
      };
      const qualityStatus: QualityStatus = condSuspect ? "SUSPECT" : "VALID";

      nextReadingId += 1;
      const reading: SensorReading = {
        id: nextReadingId,
        sessionId: session.id,
        seqNo,
        recordedAt: nowIso,
        phValue: ph,
        rosUmol: ros,
        glucoseMmol: glucose,
        tempC: temp,
        humidityPct: humidity,
        conductivityMs: conductivity,
        rawPhOcpMv: raw.rawPhOcpMv,
        rawGlucoseNa: raw.rawGlucoseNa,
        rawRosDpvNa: raw.rawRosDpvNa,
        rawIdeImpedanceOhm: raw.rawIdeImpedanceOhm,
        rawHexFrame: hexFrame,
        unfilteredRosUmol: Number((ros + (Math.random() - 0.5) * 32).toFixed(1)),
        unfilteredPhValue: Number((ph + (Math.random() - 0.5) * 0.24).toFixed(2)),
        dataSource: prevValid.dataSource,
        calibrationVersion: "cal-ad5940-v1.2",
        qualityStatus,
        metricQuality,
        qualityFlags: condSuspect ? ["IDE_IMPEDANCE_DRIFT_HIGH_Z"] : [],
      };

      const kin = computeKineticsModel({ ph, ros, glucose, temp, humidity, conductivity });
      nextKineticsId += 1;
      const assessment: KineticsAssessment = {
        id: nextKineticsId,
        readingId: reading.id,
        sessionId: session.id,
        modelVersion: MODEL_VERSION,
        ...kin,
        assessedAt: nowIso,
      };

      nextReadings[wound.id] = [...list.slice(-71), reading];
      nextKinetics[wound.id] = [...(nextKinetics[wound.id] ?? []).slice(-71), assessment];
      nextSessionReadings[session.id] = [...(nextSessionReadings[session.id] ?? []).slice(-71), reading];
      nextSessionKinetics[session.id] = [...(nextSessionKinetics[session.id] ?? []).slice(-71), assessment];

      if (wound.id === 201 || wound.id === 202) {
        nextHexLogs.unshift({
          id: `hex-live-${reading.id}`,
          timestamp: nowIso,
          deviceUid: device.deviceUid,
          seqNo,
          hexFrame,
          crcValid: true,
          dedupStatus: "ACCEPTED",
          qualityStatus,
          latencyMs: 11 + Math.floor(Math.random() * 14),
          summary: `pH ${ph.toFixed(2)} | ROS ${ros.toFixed(1)} | T ${temp.toFixed(2)}°C`,
        });
      }
    }

    set({
      readingsByWound: nextReadings,
      kineticsByWound: nextKinetics,
      readingsBySession: nextSessionReadings,
      kineticsBySession: nextSessionKinetics,
      hexLogs: nextHexLogs.slice(0, 40),
      liveTick: state.liveTick + 1,
    });
  },

  injectSimulatedReading: async (input) => {
    const state = get();
    const wound = state.wounds.find((w) => w.id === input.woundId);
    if (!wound) throw new Error("请选择创面");
    const patient = state.patients.find((p) => p.id === wound.patientId);
    const session = state.sessions.find((s) => s.woundId === wound.id && s.status === "ACTIVE");
    const device = state.devices.find((d) => d.id === session?.deviceId);
    if (!session || !device) throw new Error("当前创面没有可用的监测设备");
    if (!USE_MOCK_DATA) {
      const { ph, ros, glucose, temp, humidity, conductivity } = input;
      const result = await injectSimulatorApi({
        woundId: wound.id,
        ideControl: input.ideControl,
        customMetrics: { ph, ros, glucose, temp, humidity, conductivity },
        injectSuspect: input.faultSuspect,
        injectBadCrc: input.faultCrcFail,
      });
      if (result.deduplicated) return { accepted: false, reason: "重复数据，未新增记录。" };
      const { reading, kinetics } = result;
      if (!result.accepted || !reading?.id || reading.sessionId !== session.id) {
        throw new Error("无法确认仿真数据");
      }
      set((current) => appendReading(current, wound.id, { reading, kinetics }, device.deviceUid));
      return { accepted: true, reason: "仿真数据已由服务器接收。" };
    }

    const list = state.readingsByWound[wound.id] ?? [];
    const seqNo = (list[list.length - 1]?.seqNo ?? 200) + 1;
    const nowIso = new Date().toISOString();

    const raw = physicalToRawElectrochemical({
      ph: input.ph,
      ros: input.ros,
      glucose: input.glucose,
      conductivity: input.conductivity,
    });
    const hexFrame = encodeTelemetryHexFrame({
      seqNo,
      phOcpMv: raw.rawPhOcpMv,
      glucoseNa: raw.rawGlucoseNa,
      rosDpvNa: raw.rawRosDpvNa,
      ideImpedanceOhm: raw.rawIdeImpedanceOhm,
      tempC: input.temp,
      batteryPct: device.batteryPct,
      batteryMv: device.batteryMv,
      chrgMuxFlags: input.faultSuspect ? 0x11 : 0x01,
      corruptCrc: input.faultCrcFail,
    });

    if (input.faultCrcFail) {
      const rejectedEntry: HexFrameLogEntry = {
        id: `hex-crc-${Date.now()}`,
        timestamp: nowIso,
        deviceUid: device.deviceUid,
        seqNo,
        hexFrame,
        crcValid: false,
        dedupStatus: "CRC_REJECTED_422",
        qualityStatus: "INVALID",
        latencyMs: 6,
        summary: "HTTP 422 · CRC16-MODBUS 校验失败，已拦截丢弃（不入库/不触发告警）",
      };
      set({ hexLogs: [rejectedEntry, ...state.hexLogs].slice(0, 40) });
      return {
        accepted: false,
        reason: "HTTP 422: CRC16-MODBUS 校验失败，非法帧已被质控门禁拦截",
        hexEntry: rejectedEntry,
      };
    }

    const metricQuality: MetricQualityMap = {
      ph: "VALID",
      ros: "VALID",
      glucose: "VALID",
      temp: "VALID",
      humidity: "VALID",
      conductivity: input.faultSuspect ? "SUSPECT" : "VALID",
    };
    const qualityStatus: QualityStatus = input.faultSuspect ? "SUSPECT" : "VALID";

    nextReadingId += 1;
    const reading: SensorReading = {
      id: nextReadingId,
      sessionId: session?.id ?? 501,
      seqNo,
      recordedAt: nowIso,
      phValue: input.ph,
      rosUmol: input.ros,
      glucoseMmol: input.glucose,
      tempC: input.temp,
      humidityPct: input.humidity,
      conductivityMs: input.conductivity,
      rawPhOcpMv: raw.rawPhOcpMv,
      rawGlucoseNa: raw.rawGlucoseNa,
      rawRosDpvNa: raw.rawRosDpvNa,
      rawIdeImpedanceOhm: raw.rawIdeImpedanceOhm,
      rawHexFrame: hexFrame,
      unfilteredRosUmol: Number((input.ros + 22.4).toFixed(1)),
      unfilteredPhValue: Number((input.ph + 0.17).toFixed(2)),
      dataSource: "SIMULATOR",
      calibrationVersion: "cal-ad5940-v1.2",
      qualityStatus,
      metricQuality,
      qualityFlags: input.faultSuspect
        ? ["ELECTRODE_CONTACT_HIGH_Z: 模拟电极接触不良，电导率标记待核验"]
        : [],
    };

    const kin = computeKineticsModel(input);
    nextKineticsId += 1;
    const assessment: KineticsAssessment = {
      id: nextKineticsId,
      readingId: reading.id,
      sessionId: session?.id ?? 501,
      modelVersion: MODEL_VERSION,
      ...kin,
      assessedAt: nowIso,
    };

    const newAlerts = [...state.alerts];
    if (kin.riskScore >= 75 || input.ros >= 350 || input.ph >= 8.0) {
      nextAlertId += 1;
      newAlerts.unshift({
        id: nextAlertId,
        woundId: wound.id,
        patientName: patient?.name ?? "演示患者",
        patientCode: patient?.patientCode ?? wound.woundCode,
        woundSite: wound.woundSite,
        sessionId: session?.id ?? 501,
        readingId: reading.id,
        alertType: "THRESHOLD",
        severity: "CRITICAL",
        metricName: input.ros >= 350 ? "ros" : "ph",
        metricValue:
          input.ros >= 350
            ? `${input.ros.toFixed(1)} μmol/L`
            : `${input.ph.toFixed(2)} pH`,
        thresholdDesc:
          input.scenarioLabel
            ? `场景注入：${input.scenarioLabel}`
            : "超过临床高危阈值",
        title: `${wound.woundSite} 微环境突破高危阈值`,
        recommendation:
          "建议立即核查创面感染体征，4% LACS 已自动切换至高响应释药区间，必要时进行清创与换药评估。",
        status: "OPEN",
        acknowledgedByUserId: null,
        acknowledgedByName: null,
        acknowledgedAt: null,
        createdAt: nowIso,
        resolvedAt: null,
      });
    }

    const hexEntry: HexFrameLogEntry = {
      id: `hex-sim-${reading.id}`,
      timestamp: nowIso,
      deviceUid: device.deviceUid,
      seqNo,
      hexFrame,
      crcValid: true,
      dedupStatus: "ACCEPTED",
      qualityStatus,
      latencyMs: 12,
      summary: `${input.scenarioLabel ? `[${input.scenarioLabel}] ` : ""}pH ${input.ph.toFixed(2)} | ROS ${input.ros.toFixed(1)} | 风险 ${kin.riskScore}`,
    };

    set({
      readingsByWound: {
        ...state.readingsByWound,
        [wound.id]: [...list.slice(-71), reading],
      },
      kineticsByWound: {
        ...state.kineticsByWound,
        [wound.id]: [...(state.kineticsByWound[wound.id] ?? []).slice(-71), assessment],
      },
      readingsBySession: {
        ...state.readingsBySession,
        [session.id]: [...(state.readingsBySession[session.id] ?? []).slice(-71), reading],
      },
      kineticsBySession: {
        ...state.kineticsBySession,
        [session.id]: [...(state.kineticsBySession[session.id] ?? []).slice(-71), assessment],
      },
      wounds: state.wounds.map((w) =>
        w.id === wound.id ? { ...w, currentStage: kin.woundStage } : w,
      ),
      alerts: newAlerts,
      hexLogs: [hexEntry, ...state.hexLogs].slice(0, 40),
      liveTick: state.liveTick + 1,
    });

    return {
      accepted: true,
      reason: `帧 #${seqNo} CRC-16 通过，已入库并完成 Kalman + LACS/ZFMs 推演`,
      hexEntry,
    };
  },

  injectScenario: (woundId, scenario) => {
    const preset = SCENARIO_PRESETS[scenario];
    return get().injectSimulatedReading({
      woundId,
      ph: preset.ph,
      ros: preset.ros,
      glucose: preset.glucose,
      temp: preset.temp,
      humidity: preset.humidity,
      conductivity: preset.conductivity,
      scenarioLabel: preset.label,
    });
  },

  acknowledgeAlert: (alertId) => changeAlertStatus(alertId, "ACKNOWLEDGED"),
  resolveAlert: (alertId) => changeAlertStatus(alertId, "RESOLVED"),

  submitPatientSos: async ({ woundId, symptomTags, note }) => {
    if (!USE_MOCK_DATA) {
      const alert = await triggerSosApi(woundId, symptomTags, note);
      if (!alert.id || alert.woundId !== woundId || alert.alertType !== "SOS") {
        throw new Error("求助回执不匹配");
      }
      set((state) => ({
        alerts: [alert, ...state.alerts.filter((a) => a.id !== alert.id)],
      }));
      return alert;
    }
    await new Promise((r) => setTimeout(r, 650));
    const state = get();
    const wound = state.wounds.find((w) => w.id === woundId) ?? state.wounds[3];
    const patient = state.patients.find((p) => p.id === wound.patientId);
    const session = state.sessions.find(
      (s) => s.woundId === wound.id && s.status === "ACTIVE",
    );
    const nowIso = new Date().toISOString();
    nextAlertId += 1;
    const alert: AlertRecord = {
      id: nextAlertId,
      woundId: wound.id,
      patientName: patient?.name ?? "患者",
      patientCode: patient?.patientCode ?? wound.woundCode,
      woundSite: wound.woundSite,
      sessionId: session?.id ?? 504,
      readingId: null,
      alertType: "SOS",
      severity: "CRITICAL",
      metricName: "sos",
      metricValue: symptomTags.length > 0 ? symptomTags.join(" / ") : "紧急人工呼叫",
      thresholdDesc: "患者移动端一键 SOS 紧急呼救",
      title: `患者 ${patient?.name ?? ""} 发起紧急 SOS 求助`,
      recommendation:
        note?.trim() ||
        `主诉症状：${symptomTags.join("、") || "创面突发不适"}。请立即电话回访并评估来院处置。`,
      status: "OPEN",
      symptomTags,
      acknowledgedByUserId: null,
      acknowledgedByName: null,
      acknowledgedAt: null,
      createdAt: nowIso,
      resolvedAt: null,
    };

    nextCareEventId += 1;
    const sosEvent: CareEvent = {
      id: nextCareEventId,
      woundId: wound.id,
      sessionId: session?.id ?? null,
      operatorName: patient?.name ?? "患者本人",
      operatorRole: "PATIENT",
      eventType: "SOS_RESPONSE",
      title: "患者发起一键 SOS 紧急求助",
      detail: `症状标签：${symptomTags.join("、") || "无附带标签"}${note ? `；补充说明：${note}` : ""}`,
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
  },

  addWoundMeasurement: async (woundId, entry) => {
    // Only confirmed measurements belong on the clinical timeline.
    const item = USE_MOCK_DATA
      ? { ...entry, id: ++nextMeasurementId, woundId }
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
          id: ++nextCareEventId,
          woundId,
          sessionId: get().sessions.find(
            (s) => s.woundId === woundId && s.status === "ACTIVE",
          )?.id ?? null,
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

  refreshActiveSessions: async () => {
    if (useAuthStore.getState().user?.role !== "DOCTOR") throw new Error("仅医护人员可管理演示");
    const version = loadVersion;
    const before = get().sessions;
    const { sessions, patches } = await fetchActivePatchSessionsApi();
    if (version !== loadVersion) return;
    const changed = sessions.filter(s => !before.some(old => old.id === s.id));
    set(state => {
      let next = state;
      for (const session of sessions) {
        const patch = patches.find(p => p.id === session.patchId);
        if (!patch) throw new Error("未取得当前贴片资料");
        next = { ...next, ...mergeActiveSession(next, session, patch) };
      }
      return next;
    });
    await Promise.all(changed.map(async session => {
      const events = await fetchCareEventsApi(session.woundId);
      if (events.some(e => e.woundId !== session.woundId)) throw new Error("护理记录归属不一致");
      if (version !== loadVersion || !get().sessions.some(s => s.id === session.id && s.status === "ACTIVE")) return;
      set(state => ({ careEventsByWound: { ...state.careEventsByWound, [session.woundId]: events } }));
    }));
    // Sync the full list (with the server's CLOSED record of the replaced patch) for rotated wounds.
    await Promise.all(changed.map(session => get().refreshWoundSessions(session.woundId)));
  },

  replacePatchSession: async (woundId, patchId, detail) => {
    const { sessions, patches } = get();
    const old = sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
    const patch = patches.find((p) => p.id === patchId && p.status === "UNUSED");
    if (USE_MOCK_DATA || !old || !patch || old.patchId === patchId) {
      throw new Error("请核对当前监测会话与贴片库存");
    }

    const session = await createMonitoringSessionApi({
      woundId, deviceId: old.deviceId, patchId, detail,
    });
    if (
      !session.id || session.id === old.id || session.status !== "ACTIVE" ||
      session.woundId !== woundId || session.deviceId !== old.deviceId ||
      session.patchId !== patchId || session.patchSn !== patch.patchSn
    ) throw new Error("返回的监测会话与所选贴片不一致");

    // The POST has committed. A failed timeline refresh must never repeat the replacement.
    set(state => mergeActiveSession(state, session, patch));
    await get().refreshPatchEvents(woundId, session.id);
  },

  refreshPatchEvents: async (woundId, sessionId) => {
    const events = await fetchCareEventsApi(woundId);
    if (
      events.some((event) => event.woundId !== woundId) ||
      !events.some((event) => event.sessionId === sessionId && event.eventType === "PATCH_CHANGE")
    ) throw new Error("尚未取得本次更换记录");
    if (!get().sessions.some((s) => s.id === sessionId && s.status === "ACTIVE")) return;
    set((state) => ({
      careEventsByWound: { ...state.careEventsByWound, [woundId]: events },
    }));
  },

  refreshWoundSessions: async (woundId) => {
    if (USE_MOCK_DATA) return;
    const version = loadVersion;
    let listed: MonitoringSession[];
    try {
      listed = await fetchWoundSessionsApi(woundId);
    } catch (error) {
      if (!isMissingSessionsRoute(error)) throw error;
      if (version === loadVersion) set({ sessionHistoryAvailable: false });
      return;
    }
    if (version !== loadVersion) return;
    if (listed.some((s) => s.woundId !== woundId)) throw new Error("会话与创面归属不一致");
    set((state) => {
      if (!state.wounds.some((w) => w.id === woundId)) return state;
      const sessions = mergeServerSessions(state.sessions, listed);
      return {
        ...state,
        sessions,
        sessionHistoryAvailable: true,
        ...liveViewFor(state, woundId, sessions),
        liveTick: state.liveTick + 1,
      };
    });
  },

  loadSessionHistory: async (woundId, sessionId, force = false) => {
    const version = loadVersion;
    if (!get().sessions.some((s) => s.id === sessionId && s.woundId === woundId)) return;
    if (USE_MOCK_DATA) {
      set((state) => ({
        historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "ready" },
      }));
      return;
    }
    const status = get().historyStatusBySession[sessionId];
    if (!force && (status === "ready" || status === "loading")) return;
    const key = `${version}:${woundId}:${sessionId}`;
    const pending = historyLoads.get(key);
    if (pending) return pending;
    set((state) => ({
      historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "loading" },
    }));
    const task = (async () => {
      try {
        const { readings, kinetics } = await fetchSessionReadingsApi(woundId, sessionId);
        if (version !== loadVersion) return;
        set((state) => {
          const nextReadings = mergeTelemetry(
            state.readingsBySession[sessionId] ?? [],
            readings,
            (r) => r.recordedAt,
          );
          const nextKinetics = mergeTelemetry(
            state.kineticsBySession[sessionId] ?? [],
            kinetics,
            (k) => k.assessedAt,
          );
          const isActive = state.sessions.some(
            (s) => s.id === sessionId && s.woundId === woundId && s.status === "ACTIVE",
          );
          return {
            readingsBySession: { ...state.readingsBySession, [sessionId]: nextReadings },
            kineticsBySession: { ...state.kineticsBySession, [sessionId]: nextKinetics },
            ...(isActive
              ? {
                  readingsByWound: { ...state.readingsByWound, [woundId]: nextReadings },
                  kineticsByWound: { ...state.kineticsByWound, [woundId]: nextKinetics },
                }
              : {}),
            historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "ready" },
          };
        });
      } catch {
        if (version !== loadVersion) return;
        set((state) => ({
          historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "error" },
        }));
      } finally {
        historyLoads.delete(key);
      }
    })();
    historyLoads.set(key, task);
    return task;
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
}));

async function changeAlertStatus(alertId: number, status: "ACKNOWLEDGED" | "RESOLVED") {
  const { getState, setState } = useTelemetryStore;
  const { alerts, pendingAlerts } = getState();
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

  const version = loadVersion;
  setState({ pendingAlerts: { ...pendingAlerts, [alertId]: status } });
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
    if (version !== loadVersion) return;
    setState((state) => ({
      alerts: state.alerts.map((a) => a.id === alertId && a.status !== "RESOLVED" ? updated : a),
    }));
  } finally {
    if (version === loadVersion) {
      const pending = { ...getState().pendingAlerts };
      delete pending[alertId];
      setState({ pendingAlerts: pending });
    }
  }
}

function isValidAlertRecord(alert: AlertRecord): boolean {
  return (
    Number.isSafeInteger(alert.id) &&
    alert.id > 0 &&
    Number.isSafeInteger(alert.woundId) &&
    alert.woundId > 0 &&
    Number.isSafeInteger(alert.sessionId) &&
    alert.sessionId > 0
  );
}

// Reset synchronously, before React can render a new account with the old records.
useAuthStore.subscribe((next, previous) => {
  if (next.user !== previous.user || next.token !== previous.token) {
    useTelemetryStore.getState().resetClinicalData();
  }
});
