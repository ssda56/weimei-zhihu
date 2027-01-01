import { create } from "zustand";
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
} from "@/api/mockData";
import { fetchBootstrapData, USE_MOCK_DATA, type BootstrapBundle } from "@/api/service";
import type { HexFrameLogEntry, KineticsAssessment, SensorReading } from "@/api/types";
import { useAuthStore } from "@/stores/authStore";
import { createClinicalSlice } from "@/stores/telemetryClinicalSlice";
import { createLiveSlice } from "@/stores/telemetryLiveSlice";
import { createSessionSlice } from "@/stores/telemetrySessionSlice";
import type { TelemetryRuntimeContext, TelemetryState } from "@/stores/telemetryTypes";
import { createTelemetryWsController } from "@/stores/telemetryWs";
import { useUiStore } from "@/stores/uiStore";

export {
  conductivityToHumidity,
  humidityToConductivity,
  SCENARIO_PRESETS,
  type InjectReadingInput,
} from "@/stores/telemetryTypes";

function emptyClinicalData() {
  return {
    hydrated: false,
    hydrating: false,
    hydrateError: null,
    autoStreamEnabled: false,
    streamDevices: [],
    streamBusy: false,
    pendingAlerts: {},
    patients: [],
    wounds: [],
    devices: [],
    patches: [],
    sessions: [],
    readingsByWound: {},
    kineticsByWound: {},
    readingsBySession: {},
    kineticsBySession: {},
    historyStatusBySession: {},
    sessionHistoryAvailable: true,
    measurementsByWound: {},
    careEventsByWound: {},
    aiReportsByWound: {},
    alerts: [],
    hexLogs: [],
    liveTick: 0,
  };
}

function initialClinicalData() {
  if (!USE_MOCK_DATA) return emptyClinicalData();
  const seed = generateInitialSeries();
  const readingsBySession: Record<number, SensorReading[]> = {};
  const kineticsBySession: Record<number, KineticsAssessment[]> = {};
  for (const list of Object.values(seed.readingsByWound)) {
    for (const r of list) (readingsBySession[r.sessionId] ??= []).push(r);
  }
  for (const list of Object.values(seed.kineticsByWound)) {
    for (const k of list) (kineticsBySession[k.sessionId] ??= []).push(k);
  }
  return {
    ...emptyClinicalData(),
    hydrated: true,
    autoStreamEnabled: true,
    patients: INITIAL_PATIENTS,
    wounds: INITIAL_WOUNDS,
    devices: INITIAL_DEVICES,
    patches: INITIAL_PATCHES,
    sessions: INITIAL_SESSIONS,
    readingsByWound: seed.readingsByWound,
    kineticsByWound: seed.kineticsByWound,
    readingsBySession,
    kineticsBySession,
    measurementsByWound: INITIAL_MEASUREMENTS,
    careEventsByWound: INITIAL_CARE_EVENTS,
    aiReportsByWound: generateInitialAiReports(seed.readingsByWound, seed.kineticsByWound),
    alerts: INITIAL_ALERTS,
    hexLogs: seed.hexLogs,
  };
}

function buildBootstrapHexLogs(bundle: BootstrapBundle): HexFrameLogEntry[] {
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
  return hexLogs.slice(0, 40);
}

// A superseded load must never restore a previous account's data or error.
let loadVersion = 0;
const idCounters = {
  reading: 9000,
  kinetics: 19000,
  alert: 1200,
  careEvent: 2000,
  measurement: 1500,
};

const runtimeCtx: TelemetryRuntimeContext = {
  getLoadVersion: () => loadVersion,
  historyLoads: new Map<string, Promise<void>>(),
  nextId: (kind) => {
    idCounters[kind] += 1;
    return idCounters[kind];
  },
};

const wsController = createTelemetryWsController();

export const useTelemetryStore = create<TelemetryState>((set, get) => ({
  wsConnected: USE_MOCK_DATA,
  ...initialClinicalData(),

  resetClinicalData: () => {
    loadVersion += 1;
    runtimeCtx.historyLoads.clear();
    wsController.disconnect(set);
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
      set({
        ...bundle,
        hexLogs: buildBootstrapHexLogs(bundle),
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
    wsController.connect(token, get, set);
  },

  disconnectWebSocket: () => {
    wsController.disconnect(set);
  },

  ...createLiveSlice(set, get, runtimeCtx),
  ...createSessionSlice(set, get, runtimeCtx),
  ...createClinicalSlice(set, get, runtimeCtx),
}));

// Reset synchronously, before React can render a new account with the old records.
useAuthStore.subscribe((next, previous) => {
  if (next.user !== previous.user || next.token !== previous.token) {
    useTelemetryStore.getState().resetClinicalData();
  }
});
