/** Live telemetry stream control, mock tick generator, and simulator injection slice. */

import {
  computeKineticsModel,
  encodeTelemetryHexFrame,
  physicalToRawElectrochemical,
} from "@/api/hexProtocol";
import { MODEL_VERSION } from "@/api/mockData";
import { injectSimulatorApi, toggleSimulatorStreamApi, USE_MOCK_DATA } from "@/api/service";
import type {
  DeviceRecord,
  HexFrameLogEntry,
  KineticsAssessment,
  MetricQualityMap,
  MonitoringSession,
  PatientRecord,
  QualityStatus,
  SensorReading,
  WoundRecord,
} from "@/api/types";
import { appendReading } from "@/stores/telemetryReducers";
import {
  conductivityToHumidity,
  SCENARIO_PRESETS,
  type InjectionResult,
  type InjectReadingInput,
  type TelemetryGet,
  type TelemetryRuntimeContext,
  type TelemetrySet,
  type TelemetryState,
} from "@/stores/telemetryTypes";

type LiveSlice = Pick<
  TelemetryState,
  "setAutoStreamEnabled" | "tickLiveTelemetry" | "injectSimulatedReading" | "injectScenario"
>;

function createMockTickSample(
  wound: WoundRecord,
  session: MonitoringSession,
  device: DeviceRecord,
  list: SensorReading[],
  ctx: TelemetryRuntimeContext,
): { reading: SensorReading; assessment: KineticsAssessment; hexEntry: HexFrameLogEntry | null } | null {
  const prevValid = [...list].reverse().find((r) => r.qualityStatus !== "INVALID");
  if (!prevValid) return null;

  const jitter = (scale: number) => (Math.random() - 0.48) * scale;
  const ph = Number(Math.min(8.6, Math.max(5.6, (prevValid.phValue ?? 7.0) + jitter(0.06))).toFixed(2));
  const ros = Number(Math.min(480, Math.max(12, (prevValid.rosUmol ?? 80) + jitter(11))).toFixed(1));
  const glucose = Number(Math.min(22, Math.max(3.8, (prevValid.glucoseMmol ?? 7.0) + jitter(0.35))).toFixed(2));
  const temp = Number(Math.min(39.4, Math.max(34.5, (prevValid.tempC ?? 36.8) + jitter(0.12))).toFixed(2));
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

  const reading: SensorReading = {
    id: ctx.nextId("reading"),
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
  const assessment: KineticsAssessment = {
    id: ctx.nextId("kinetics"),
    readingId: reading.id,
    sessionId: session.id,
    modelVersion: MODEL_VERSION,
    ...kin,
    assessedAt: nowIso,
  };

  const hexEntry =
    wound.id === 201 || wound.id === 202
      ? {
          id: `hex-live-${reading.id}`,
          timestamp: nowIso,
          deviceUid: device.deviceUid,
          seqNo,
          hexFrame,
          crcValid: true,
          dedupStatus: "ACCEPTED" as const,
          qualityStatus,
          latencyMs: 11 + Math.floor(Math.random() * 14),
          summary: `pH ${ph.toFixed(2)} | ROS ${ros.toFixed(1)} | T ${temp.toFixed(2)}°C`,
        }
      : null;

  return { reading, assessment, hexEntry };
}

function buildMockThresholdAlert(
  input: InjectReadingInput,
  wound: WoundRecord,
  patient: PatientRecord | undefined,
  session: MonitoringSession,
  reading: SensorReading,
  nowIso: string,
  ctx: TelemetryRuntimeContext,
) {
  return {
    id: ctx.nextId("alert"),
    woundId: wound.id,
    patientName: patient?.name ?? "演示患者",
    patientCode: patient?.patientCode ?? wound.woundCode,
    woundSite: wound.woundSite,
    sessionId: session.id,
    readingId: reading.id,
    alertType: "THRESHOLD" as const,
    severity: "CRITICAL" as const,
    metricName: input.ros >= 350 ? ("ros" as const) : ("ph" as const),
    metricValue: input.ros >= 350 ? `${input.ros.toFixed(1)} μmol/L` : `${input.ph.toFixed(2)} pH`,
    thresholdDesc: input.scenarioLabel ? `场景注入：${input.scenarioLabel}` : "超过临床高危阈值",
    title: `${wound.woundSite} 微环境突破高危阈值`,
    recommendation:
      "建议立即核查创面感染体征，4% LACS 已自动切换至高响应释药区间，必要时进行清创与换药评估。",
    status: "OPEN" as const,
    acknowledgedByUserId: null,
    acknowledgedByName: null,
    acknowledgedAt: null,
    createdAt: nowIso,
    resolvedAt: null,
  };
}

function injectMockReading(
  state: TelemetryState,
  input: InjectReadingInput,
  wound: WoundRecord,
  patient: PatientRecord | undefined,
  session: MonitoringSession,
  device: DeviceRecord,
  set: TelemetrySet,
  ctx: TelemetryRuntimeContext,
): InjectionResult {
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
  const reading: SensorReading = {
    id: ctx.nextId("reading"),
    sessionId: session.id,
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
  const assessment: KineticsAssessment = {
    id: ctx.nextId("kinetics"),
    readingId: reading.id,
    sessionId: session.id,
    modelVersion: MODEL_VERSION,
    ...kin,
    assessedAt: nowIso,
  };

  const newAlerts = [...state.alerts];
  if (kin.riskScore >= 75 || input.ros >= 350 || input.ph >= 8.0) {
    newAlerts.unshift(buildMockThresholdAlert(input, wound, patient, session, reading, nowIso, ctx));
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
    readingsByWound: { ...state.readingsByWound, [wound.id]: [...list.slice(-71), reading] },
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
    wounds: state.wounds.map((w) => (w.id === wound.id ? { ...w, currentStage: kin.woundStage } : w)),
    alerts: newAlerts,
    hexLogs: [hexEntry, ...state.hexLogs].slice(0, 40),
    liveTick: state.liveTick + 1,
  });

  return {
    accepted: true,
    reason: `帧 #${seqNo} CRC-16 通过，已入库并完成 Kalman + LACS/ZFMs 推演`,
    hexEntry,
  };
}

export function createLiveSlice(
  set: TelemetrySet,
  get: TelemetryGet,
  ctx: TelemetryRuntimeContext,
): LiveSlice {
  return {
    setAutoStreamEnabled: async (enabled, woundId) => {
      if (USE_MOCK_DATA) {
        set({ autoStreamEnabled: enabled });
        return;
      }
      const state = get();
      const session = state.sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
      const device = state.devices.find((d) => d.id === session?.deviceId);
      if (state.streamBusy || !device?.deviceUid) throw new Error("无法切换当前设备的推送状态");
      const version = ctx.getLoadVersion();
      set({ streamBusy: true });
      try {
        const streamDevices = await toggleSimulatorStreamApi(
          enabled ? "start" : "stop",
          woundId,
          device.deviceUid,
        );
        if (version === ctx.getLoadVersion()) {
          set({ streamDevices, autoStreamEnabled: streamDevices.length > 0 });
        }
      } finally {
        if (version === ctx.getLoadVersion()) set({ streamBusy: false });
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
        const session = state.sessions.find((s) => s.woundId === wound.id && s.status === "ACTIVE");
        const device = session ? state.devices.find((d) => d.id === session.deviceId) : undefined;
        if (!session || !device?.isOnline) continue;
        const list = nextReadings[wound.id] ?? [];
        const sample = createMockTickSample(wound, session, device, list, ctx);
        if (!sample) continue;
        nextReadings[wound.id] = [...list.slice(-71), sample.reading];
        nextKinetics[wound.id] = [...(nextKinetics[wound.id] ?? []).slice(-71), sample.assessment];
        nextSessionReadings[session.id] = [
          ...(nextSessionReadings[session.id] ?? []).slice(-71),
          sample.reading,
        ];
        nextSessionKinetics[session.id] = [
          ...(nextSessionKinetics[session.id] ?? []).slice(-71),
          sample.assessment,
        ];
        if (sample.hexEntry) nextHexLogs.unshift(sample.hexEntry);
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

      return injectMockReading(state, input, wound, patient, session, device, set, ctx);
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
  };
}
