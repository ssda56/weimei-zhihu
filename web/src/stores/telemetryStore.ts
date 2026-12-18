import { create } from "zustand";
import {
  computeKineticsModel,
  encodeTelemetryHexFrame,
  physicalToRawElectrochemical,
} from "@/api/hexProtocol";
import { mapAlert, mapReading } from "@/api/mappers";
import {
  createCareEventApi,
  createMeasurementApi,
  createMonitoringSessionApi,
  fetchBootstrapData,
  injectSimulatorApi,
  toggleSimulatorStreamApi,
  triggerSosApi,
  updateAlertStatusApi,
  USE_MOCK_DATA,
} from "@/api/service";
import { useUiStore } from "@/stores/uiStore";
import {
  generateInitialAiReports,
  generateInitialSeries,
  INITIAL_ALERTS,
  INITIAL_CARE_EVENTS,
  INITIAL_DEVICES,
  INITIAL_KNOWLEDGE_DOCS,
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
  KnowledgeDocument,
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

const SCENARIO_PRESETS: Record<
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
    ros: 34.0,
    glucose: 5.8,
    temp: 36.4,
    humidity: 63.5,
    conductivity: 5.2,
  },
  MRSA_INFECTION: {
    label: "MRSA 细菌感染恶化",
    ph: 8.24,
    ros: 428.0,
    glucose: 9.4,
    temp: 38.55,
    humidity: 88.0,
    conductivity: 15.6,
  },
  DIABETIC_OXIDATIVE: {
    label: "糖尿病高糖氧化应激",
    ph: 7.76,
    ros: 292.0,
    glucose: 18.4,
    temp: 37.72,
    humidity: 79.0,
    conductivity: 12.1,
  },
  LACS_THERAPY_RESPONSE: {
    label: "贴片响应给药好转",
    ph: 7.04,
    ros: 88.5,
    glucose: 7.4,
    temp: 36.85,
    humidity: 68.0,
    conductivity: 7.1,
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
  faultSuspect?: boolean;
  faultCrcFail?: boolean;
  scenarioLabel?: string;
}

interface TelemetryState {
  wsConnected: boolean;
  hydrated: boolean;
  hydrating: boolean;
  hydrateError: string | null;
  resetClinicalData: () => void;
  autoStreamEnabled: boolean;
  patients: PatientRecord[];
  wounds: WoundRecord[];
  devices: DeviceRecord[];
  patches: PatchRecord[];
  sessions: MonitoringSession[];
  readingsByWound: Record<number, SensorReading[]>;
  kineticsByWound: Record<number, KineticsAssessment[]>;
  measurementsByWound: Record<number, WoundMeasurement[]>;
  careEventsByWound: Record<number, CareEvent[]>;
  aiReportsByWound: Record<number, AiReport[]>;
  alerts: AlertRecord[];
  knowledgeDocs: KnowledgeDocument[];
  hexLogs: HexFrameLogEntry[];
  /** Monotonic tick counter incremented on live pushes */
  liveTick: number;

  // Backend integration actions
  hydrateFromBackend: (token: string, role: UserRole) => Promise<void>;
  connectWebSocket: (token: string) => void;
  disconnectWebSocket: () => void;

  // Actions
  setAutoStreamEnabled: (enabled: boolean) => void;
  tickLiveTelemetry: () => void;
  injectSimulatedReading: (input: InjectReadingInput) => {
    accepted: boolean;
    reason: string;
    hexEntry: HexFrameLogEntry;
  };
  injectScenario: (woundId: number, scenario: SimulatorScenario) => {
    accepted: boolean;
    reason: string;
    hexEntry: HexFrameLogEntry;
  };
  acknowledgeAlert: (alertId: number, operatorUserId: number, operatorName: string) => void;
  resolveAlert: (alertId: number) => void;
  submitPatientSos: (params: {
    woundId: number;
    symptomTags: string[];
    note?: string;
    simulateFailure?: boolean;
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
  replacePatchSession: (
    woundId: number,
    patchSn: string,
    batchNo: string,
    operatorName: string,
  ) => void;
  addAiReport: (woundId: number, report: AiReport) => void;
  addKnowledgeDoc: (doc: KnowledgeDocument) => void;
}

function initialClinicalData() {
  const seed = USE_MOCK_DATA ? generateInitialSeries() : null;
  return {
    hydrated: USE_MOCK_DATA,
    hydrating: false,
    hydrateError: null,
    autoStreamEnabled: USE_MOCK_DATA,
    patients: USE_MOCK_DATA ? INITIAL_PATIENTS : [],
    wounds: USE_MOCK_DATA ? INITIAL_WOUNDS : [],
    devices: USE_MOCK_DATA ? INITIAL_DEVICES : [],
    patches: USE_MOCK_DATA ? INITIAL_PATCHES : [],
    sessions: USE_MOCK_DATA ? INITIAL_SESSIONS : [],
    readingsByWound: seed?.readingsByWound ?? {},
    kineticsByWound: seed?.kineticsByWound ?? {},
    measurementsByWound: USE_MOCK_DATA ? INITIAL_MEASUREMENTS : {},
    careEventsByWound: USE_MOCK_DATA ? INITIAL_CARE_EVENTS : {},
    aiReportsByWound: seed ? generateInitialAiReports(seed.readingsByWound, seed.kineticsByWound) : {},
    alerts: USE_MOCK_DATA ? INITIAL_ALERTS : [],
    knowledgeDocs: USE_MOCK_DATA ? INITIAL_KNOWLEDGE_DOCS : [],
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
let nextSessionId = 600;
let nextPatchId = 500;

let activeWs: WebSocket | null = null;
let wsPingTimer: number | null = null;

export const useTelemetryStore = create<TelemetryState>((set, get) => ({
  wsConnected: USE_MOCK_DATA,
  ...initialClinicalData(),

  resetClinicalData: () => {
    loadVersion++;
    get().disconnectWebSocket();
    set(initialClinicalData());
    useUiStore.setState({ selectedWoundId: USE_MOCK_DATA ? 201 : 0, alertSheetOpen: false });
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
            timestamp: r.recordedAt,
            deviceUid: device?.deviceUid ?? `DEV-${session?.deviceId ?? w.id}`,
            seqNo: r.seqNo,
            hexFrame: r.rawHexFrame,
            crcValid: true,
            dedupStatus: "ACCEPTED",
            qualityStatus: r.qualityStatus,
            latencyMs: 14,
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
      if (bundle.wounds.length > 0) {
        const curId = useUiStore.getState().selectedWoundId;
        if (!bundle.wounds.some((w) => w.id === curId)) {
          useUiStore.getState().setSelectedWoundId(bundle.wounds[0].id);
        }
      }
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
            data?: Record<string, unknown>;
          };
          if (!msg.event || !msg.data) return;

          if (msg.event === "telemetry" && msg.wound_id) {
            const wid = Number(msg.wound_id);
            const rawReading = (msg.data.reading as Record<string, unknown> | undefined) ?? msg.data;
            const mapped = mapReading({ ...rawReading, kinetics: msg.data.kinetics ?? rawReading.kinetics });
            set((state) => {
              const prevList = state.readingsByWound[wid] ?? [];
              if (prevList.some((r) => r.id === mapped.reading.id)) return state;
              const prevKin = state.kineticsByWound[wid] ?? [];
              const nextKinList = mapped.kinetics ? [...prevKin.slice(-119), mapped.kinetics] : prevKin;
              const hexEntry: HexFrameLogEntry | null = mapped.reading.rawHexFrame
                ? {
                    id: `hex-ws-${mapped.reading.id}`,
                    timestamp: mapped.reading.recordedAt,
                    deviceUid: String(msg.data?.device_uid ?? `DEV-${wid}`),
                    seqNo: mapped.reading.seqNo,
                    hexFrame: mapped.reading.rawHexFrame,
                    crcValid: true,
                    dedupStatus: "ACCEPTED",
                    qualityStatus: mapped.reading.qualityStatus,
                    latencyMs: 12,
                    summary: `pH ${mapped.reading.phValue?.toFixed(2) ?? "--"} | ROS ${mapped.reading.rosUmol?.toFixed(1) ?? "--"}`,
                  }
                : null;
              return {
                readingsByWound: {
                  ...state.readingsByWound,
                  [wid]: [...prevList.slice(-119), mapped.reading],
                },
                kineticsByWound: {
                  ...state.kineticsByWound,
                  [wid]: nextKinList,
                },
                wounds: mapped.kinetics
                  ? state.wounds.map((w) =>
                      w.id === wid ? { ...w, currentStage: mapped.kinetics!.woundStage } : w,
                    )
                  : state.wounds,
                hexLogs: hexEntry ? [hexEntry, ...state.hexLogs].slice(0, 40) : state.hexLogs,
                liveTick: state.liveTick + 1,
              };
            });
          } else if (msg.event === "alert" || msg.event === "sos") {
            const alert = mapAlert(msg.data);
            set((state) => ({
              alerts: [alert, ...state.alerts.filter((a) => a.id !== alert.id)],
              liveTick: state.liveTick + 1,
            }));
          } else if (msg.event === "alert_updated") {
            const updated = mapAlert(msg.data);
            set((state) => ({
              alerts: state.alerts.map((a) => (a.id === updated.id ? updated : a)),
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

  setAutoStreamEnabled: (enabled) => {
    set({ autoStreamEnabled: enabled });
    if (!USE_MOCK_DATA) {
      const wid = useUiStore.getState().selectedWoundId;
      void toggleSimulatorStreamApi(enabled ? "start" : "stop", wid).catch(() => {});
    }
  },

  tickLiveTelemetry: () => {
    if (!USE_MOCK_DATA) return;
    const state = get();
    const nextReadings = { ...state.readingsByWound };
    const nextKinetics = { ...state.kineticsByWound };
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
      const humidity = Number(
        Math.min(96, Math.max(35, (prevValid.humidityPct ?? 68) + jitter(1.4))).toFixed(1),
      );
      const conductivity = Number(
        Math.min(18, Math.max(2.2, (prevValid.conductivityMs ?? 7.5) + jitter(0.4))).toFixed(2),
      );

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
      hexLogs: nextHexLogs.slice(0, 40),
      liveTick: state.liveTick + 1,
    });
  },

  injectSimulatedReading: (input) => {
    const state = get();
    const wound = state.wounds.find((w) => w.id === input.woundId) ?? state.wounds[0];
    const patient = state.patients.find((p) => p.id === wound.patientId);
    const session = state.sessions.find(
      (s) => s.woundId === wound.id && s.status === "ACTIVE",
    );
    const device =
      state.devices.find((d) => d.id === session?.deviceId) ?? state.devices[0];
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
      wounds: state.wounds.map((w) =>
        w.id === wound.id ? { ...w, currentStage: kin.woundStage } : w,
      ),
      alerts: newAlerts,
      hexLogs: [hexEntry, ...state.hexLogs].slice(0, 40),
      liveTick: state.liveTick + 1,
    });

    if (!USE_MOCK_DATA) {
      void injectSimulatorApi({
        woundId: wound.id,
        deviceUid: device.deviceUid,
        customMetrics: {
          ph: input.ph,
          ros: input.ros,
          glucose: input.glucose,
          temp: input.temp,
          humidity: input.humidity,
          conductivity: input.conductivity,
        },
        injectSuspect: input.faultSuspect,
        injectBadCrc: input.faultCrcFail,
      }).catch(() => {});
    }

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

  acknowledgeAlert: (alertId, operatorUserId, operatorName) => {
    const nowIso = new Date().toISOString();
    set((state) => ({
      alerts: state.alerts.map((a) =>
        a.id === alertId
          ? {
              ...a,
              status: "ACKNOWLEDGED",
              acknowledgedByUserId: operatorUserId,
              acknowledgedByName: operatorName,
              acknowledgedAt: nowIso,
            }
          : a,
      ),
    }));
    if (!USE_MOCK_DATA) {
      void updateAlertStatusApi(alertId, "ACKNOWLEDGED")
        .then((updated) =>
          set((state) => ({
            alerts: state.alerts.map((a) => (a.id === updated.id ? updated : a)),
          })),
        )
        .catch(() => {});
    }
  },

  resolveAlert: (alertId) => {
    const nowIso = new Date().toISOString();
    set((state) => ({
      alerts: state.alerts.map((a) =>
        a.id === alertId
          ? {
              ...a,
              status: "RESOLVED",
              resolvedAt: nowIso,
            }
          : a,
      ),
    }));
    if (!USE_MOCK_DATA) {
      void updateAlertStatusApi(alertId, "RESOLVED")
        .then((updated) =>
          set((state) => ({
            alerts: state.alerts.map((a) => (a.id === updated.id ? updated : a)),
          })),
        )
        .catch(() => {});
    }
  },

  submitPatientSos: async ({ woundId, symptomTags, note, simulateFailure }) => {
    if (simulateFailure) {
      await new Promise((r) => setTimeout(r, 450));
      throw new Error("网络连接中断，未能将 SOS 求助送达值班站，请重试或直接拨打科室电话。");
    }
    if (!USE_MOCK_DATA) {
      const alert = await triggerSosApi(woundId, symptomTags, note);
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

  replacePatchSession: (woundId, patchSn, batchNo, operatorName) => {
    const state = get();
    const nowIso = new Date().toISOString();
    const oldSession = state.sessions.find(
      (s) => s.woundId === woundId && s.status === "ACTIVE",
    );
    if (!USE_MOCK_DATA && oldSession) {
      const unusedPatch = state.patches.find((p) => p.status === "UNUSED");
      if (unusedPatch) {
        void createMonitoringSessionApi({
          woundId,
          deviceId: oldSession.deviceId,
          patchId: unusedPatch.id,
          detail: `更换贴片 ${unusedPatch.patchSn}（批次 ${unusedPatch.batchNo}）`,
        }).catch(() => {});
      }
    }

    nextPatchId += 1;
    const newPatch: PatchRecord = {
      id: nextPatchId,
      patchSn,
      batchNo,
      patchModel: "CHRONIC",
      lacsGraftingPct: 4.0,
      zfmsLoadingUgMl: 150.0,
      shelfLifeHours: 72,
      status: "IN_USE",
      manufacturedAt: nowIso.slice(0, 10),
      expiresAt: "2027-06-18",
    };

    nextSessionId += 1;
    const newSession: MonitoringSession = {
      id: nextSessionId,
      woundId,
      deviceId: oldSession?.deviceId ?? 301,
      patchId: newPatch.id,
      status: "ACTIVE",
      startedAt: nowIso,
      endedAt: null,
      endReason: null,
      cumulativeLacsReleasePct: 0.0,
    };

    nextCareEventId += 1;
    const changeEvent: CareEvent = {
      id: nextCareEventId,
      woundId,
      sessionId: newSession.id,
      operatorName,
      operatorRole: "DOCTOR",
      eventType: "PATCH_CHANGE",
      title: `更换智能贴片 ${patchSn}（开启新会话 #${newSession.id}）`,
      detail: `已原子关闭旧会话 #${oldSession?.id ?? "-"}，旧贴片置为 REPLACED，启用批次 ${batchNo} 新贴片。`,
      occurredAt: nowIso,
    };

    set({
      patches: [
        ...state.patches.map((p) =>
          p.id === oldSession?.patchId ? { ...p, status: "REPLACED" as const } : p,
        ),
        newPatch,
      ],
      sessions: [
        ...state.sessions.map((s) =>
          s.id === oldSession?.id
            ? { ...s, status: "CLOSED" as const, endedAt: nowIso, endReason: "PATCH_CHANGE" as const }
            : s,
        ),
        newSession,
      ],
      careEventsByWound: {
        ...state.careEventsByWound,
        [woundId]: [changeEvent, ...(state.careEventsByWound[woundId] ?? [])],
      },
    });
  },

  addAiReport: (woundId, report) => {
    set((state) => ({
      aiReportsByWound: {
        ...state.aiReportsByWound,
        [woundId]: [report, ...(state.aiReportsByWound[woundId] ?? [])],
      },
    }));
  },

  addKnowledgeDoc: (doc) => {
    set((state) => ({
      knowledgeDocs: [doc, ...state.knowledgeDocs],
    }));
  },
}));

// Reset synchronously, before React can render a new account with the old records.
useAuthStore.subscribe((next, previous) => {
  if (next.user !== previous.user || next.token !== previous.token) {
    useTelemetryStore.getState().resetClinicalData();
  }
});
