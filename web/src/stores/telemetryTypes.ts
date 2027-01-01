/** Shared types, simulator presets, and slice contracts for the single telemetry store. */

import type {
  AiReport,
  AlertRecord,
  CareEvent,
  CareEventType,
  DeviceRecord,
  HexFrameLogEntry,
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

export interface InjectionResult {
  accepted: boolean;
  reason: string;
  hexEntry?: HexFrameLogEntry;
}

export interface TelemetryDataState {
  wsConnected: boolean;
  hydrated: boolean;
  hydrating: boolean;
  hydrateError: string | null;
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
}

export interface TelemetryState extends TelemetryDataState {
  resetClinicalData: () => void;
  hydrateFromBackend: (token: string, role: UserRole) => Promise<void>;
  connectWebSocket: (token: string) => void;
  disconnectWebSocket: () => void;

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

export type TelemetrySet = (
  partial:
    | Partial<TelemetryState>
    | ((state: TelemetryState) => Partial<TelemetryState> | TelemetryState),
) => void;

export type TelemetryGet = () => TelemetryState;

export interface TelemetryRuntimeContext {
  getLoadVersion: () => number;
  historyLoads: Map<string, Promise<void>>;
  nextId: (kind: "reading" | "kinetics" | "alert" | "careEvent" | "measurement") => number;
}
