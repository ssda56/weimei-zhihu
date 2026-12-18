import {
  computeKineticsModel,
  encodeTelemetryHexFrame,
  physicalToRawElectrochemical,
} from "@/api/hexProtocol";
import type {
  AiChartSpec,
  AiReport,
  AlertRecord,
  CareEvent,
  DataSource,
  DeviceRecord,
  HexFrameLogEntry,
  KineticsAssessment,
  KnowledgeDocument,
  LiteratureCitation,
  MetricQualityMap,
  MonitoringSession,
  PatientRecord,
  PatchRecord,
  QualityStatus,
  RagSearchHit,
  SensorReading,
  VerificationResult,
  VerificationStatus,
  WoundMeasurement,
  WoundRecord,
} from "@/api/types";

export const MODEL_VERSION = "lacs-zfms-v1.0";

function hoursAgoIso(hoursAgo: number): string {
  const d = new Date(Date.now() - hoursAgo * 3600 * 1000);
  return d.toISOString();
}

export const INITIAL_PATIENTS: PatientRecord[] = [
  {
    id: 101,
    patientCode: "WM-2026-0101",
    name: "陈志强",
    age: 64,
    gender: "男",
    ward: "内分泌创面病区",
    bedNo: "A-12",
    baselineGlucose: 11.8,
    attendingDoctor: "林舒言 副主任医师",
    careMode: "CLINICAL",
    departmentPhone: "021-64041990 转 312",
    emergencyContact: "陈晓明（家属）138-0013-8821",
    status: "ACTIVE",
    notes: "2型糖尿病史11年，右足底 Wagner 2 级溃疡，佩戴微酶智护慢性贴片监测中。",
  },
  {
    id: 102,
    patientCode: "WM-2026-0102",
    name: "周慧兰",
    age: 57,
    gender: "女",
    ward: "普外术后监护区",
    bedNo: "B-05",
    baselineGlucose: 6.4,
    attendingDoctor: "林舒言 副主任医师",
    careMode: "CLINICAL",
    departmentPhone: "021-64041990 转 208",
    emergencyContact: "周涛（家属）139-1620-4410",
    status: "ACTIVE",
    notes: "结直肠术后第 6 天，腹部切口疑似早期 MRSA 定植，需密切关注 ROS 与局部温度。",
  },
  {
    id: 103,
    patientCode: "WM-2026-0103",
    name: "赵国栋",
    age: 73,
    gender: "男",
    ward: "老年康复科",
    bedNo: "C-08",
    baselineGlucose: 7.1,
    attendingDoctor: "陆明远 主治医师",
    careMode: "CLINICAL",
    departmentPhone: "021-64041990 转 415",
    emergencyContact: "赵芳（家属）137-0192-7730",
    status: "ACTIVE",
    notes: "骶尾部 III 期压疮，渗出液偏多，已更换 4% LACS 响应贴片第 2 周期。",
  },
  {
    id: 104,
    patientCode: "WM-2026-0104",
    name: "李婉清",
    age: 48,
    gender: "女",
    ward: "居家随访组",
    bedNo: "居家-03",
    baselineGlucose: 6.1,
    attendingDoctor: "林舒言 副主任医师",
    careMode: "HOME_CARE",
    departmentPhone: "021-64041990 转 312",
    emergencyContact: "王凯（家属）136-8190-2219",
    status: "ACTIVE",
    notes: "骨科术后小腿切口居家康复，微环境指标整体趋稳，按医嘱周四复诊换药。",
  },
  {
    id: 105,
    patientCode: "WM-2026-0105",
    name: "孙建军",
    age: 61,
    gender: "男",
    ward: "创面修复中心",
    bedNo: "A-04",
    baselineGlucose: 9.6,
    attendingDoctor: "陆明远 主治医师",
    careMode: "CLINICAL",
    departmentPhone: "021-64041990 转 312",
    emergencyContact: "孙丽（家属）135-6421-9083",
    status: "ACTIVE",
    notes: "耐药铜绿假单胞菌感染小腿溃疡，正在观察 ZFMs POD 活性抗菌与 LACS 响应释药效果。",
  },
  {
    id: 106,
    patientCode: "WM-2026-0106",
    name: "吴秀英",
    age: 69,
    gender: "女",
    ward: "内分泌创面病区",
    bedNo: "A-19",
    baselineGlucose: 8.2,
    attendingDoctor: "林舒言 副主任医师",
    careMode: "CLINICAL",
    departmentPhone: "021-64041990 转 312",
    emergencyContact: "吴晨（家属）139-0182-5567",
    status: "ACTIVE",
    notes: "左踝静脉性合并糖尿病创面，当前已进入增殖修复期，蓝牙离线重连待检。",
  },
];

export const INITIAL_WOUNDS: WoundRecord[] = [
  {
    id: 201,
    patientId: 101,
    woundCode: "WND-DFU-01",
    woundType: "DIABETIC_FOOT",
    woundSite: "右足底第一跖骨区",
    initialAreaCm2: 6.4,
    currentStage: "INFLAMMATION",
    nextDressingDueAt: hoursAgoIso(-18),
    status: "ACTIVE",
    onsetDate: "2026-11-28",
    notes: "血糖波动伴高 ROS，已启动 4% LACS 三响应智能贴片连续监测。",
    todayValidCoveragePct: 94,
    todayObjectiveSummary:
      "今日近 12h pH 维持在 7.42–7.68 偏碱区间，ROS 较昨日峰值回落 14.2%，创面温度 37.38°C，总体呈高糖炎症缓降态势。",
    forecastEligible: true,
    predictedHealingDays: 19,
    predictedHealingRangeDays: [16, 23],
    modelVersion: MODEL_VERSION,
  },
  {
    id: 202,
    patientId: 102,
    woundCode: "WND-SSI-02",
    woundType: "POST_OP_SSI",
    woundSite: "下腹正中术后切口",
    initialAreaCm2: 4.8,
    currentStage: "INFECTION",
    nextDressingDueAt: hoursAgoIso(-4),
    status: "ACTIVE",
    onsetDate: "2026-12-12",
    notes: "近 6h pH 升至 8.12 且 ROS 突破 395 μmol/L，高度提示局部感染恶化风险。",
    todayValidCoveragePct: 98,
    todayObjectiveSummary:
      "今日 pH 升高至 8.12，ROS 与电导率显著抬升，局部温度 38.45°C，请及时联系主管医护评估换药。",
    forecastEligible: true,
    predictedHealingDays: 26,
    predictedHealingRangeDays: [22, 31],
    modelVersion: MODEL_VERSION,
  },
  {
    id: 203,
    patientId: 103,
    woundCode: "WND-PU-03",
    woundType: "PRESSURE_ULCER",
    woundSite: "骶尾部正中",
    initialAreaCm2: 8.2,
    currentStage: "INFLAMMATION",
    nextDressingDueAt: hoursAgoIso(-26),
    status: "ACTIVE",
    onsetDate: "2026-11-20",
    notes: "渗出液湿润度偏高 (84%)，电导率电极曾触发轻度接触待核验标记。",
    todayValidCoveragePct: 88,
    todayObjectiveSummary:
      "今日渗出液湿润度 83.6% 偏高，pH 7.36，温度 37.18°C，建议维持定时翻身减压与渗出液观察。",
    forecastEligible: true,
    predictedHealingDays: 24,
    predictedHealingRangeDays: [20, 29],
    modelVersion: MODEL_VERSION,
  },
  {
    id: 204,
    patientId: 104,
    woundCode: "WND-HOM-04",
    woundType: "POST_OP_SSI",
    woundSite: "左小腿外侧切口",
    initialAreaCm2: 3.6,
    currentStage: "PROLIFERATION",
    nextDressingDueAt: hoursAgoIso(-36),
    status: "ACTIVE",
    onsetDate: "2026-12-03",
    notes: "居家佩戴体验良好，五维微环境位于参考区间内，肉芽组织覆盖率稳步提升。",
    todayValidCoveragePct: 96,
    todayObjectiveSummary:
      "今日有效监测覆盖率 96%，pH 6.76、ROS 36.4 μmol/L、创面温度 36.42°C，五维指标均位于参考区间内。",
    forecastEligible: true,
    predictedHealingDays: 11,
    predictedHealingRangeDays: [9, 14],
    modelVersion: MODEL_VERSION,
  },
  {
    id: 205,
    patientId: 105,
    woundCode: "WND-MDR-05",
    woundType: "DRUG_RESISTANT",
    woundSite: "右小腿胫前溃疡",
    initialAreaCm2: 7.5,
    currentStage: "INFECTION",
    nextDressingDueAt: hoursAgoIso(-10),
    status: "ACTIVE",
    onsetDate: "2026-11-15",
    notes: "耐药菌定植创面，LACS 释药率保持 78%+ 高响应水平，观察 ZFMs POD 杀菌协同趋势。",
    todayValidCoveragePct: 91,
    todayObjectiveSummary:
      "今日 ROS 仍处于较高水平 (312 μmol/L)，但较 12h 前下降 9.5%，pH 7.86，温度 37.95°C。",
    forecastEligible: true,
    predictedHealingDays: 29,
    predictedHealingRangeDays: [24, 35],
    modelVersion: MODEL_VERSION,
  },
  {
    id: 206,
    patientId: 106,
    woundCode: "WND-DFU-06",
    woundType: "DIABETIC_FOOT",
    woundSite: "左外踝上方创面",
    initialAreaCm2: 4.1,
    currentStage: "REMODELING",
    nextDressingDueAt: hoursAgoIso(-48),
    status: "ACTIVE",
    onsetDate: "2026-11-10",
    notes: "微环境指标平稳，当前 BLE 中继设备离线 42 分钟，仅展示最近有效记录。",
    todayValidCoveragePct: 68,
    todayObjectiveSummary:
      "设备近 42 分钟处于离线状态，此前有效记录显示 pH 6.82、ROS 29.5 μmol/L，请检查蓝牙连接。",
    forecastEligible: false,
    predictedHealingDays: null,
    predictedHealingRangeDays: null,
    modelVersion: MODEL_VERSION,
  },
];

export const INITIAL_DEVICES: DeviceRecord[] = [
  {
    id: 301,
    deviceUid: "WM-ESP32S3-01",
    firmwareVersion: "v1.4.2-ad5940",
    commMode: "WIFI_MQTT",
    batteryPct: 84,
    batteryMv: 4048,
    chargingState: "DISCHARGING",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "OK" },
    sleepDutyCycle: "15s Active / 45s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.01),
    isOnline: true,
  },
  {
    id: 302,
    deviceUid: "WM-ESP32S3-02",
    firmwareVersion: "v1.4.2-ad5940",
    commMode: "WIFI_MQTT",
    batteryPct: 76,
    batteryMv: 3982,
    chargingState: "DISCHARGING",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "OK" },
    sleepDutyCycle: "15s Active / 45s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.01),
    isOnline: true,
  },
  {
    id: 303,
    deviceUid: "WM-ESP32S3-03",
    firmwareVersion: "v1.4.1-ad5940",
    commMode: "BLE_5_0",
    batteryPct: 62,
    batteryMv: 3895,
    chargingState: "DISCHARGING",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "HIGH_Z" },
    sleepDutyCycle: "20s Active / 40s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.02),
    isOnline: true,
  },
  {
    id: 304,
    deviceUid: "WM-ESP32S3-04",
    firmwareVersion: "v1.4.2-ad5940",
    commMode: "BLE_5_0",
    batteryPct: 91,
    batteryMv: 4112,
    chargingState: "FULL",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "OK" },
    sleepDutyCycle: "10s Active / 50s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.01),
    isOnline: true,
  },
  {
    id: 305,
    deviceUid: "WM-ESP32S3-05",
    firmwareVersion: "v1.4.2-ad5940",
    commMode: "WIFI_MQTT",
    batteryPct: 48,
    batteryMv: 3810,
    chargingState: "CHARGING",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "OK" },
    sleepDutyCycle: "15s Active / 45s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.01),
    isOnline: true,
  },
  {
    id: 306,
    deviceUid: "WM-ESP32S3-06",
    firmwareVersion: "v1.4.0-ad5940",
    commMode: "BLE_5_0",
    batteryPct: 29,
    batteryMv: 3715,
    chargingState: "DISCHARGING",
    muxChannelHealth: { glucose: "OK", ros: "OK", ph: "OK", ide: "OK" },
    sleepDutyCycle: "15s Active / 45s Light-Sleep",
    paryleneStatus: "INTACT",
    lastSeenAt: hoursAgoIso(0.7),
    isOnline: false,
  },
];

export const INITIAL_PATCHES: PatchRecord[] = [
  {
    id: 401,
    patchSn: "PATCH-2612-001",
    batchNo: "ISO13485-B2611A",
    patchModel: "CHRONIC",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-05",
    expiresAt: "2027-05-05",
  },
  {
    id: 402,
    patchSn: "PATCH-2612-002",
    batchNo: "ISO13485-B2611A",
    patchModel: "POST_OP",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-05",
    expiresAt: "2027-05-05",
  },
  {
    id: 403,
    patchSn: "PATCH-2612-003",
    batchNo: "ISO13485-B2611B",
    patchModel: "CHRONIC",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-12",
    expiresAt: "2027-05-12",
  },
  {
    id: 404,
    patchSn: "PATCH-2612-004",
    batchNo: "ISO13485-B2611B",
    patchModel: "DAILY",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-12",
    expiresAt: "2027-05-12",
  },
  {
    id: 405,
    patchSn: "PATCH-2612-005",
    batchNo: "ISO13485-B2611C",
    patchModel: "CHRONIC",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-18",
    expiresAt: "2027-05-18",
  },
  {
    id: 406,
    patchSn: "PATCH-2612-006",
    batchNo: "ISO13485-B2611C",
    patchModel: "CHRONIC",
    lacsGraftingPct: 4.0,
    zfmsLoadingUgMl: 150.0,
    shelfLifeHours: 72,
    status: "IN_USE",
    manufacturedAt: "2026-11-18",
    expiresAt: "2027-05-18",
  },
];

export const INITIAL_SESSIONS: MonitoringSession[] = [
  {
    id: 501,
    woundId: 201,
    deviceId: 301,
    patchId: 401,
    status: "ACTIVE",
    startedAt: hoursAgoIso(34),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 58.4,
  },
  {
    id: 502,
    woundId: 202,
    deviceId: 302,
    patchId: 402,
    status: "ACTIVE",
    startedAt: hoursAgoIso(22),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 79.2,
  },
  {
    id: 503,
    woundId: 203,
    deviceId: 303,
    patchId: 403,
    status: "ACTIVE",
    startedAt: hoursAgoIso(46),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 64.1,
  },
  {
    id: 504,
    woundId: 204,
    deviceId: 304,
    patchId: 404,
    status: "ACTIVE",
    startedAt: hoursAgoIso(28),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 29.6,
  },
  {
    id: 505,
    woundId: 205,
    deviceId: 305,
    patchId: 405,
    status: "ACTIVE",
    startedAt: hoursAgoIso(52),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 81.5,
  },
  {
    id: 506,
    woundId: 206,
    deviceId: 306,
    patchId: 406,
    status: "ACTIVE",
    startedAt: hoursAgoIso(61),
    endedAt: null,
    endReason: null,
    cumulativeLacsReleasePct: 33.8,
  },
  // Closed historical session for Wound 201 to demonstrate historical session switching
  {
    id: 500,
    woundId: 201,
    deviceId: 301,
    patchId: 401,
    status: "CLOSED",
    startedAt: hoursAgoIso(106),
    endedAt: hoursAgoIso(34),
    endReason: "PATCH_CHANGE",
    cumulativeLacsReleasePct: 84.6,
  },
];

interface SeedProfile {
  woundId: number;
  sessionId: number;
  deviceIdx: number;
  dataSource: DataSource;
  base: {
    ph: number;
    ros: number;
    glucose: number;
    temp: number;
    humidity: number;
    conductivity: number;
  };
  drift: {
    ph: number;
    ros: number;
    glucose: number;
    temp: number;
    humidity: number;
    conductivity: number;
  };
  /** Index where INVALID gap occurs (to visibly prove connectNulls: false) */
  gapIndex?: number;
  /** Whether conductivity has independent SUSPECT flag while humidity is VALID */
  conductivitySuspect?: boolean;
}

const SEED_PROFILES: SeedProfile[] = [
  {
    woundId: 201,
    sessionId: 501,
    deviceIdx: 0,
    dataSource: "HARDWARE_WIFI",
    base: { ph: 7.72, ros: 238, glucose: 13.4, temp: 37.55, humidity: 74, conductivity: 10.6 },
    drift: { ph: -0.22, ros: -56, glucose: -1.6, temp: -0.18, humidity: -4, conductivity: -1.4 },
    gapIndex: 28,
    conductivitySuspect: true,
  },
  {
    woundId: 202,
    sessionId: 502,
    deviceIdx: 1,
    dataSource: "SIMULATOR",
    base: { ph: 7.45, ros: 190, glucose: 7.1, temp: 37.4, humidity: 76, conductivity: 9.8 },
    drift: { ph: 0.68, ros: 218, glucose: 1.4, temp: 1.06, humidity: 11, conductivity: 5.5 },
    gapIndex: 18,
  },
  {
    woundId: 203,
    sessionId: 503,
    deviceIdx: 2,
    dataSource: "HARDWARE_BLE",
    base: { ph: 7.42, ros: 168, glucose: 7.6, temp: 37.28, humidity: 85, conductivity: 12.6 },
    drift: { ph: -0.06, ros: -18, glucose: -0.3, temp: -0.1, humidity: -1.4, conductivity: -0.4 },
    conductivitySuspect: true,
  },
  {
    woundId: 204,
    sessionId: 504,
    deviceIdx: 3,
    dataSource: "HARDWARE_BLE",
    base: { ph: 6.94, ros: 58, glucose: 6.2, temp: 36.68, humidity: 64, conductivity: 5.8 },
    drift: { ph: -0.18, ros: -22, glucose: -0.5, temp: -0.26, humidity: -2, conductivity: -0.9 },
  },
  {
    woundId: 205,
    sessionId: 505,
    deviceIdx: 4,
    dataSource: "SIMULATOR",
    base: { ph: 8.05, ros: 368, glucose: 10.6, temp: 38.12, humidity: 81, conductivity: 13.8 },
    drift: { ph: -0.19, ros: -56, glucose: -0.9, temp: -0.17, humidity: -3, conductivity: -1.1 },
    gapIndex: 35,
  },
  {
    woundId: 206,
    sessionId: 506,
    deviceIdx: 5,
    dataSource: "HARDWARE_BLE",
    base: { ph: 6.88, ros: 36, glucose: 7.4, temp: 36.45, humidity: 62, conductivity: 4.9 },
    drift: { ph: -0.06, ros: -6.5, glucose: -0.2, temp: -0.08, humidity: -1, conductivity: -0.3 },
  },
];

export function generateInitialSeries(): {
  readingsByWound: Record<number, SensorReading[]>;
  kineticsByWound: Record<number, KineticsAssessment[]>;
  hexLogs: HexFrameLogEntry[];
} {
  const readingsByWound: Record<number, SensorReading[]> = {};
  const kineticsByWound: Record<number, KineticsAssessment[]> = {};
  const hexLogs: HexFrameLogEntry[] = [];

  let readingIdCounter = 1000;
  let kineticsIdCounter = 5000;

  for (const prof of SEED_PROFILES) {
    const readings: SensorReading[] = [];
    const kinetics: KineticsAssessment[] = [];
    const device = INITIAL_DEVICES[prof.deviceIdx];
    const pointCount = 48; // 48 points across 48h (1h spacing) + dense tail

    for (let i = 0; i < pointCount; i += 1) {
      readingIdCounter += 1;
      const frac = i / (pointCount - 1);
      const wave = Math.sin(i * 0.62) * 0.5 + Math.cos(i * 0.29) * 0.35;
      const hoursAgo = (pointCount - 1 - i) * 0.75 + (prof.woundId === 206 ? 0.7 : 0);
      const recordedAt = hoursAgoIso(hoursAgo);

      const isGap = prof.gapIndex !== undefined && (i === prof.gapIndex || i === prof.gapIndex + 1);

      const ph = Number((prof.base.ph + prof.drift.ph * frac + wave * 0.08).toFixed(2));
      const ros = Number(
        Math.max(8, prof.base.ros + prof.drift.ros * frac + wave * 14).toFixed(1),
      );
      const glucose = Number(
        Math.max(3.6, prof.base.glucose + prof.drift.glucose * frac + wave * 0.45).toFixed(2),
      );
      const temp = Number((prof.base.temp + prof.drift.temp * frac + wave * 0.14).toFixed(2));
      const humidity = Number(
        Math.min(96, Math.max(32, prof.base.humidity + prof.drift.humidity * frac + wave * 1.8)).toFixed(1),
      );
      const conductivity = Number(
        Math.max(1.8, prof.base.conductivity + prof.drift.conductivity * frac + wave * 0.55).toFixed(2),
      );

      const raw = physicalToRawElectrochemical({ ph, ros, glucose, conductivity });
      const hexFrame = encodeTelemetryHexFrame({
        seqNo: 100 + i,
        phOcpMv: raw.rawPhOcpMv,
        glucoseNa: raw.rawGlucoseNa,
        rosDpvNa: raw.rawRosDpvNa,
        ideImpedanceOhm: raw.rawIdeImpedanceOhm,
        tempC: temp,
        batteryPct: device.batteryPct,
        batteryMv: device.batteryMv,
        chrgMuxFlags: device.chargingState === "CHARGING" ? 0x05 : 0x01,
      });

      const condSuspect = Boolean(prof.conductivitySuspect && i >= pointCount - 4);
      const metricQuality: MetricQualityMap = {
        ph: isGap ? "INVALID" : "VALID",
        ros: isGap ? "INVALID" : "VALID",
        glucose: isGap ? "INVALID" : "VALID",
        temp: isGap ? "INVALID" : "VALID",
        humidity: isGap ? "INVALID" : "VALID",
        conductivity: isGap ? "INVALID" : condSuspect ? "SUSPECT" : "VALID",
      };

      const qualityStatus: QualityStatus = isGap
        ? "INVALID"
        : condSuspect
          ? "SUSPECT"
          : "VALID";

      const qualityFlags = isGap
        ? ["BLE_PACKET_DROP", "AD5940_ELECTRODE_OPEN"]
        : condSuspect
          ? ["IDE_IMPEDANCE_DRIFT_HIGH_Z: 叉指电极边缘接触阻抗偏高，电导率待复核"]
          : [];

      const reading: SensorReading = {
        id: readingIdCounter,
        sessionId: prof.sessionId,
        seqNo: 100 + i,
        recordedAt,
        phValue: isGap ? null : ph,
        rosUmol: isGap ? null : ros,
        glucoseMmol: isGap ? null : glucose,
        tempC: isGap ? null : temp,
        humidityPct: isGap ? null : humidity,
        conductivityMs: isGap ? null : conductivity,
        rawPhOcpMv: raw.rawPhOcpMv,
        rawGlucoseNa: raw.rawGlucoseNa,
        rawRosDpvNa: raw.rawRosDpvNa,
        rawIdeImpedanceOhm: raw.rawIdeImpedanceOhm,
        rawHexFrame: hexFrame,
        unfilteredRosUmol: Number((ros + (Math.sin(i * 2.1) * 18 + (i % 3 === 0 ? 11 : -9))).toFixed(1)),
        unfilteredPhValue: Number((ph + Math.cos(i * 1.9) * 0.16).toFixed(2)),
        dataSource: prof.dataSource,
        calibrationVersion: "cal-ad5940-v1.2",
        qualityStatus,
        metricQuality,
        qualityFlags,
      };
      readings.push(reading);

      if (!isGap) {
        kineticsIdCounter += 1;
        const kin = computeKineticsModel({ ph, ros, glucose, temp, humidity, conductivity });
        kinetics.push({
          id: kineticsIdCounter,
          readingId: reading.id,
          sessionId: prof.sessionId,
          modelVersion: MODEL_VERSION,
          ...kin,
          assessedAt: recordedAt,
        });
      }

      if (i >= pointCount - 2) {
        hexLogs.push({
          id: `hex-${prof.woundId}-${i}`,
          timestamp: recordedAt,
          deviceUid: device.deviceUid,
          seqNo: reading.seqNo,
          hexFrame,
          crcValid: true,
          dedupStatus: "ACCEPTED",
          qualityStatus,
          latencyMs: 14 + (i % 9),
          summary: `pH ${ph.toFixed(2)} | ROS ${ros.toFixed(1)} | T ${temp.toFixed(2)}°C`,
        });
      }
    }

    readingsByWound[prof.woundId] = readings;
    kineticsByWound[prof.woundId] = kinetics;
  }

  hexLogs.sort((a, b) => (a.timestamp < b.timestamp ? 1 : -1));
  return { readingsByWound, kineticsByWound, hexLogs };
}

export const INITIAL_MEASUREMENTS: Record<number, WoundMeasurement[]> = {
  201: [
    {
      id: 701,
      woundId: 201,
      measuredAt: "2026-11-28T09:30:00Z",
      areaCm2: 6.4,
      depthMm: 4.2,
      exudateLevel: "HIGH",
      granulationPct: 22,
      stageLabel: "INFECTION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "基线首次入组测量，创面边缘轻度红肿，渗出较多。",
    },
    {
      id: 702,
      woundId: 201,
      measuredAt: "2026-12-04T10:15:00Z",
      areaCm2: 5.5,
      depthMm: 3.6,
      exudateLevel: "MODERATE",
      granulationPct: 41,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "清创后佩戴 4% LACS 贴片，肉芽组织开始爬行。",
    },
    {
      id: 703,
      woundId: 201,
      measuredAt: "2026-12-11T09:45:00Z",
      areaCm2: 4.6,
      depthMm: 2.9,
      exudateLevel: "MODERATE",
      granulationPct: 58,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "创面较基线缩小 28.1%，渗出量明显减少。",
    },
    {
      id: 704,
      woundId: 201,
      measuredAt: "2026-12-17T10:00:00Z",
      areaCm2: 4.1,
      depthMm: 2.4,
      exudateLevel: "MODERATE",
      granulationPct: 68,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "较基线缩小 35.9%，局部血糖仍需加强控制。",
    },
  ],
  202: [
    {
      id: 705,
      woundId: 202,
      measuredAt: "2026-12-12T14:00:00Z",
      areaCm2: 4.8,
      depthMm: 3.5,
      exudateLevel: "MODERATE",
      granulationPct: 30,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "术后切口基线测量。",
    },
    {
      id: 706,
      woundId: 202,
      measuredAt: "2026-12-17T15:20:00Z",
      areaCm2: 5.1,
      depthMm: 3.8,
      exudateLevel: "HIGH",
      granulationPct: 24,
      stageLabel: "INFECTION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "切口下段渗出增加、面积略扩大，已送检分泌物培养。",
    },
  ],
  203: [
    {
      id: 707,
      woundId: 203,
      measuredAt: "2026-11-20T09:00:00Z",
      areaCm2: 8.2,
      depthMm: 5.4,
      exudateLevel: "HIGH",
      granulationPct: 18,
      stageLabel: "INFECTION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "骶尾部 III 期压疮基线测量。",
    },
    {
      id: 708,
      woundId: 203,
      measuredAt: "2026-12-06T09:30:00Z",
      areaCm2: 6.9,
      depthMm: 4.3,
      exudateLevel: "HIGH",
      granulationPct: 44,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "面积较基线缩小 15.9%，红润肉芽增生。",
    },
    {
      id: 709,
      woundId: 203,
      measuredAt: "2026-12-16T10:10:00Z",
      areaCm2: 6.1,
      depthMm: 3.7,
      exudateLevel: "MODERATE",
      granulationPct: 56,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "较基线缩小 25.6%，持续减压护理。",
    },
  ],
  204: [
    {
      id: 710,
      woundId: 204,
      measuredAt: "2026-12-03T11:00:00Z",
      areaCm2: 3.6,
      depthMm: 2.6,
      exudateLevel: "MODERATE",
      granulationPct: 38,
      stageLabel: "INFLAMMATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "出院前居家监测基线测量。",
    },
    {
      id: 711,
      woundId: 204,
      measuredAt: "2026-12-10T10:30:00Z",
      areaCm2: 2.7,
      depthMm: 1.8,
      exudateLevel: "LOW",
      granulationPct: 66,
      stageLabel: "PROLIFERATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "门诊复查，创缘上皮化良好。",
    },
    {
      id: 712,
      woundId: 204,
      measuredAt: "2026-12-16T14:20:00Z",
      areaCm2: 2.1,
      depthMm: 1.1,
      exudateLevel: "LOW",
      granulationPct: 84,
      stageLabel: "PROLIFERATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "较基线缩小 41.7%，继续按医嘱居家监测。",
    },
  ],
  205: [
    {
      id: 713,
      woundId: 205,
      measuredAt: "2026-11-15T10:00:00Z",
      areaCm2: 7.5,
      depthMm: 4.8,
      exudateLevel: "HIGH",
      granulationPct: 15,
      stageLabel: "INFECTION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "耐药铜绿假单胞菌感染基线。",
    },
    {
      id: 714,
      woundId: 205,
      measuredAt: "2026-12-15T10:20:00Z",
      areaCm2: 6.4,
      depthMm: 3.9,
      exudateLevel: "HIGH",
      granulationPct: 39,
      stageLabel: "INFECTION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "陆明远 主治医师",
      notes: "坏死苔减少，面积较基线缩小 14.7%。",
    },
  ],
  206: [
    {
      id: 715,
      woundId: 206,
      measuredAt: "2026-11-10T09:00:00Z",
      areaCm2: 4.1,
      depthMm: 2.2,
      exudateLevel: "LOW",
      granulationPct: 52,
      stageLabel: "PROLIFERATION",
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: "林舒言 副主任医师",
      notes: "左踝创面首次入组测量（目前仅 1 次随访，暂不满足愈合预测数据充分性）。",
    },
  ],
};

export const INITIAL_CARE_EVENTS: Record<number, CareEvent[]> = {
  201: [
    {
      id: 801,
      woundId: 201,
      sessionId: 501,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "DEBRIDEMENT",
      title: "生理盐水冲洗及轻度机械清创",
      detail: "清除右足底边缘失活角质，创面渗血少量，随后贴敷新一代贴片。",
      occurredAt: hoursAgoIso(34.5),
    },
    {
      id: 802,
      woundId: 201,
      sessionId: 501,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "PATCH_CHANGE",
      title: "更换微酶智护贴片 PATCH-2612-001",
      detail: "关闭旧会话 #500，启用新会话 #501（4% LACS + 150 μg/mL ZFMs）。",
      occurredAt: hoursAgoIso(34),
    },
    {
      id: 803,
      woundId: 201,
      sessionId: 501,
      operatorName: "张敏 主管护师",
      operatorRole: "DOCTOR",
      eventType: "MEDICATION",
      title: "餐前胰岛素剂量协同调整",
      detail: "针对局灶高糖应激，内分泌科会诊微调控糖方案，观察创面局部葡萄糖回落趋势。",
      occurredAt: hoursAgoIso(19),
    },
    {
      id: 804,
      woundId: 201,
      sessionId: 501,
      operatorName: "张敏 主管护师",
      operatorRole: "DOCTOR",
      eventType: "DOCTOR_ORDER",
      title: "复查叉指电极边缘贴合度",
      detail: "检测到 IDE 电导率通道轻度高阻，已轻压边缘 Parylene 防水贴膜。",
      occurredAt: hoursAgoIso(5),
    },
    {
      id: 805,
      woundId: 201,
      sessionId: 501,
      operatorName: "陈志强",
      operatorRole: "PATIENT",
      eventType: "PATIENT_SYMPTOM",
      title: "自报足底轻微胀痛缓解",
      detail: "昨晚睡前足底胀痛减轻，无明显渗液浸出贴片边缘。",
      occurredAt: hoursAgoIso(4.5),
    },
  ],
  202: [
    {
      id: 806,
      woundId: 202,
      sessionId: 502,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "PATCH_CHANGE",
      title: "术后切口贴敷 PATCH-2612-002",
      detail: "开启会话 #502 连续追踪术后切口五维微环境。",
      occurredAt: hoursAgoIso(22),
    },
    {
      id: 807,
      woundId: 202,
      sessionId: 502,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "DOCTOR_ORDER",
      title: "下达分泌物细菌培养医嘱",
      detail: "因 pH 与 ROS 持续上扬，安排床旁拭子送检并严密观察体温。",
      occurredAt: hoursAgoIso(6),
    },
  ],
  203: [
    {
      id: 808,
      woundId: 203,
      sessionId: 503,
      operatorName: "陆明远 主治医师",
      operatorRole: "DOCTOR",
      eventType: "PATCH_CHANGE",
      title: "更换骶尾部压疮贴片 PATCH-2612-003",
      detail: "开启第 2 周期贴片，加强气垫床减压与 Q2h 翻身护理。",
      occurredAt: hoursAgoIso(46),
    },
  ],
  204: [
    {
      id: 809,
      woundId: 204,
      sessionId: 504,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "PATCH_CHANGE",
      title: "门诊换药并贴敷居家贴片 PATCH-2612-004",
      detail: "创缘干燥清洁，嘱患者保持贴片边缘干燥，按时周四复诊。",
      occurredAt: hoursAgoIso(28),
    },
    {
      id: 810,
      woundId: 204,
      sessionId: 504,
      operatorName: "李婉清",
      operatorRole: "PATIENT",
      eventType: "PATIENT_SYMPTOM",
      title: "自报切口偶有轻微瘙痒",
      detail: "无红肿渗液，贴片佩戴舒适，日常散步无牵拉不适。",
      occurredAt: hoursAgoIso(9),
    },
  ],
  205: [
    {
      id: 811,
      woundId: 205,
      sessionId: 505,
      operatorName: "陆明远 主治医师",
      operatorRole: "DOCTOR",
      eventType: "DEBRIDEMENT",
      title: "超声水刀清创 + 更换 PATCH-2612-005",
      detail: "清除铜绿假单胞菌生物膜，启用高载量 ZFMs 智能贴片。",
      occurredAt: hoursAgoIso(52),
    },
  ],
  206: [
    {
      id: 812,
      woundId: 206,
      sessionId: 506,
      operatorName: "林舒言 副主任医师",
      operatorRole: "DOCTOR",
      eventType: "DOCTOR_ORDER",
      title: "居家复诊随访计划",
      detail: "提醒患者给主控板充电并靠近蓝牙网关。",
      occurredAt: hoursAgoIso(18),
    },
  ],
};

export const INITIAL_ALERTS: AlertRecord[] = [
  {
    id: 901,
    woundId: 202,
    patientName: "周慧兰",
    patientCode: "WM-2026-0102",
    woundSite: "下腹正中术后切口",
    sessionId: 502,
    readingId: 1096,
    alertType: "THRESHOLD",
    severity: "CRITICAL",
    metricName: "ros",
    metricValue: "408.2 μmol/L",
    thresholdDesc: "高危阈值 ≥ 350 μmol/L（同时伴 pH 8.13 & 温度 38.46°C）",
    title: "术后切口 ROS 与 pH 同步突破高危阈值",
    recommendation: "建议立即床旁检查切口红肿渗出情况，复核细菌培养结果并评估换药与抗感染干预。",
    status: "OPEN",
    acknowledgedByUserId: null,
    acknowledgedByName: null,
    acknowledgedAt: null,
    createdAt: hoursAgoIso(0.18),
    resolvedAt: null,
  },
  {
    id: 902,
    woundId: 205,
    patientName: "孙建军",
    patientCode: "WM-2026-0105",
    woundSite: "右小腿胫前溃疡",
    sessionId: 505,
    readingId: 1240,
    alertType: "THRESHOLD",
    severity: "WARNING",
    metricName: "ph",
    metricValue: "7.86 pH",
    thresholdDesc: "预警阈值 ≥ 7.50 pH",
    title: "耐药菌创面维持碱性偏高状态",
    recommendation: "4% LACS 处于高响应释药区间，建议继续观察未来 6h ROS 与 pH 协同回落斜率。",
    status: "OPEN",
    acknowledgedByUserId: null,
    acknowledgedByName: null,
    acknowledgedAt: null,
    createdAt: hoursAgoIso(0.65),
    resolvedAt: null,
  },
  {
    id: 903,
    woundId: 201,
    patientName: "陈志强",
    patientCode: "WM-2026-0101",
    woundSite: "右足底第一跖骨区",
    sessionId: 501,
    readingId: 1048,
    alertType: "DEVICE_QUALITY",
    severity: "WARNING",
    metricName: "conductivity",
    metricValue: "9.20 mS/cm [待核验]",
    thresholdDesc: "TMUX1108 IDE 通道接触阻抗波动",
    title: "IDE 电导率通道触发质控待核验标记",
    recommendation: "其余 5 项指标正常，换药巡房时可检查叉指电极贴合度。",
    status: "ACKNOWLEDGED",
    acknowledgedByUserId: 1,
    acknowledgedByName: "林舒言 副主任医师",
    acknowledgedAt: hoursAgoIso(0.35),
    createdAt: hoursAgoIso(1.1),
    resolvedAt: null,
  },
];

export const INITIAL_KNOWLEDGE_DOCS: KnowledgeDocument[] = [
  {
    id: 1,
    fileSha256: "8f3c92b1a4e07d51c2094b1e88d3a1f7",
    title: "微酶智护项目实验报告：Zn 掺杂 Fe-MOFs (ZFMs) 纳米酶稳定性与双酶催化特性",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    woundTags: ["ZFMs", "POD", "SOD", "MRSA", "稳定性"],
    year: 2026,
    doiOrRef: "WM-EXP-2026-01",
    chunkCount: 18,
    status: "INDEXED",
    createdAt: "2026-11-01T08:00:00Z",
  },
  {
    id: 2,
    fileSha256: "2d7b41e9c0a81f65e3b27d4190ac5e12",
    title: "4% 接枝率 LACS 动态共价水凝胶三响应（pH/ROS/高糖）可控释药动力学研究",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    woundTags: ["LACS", "释药动力学", "糖尿病足", "二硫键"],
    year: 2026,
    doiOrRef: "WM-EXP-2026-02",
    chunkCount: 14,
    status: "INDEXED",
    createdAt: "2026-11-02T09:15:00Z",
  },
  {
    id: 3,
    fileSha256: "9a1e55d4b7c2308f6a124e89cd0b3f74",
    title: "IWGDF 2023/2025 糖尿病足溃疡感染诊断与多学科创面管理指南",
    sourceType: "GUIDELINE",
    evidenceLevel: "LEVEL_1A",
    woundTags: ["糖尿病足", "感染评估", "清创", "血糖控制"],
    year: 2025,
    doiOrRef: "DOI: 10.1002/dmrr.3652",
    chunkCount: 32,
    status: "INDEXED",
    createdAt: "2026-11-03T10:30:00Z",
  },
  {
    id: 4,
    fileSha256: "4c8d19f2e6b0531a7d982c34ef10a6b9",
    title: "中华医学会外科学分会：术后手术部位感染 (SSI) 早期微环境识别与防控共识",
    sourceType: "GUIDELINE",
    evidenceLevel: "LEVEL_1A",
    woundTags: ["术后切口", "SSI", "温度", "pH", "MRSA"],
    year: 2024,
    doiOrRef: "CS-SSI-2024-08",
    chunkCount: 24,
    status: "INDEXED",
    createdAt: "2026-11-04T14:00:00Z",
  },
  {
    id: 5,
    fileSha256: "6b2f78a3d1e4095c8f321a67bc94e2d1",
    title: "Multimodal Flexible MXene Bioelectronic Patch for Chronic Wound Telemetry",
    sourceType: "SCI_PAPER",
    evidenceLevel: "LEVEL_2",
    woundTags: ["MXene", "AD5940", "阻抗", "渗出液"],
    year: 2025,
    doiOrRef: "DOI: 10.1038/s41551-025-01182-x",
    chunkCount: 21,
    status: "INDEXED",
    createdAt: "2026-11-06T16:20:00Z",
  },
  {
    id: 6,
    fileSha256: "1e9a43c7f2d8601b5e439c12ab78f0e3",
    title: "压疮创面渗出液管理与智能敷料更换标准操作规范 (SOP)",
    sourceType: "SOP",
    evidenceLevel: "LEVEL_2",
    woundTags: ["压疮", "渗出液", "湿润度", "换药规范"],
    year: 2025,
    doiOrRef: "WM-SOP-PU-03",
    chunkCount: 12,
    status: "INDEXED",
    createdAt: "2026-11-08T11:45:00Z",
  },
];

export const MOCK_CITATIONS: LiteratureCitation[] = [
  {
    id: 1,
    docId: 3,
    title: "IWGDF 糖尿病足溃疡感染诊断与多学科创面管理指南",
    sourceType: "GUIDELINE",
    evidenceLevel: "LEVEL_1A",
    year: 2025,
    doiOrRef: "DOI: 10.1002/dmrr.3652",
    sectionTitle: "3.2 创面微环境碱性偏移与早期感染风险",
    pageRef: "P.18-19",
    excerpt:
      "慢性难愈合及感染期糖尿病足创面常呈现显著碱性微环境（pH 7.4–8.5），伴随持续氧化应激（ROS 升高）与局部高糖水平；pH 持续高于 7.5 提示细菌生物膜活跃与蛋白酶过度表达，应结合清创、控糖及临床渗出评估综合干预。",
    highlightedText:
      "慢性难愈合及感染期糖尿病足创面常呈现显著碱性微环境（pH 7.4–8.5），伴随持续氧化应激（ROS 升高）与局部高糖水平",
    supportedAssertions: [
      "pH > 7.5 与感染炎症活跃呈正相关",
      "需结合清创与系统血糖控制协同管理",
    ],
    relevanceScore: 0.94,
  },
  {
    id: 2,
    docId: 2,
    title: "4% 接枝率 LACS 动态共价水凝胶三响应可控释药动力学研究",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    year: 2026,
    doiOrRef: "WM-EXP-2026-02",
    sectionTitle: "2.4 三因子耦合爆发释药曲线",
    pageRef: "P.7-8",
    excerpt:
      "在生理稳态条件（pH 6.5–7.0、ROS < 50 μmol/L、葡萄糖 5.5 mmol/L）下，4% 接枝率 LACS 水凝胶 24h 缓释率稳定在 25%–28%；当面临 pH 偏移、高 ROS（100–500 μmol/L）与高糖应激耦合刺激时，动态二硫键与硼酸酯键协同断裂，24h 累计释药率可提升至 86.3%（约为生理基准态的 3 倍）。",
    highlightedText:
      "24h 累计释药率可提升至 86.3%（约为生理基准态的 3 倍）",
    supportedAssertions: [
      "生理态 24h 释药率 25%–28%",
      "三因子耦合刺激下最高 24h 释药率可达 86.3%",
    ],
    relevanceScore: 0.91,
  },
  {
    id: 3,
    docId: 1,
    title: "Zn 掺杂 Fe-MOFs (ZFMs) 纳米酶稳定性与双酶催化特性",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    year: 2026,
    doiOrRef: "WM-EXP-2026-01",
    sectionTitle: "3.1 POD/SOD 阶段切换与长效保持率",
    pageRef: "P.11-12",
    excerpt:
      "ZFMs 纳米酶在模拟感染高 ROS 微环境下优先激活类过氧化物酶 (POD) 催化路径生成 ·OH（体外对 MRSA 及 ESBL 大肠杆菌杀菌率 ≥98%）；进入增殖修复期后转向类超氧化物歧化酶 (SOD) 路径清除过量 ROS（实验清除率 63.9%）。其 72h 持续催化稳定保持窗相较传统 1min 失活体系提升达 4320 倍。",
    highlightedText:
      "其 72h 持续催化稳定保持窗相较传统 1min 失活体系提升达 4320 倍",
    supportedAssertions: [
      "感染期激活 POD 路径，增殖期转向 SOD 路径",
      "72h / 1min = 4320 倍时间保持窗优势",
    ],
    relevanceScore: 0.89,
  },
];

export const MOCK_RAG_SEARCH_HITS: RagSearchHit[] = [
  {
    chunkId: 101,
    docId: 3,
    docTitle: "IWGDF 2023/2025 糖尿病足溃疡感染诊断与多学科创面管理指南",
    sourceType: "GUIDELINE",
    evidenceLevel: "LEVEL_1A",
    sectionTitle: "3.2 创面微环境碱性偏移与早期感染风险",
    pageRef: "P.18-19",
    childSnippet:
      "pH 持续高于 7.5 且伴随 ROS 升高与局部皮温抬升 > 1.5°C，是糖尿病足溃疡早期感染恶化的高敏感微环境信号。",
    parentContext:
      "慢性难愈合及感染期糖尿病足创面常呈现显著碱性微环境（pH 7.4–8.5），伴随持续氧化应激（ROS 升高）与局部高糖水平；pH 持续高于 7.5 提示细菌生物膜活跃与蛋白酶过度表达，应结合清创、控糖及临床渗出评估综合干预，避免单凭单一指标草率启用广谱抗生素。",
    rrfScore: 0.0324,
    rerankScore: 0.942,
  },
  {
    chunkId: 102,
    docId: 2,
    docTitle: "4% 接枝率 LACS 动态共价水凝胶三响应可控释药动力学研究",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    sectionTitle: "2.4 三因子耦合爆发释药曲线",
    pageRef: "P.7-8",
    childSnippet:
      "4% 接枝率 LACS 水凝胶在 pH/ROS/高糖三因子耦合下，24h 释药率由基准 26% 提升至 86.3%，实现按需给药。",
    parentContext:
      "在生理稳态条件（pH 6.5–7.0、ROS < 50 μmol/L、葡萄糖 5.5 mmol/L）下，4% 接枝率 LACS 水凝胶 24h 缓释率稳定在 25%–28%；当面临 pH 偏移、高 ROS（100–500 μmol/L）与高糖应激耦合刺激时，动态二硫键与硼酸酯键协同断裂，24h 累计释药率可提升至 86.3%（约为生理基准态的 3 倍）。",
    rrfScore: 0.0301,
    rerankScore: 0.914,
  },
  {
    chunkId: 103,
    docId: 1,
    title: "Zn 掺杂 Fe-MOFs (ZFMs) 纳米酶稳定性与双酶催化特性",
    docTitle: "微酶智护项目实验报告：Zn 掺杂 Fe-MOFs (ZFMs) 纳米酶稳定性与双酶催化特性",
    sourceType: "PROJECT_EXP",
    evidenceLevel: "PRECLINICAL",
    sectionTitle: "3.1 POD/SOD 阶段切换与长效保持率",
    pageRef: "P.11-12",
    childSnippet:
      "ZFMs 在 72h 内维持稳定双酶活性（相对 1min 体系为 4320 倍），体外对 MRSA 杀菌率 ≥98%，ROS 清除率 63.9%。",
    parentContext:
      "ZFMs 纳米酶在模拟感染高 ROS 微环境下优先激活类过氧化物酶 (POD) 催化路径生成 ·OH（体外对 MRSA 及 ESBL 大肠杆菌杀菌率 ≥98%）；进入增殖修复期后转向类超氧化物歧化酶 (SOD) 路径清除过量 ROS（实验清除率 63.9%）。其 72h 持续催化稳定保持窗相较传统 1min 失活体系提升达 4320 倍。",
    rrfScore: 0.0288,
    rerankScore: 0.887,
  } as RagSearchHit & { title?: string },
];

export function buildAiDemoPayload(
  status: VerificationStatus,
  wound: WoundRecord,
  latestReading: SensorReading | undefined,
  latestKinetics: KineticsAssessment | undefined,
): {
  content: string;
  verification: VerificationResult;
  citations: LiteratureCitation[];
  charts: AiChartSpec[];
} {
  const ph = latestReading?.phValue?.toFixed(2) ?? "7.50";
  const ros = latestReading?.rosUmol?.toFixed(1) ?? "182.0";
  const glu = latestReading?.glucoseMmol?.toFixed(2) ?? "11.80";
  const temp = latestReading?.tempC?.toFixed(2) ?? "37.37";
  const risk = latestKinetics?.riskScore ?? 58;
  const lacs = latestKinetics?.lacsReleaseRatePct.toFixed(1) ?? "62.4";

  const chart: AiChartSpec = {
    id: `ai-chart-${status}-${wound.id}`,
    title: `${wound.woundCode} 近 24h 关键指标与模型推演趋势`,
    subtitle: "实测折线（原始值）与模型推演虚线严格分离",
    provenance: "MODEL_INFERENCE",
    modelVersion: MODEL_VERSION,
    xAxis: ["-24h", "-18h", "-12h", "-6h", "当前", "+6h(推演)", "+12h(推演)"],
    yAxisLeftName: "ROS (μmol/L)",
    yAxisRightName: "pH",
    series: [
      {
        name: "活性氧 ROS（实测）",
        metricKey: "ros",
        type: "line",
        unit: "μmol/L",
        yAxisIndex: 0,
        data: [238, 224, 209, 194, Number(ros), null, null],
      },
      {
        name: "ROS 推演趋势",
        metricKey: "ros",
        type: "line",
        dashed: true,
        unit: "μmol/L",
        yAxisIndex: 0,
        data: [null, null, null, null, Number(ros), Math.max(40, Number(ros) - 18), Math.max(35, Number(ros) - 32)],
        confidenceLow: [null, null, null, null, Number(ros), Math.max(25, Number(ros) - 36), Math.max(20, Number(ros) - 54)],
        confidenceHigh: [null, null, null, null, Number(ros), Number(ros) + 6, Number(ros) - 8],
      },
      {
        name: "创面 pH（实测）",
        metricKey: "ph",
        type: "line",
        unit: "pH",
        yAxisIndex: 1,
        data: [7.72, 7.66, 7.61, 7.54, Number(ph), null, null],
      },
    ],
  };

  if (status === "passed") {
    return {
      content: `### 临床微环境综合研判（${wound.woundCode} · ${wound.woundSite}）

1. **近 24h 五维微环境趋势**：当前最新有效实测值为 **pH ${ph}**、**ROS ${ros} μmol/L**、**局部葡萄糖 ${glu} mmol/L**、**创面温度 ${temp} °C**。近 24h 呈碱性炎症缓慢回落态势，但 pH 与局部高糖仍高于生理参考上限 [1]。
2. **干预前后时间关联观察**：在 34h 前完成清创及更换微酶智护贴片、19h 前协同调整胰岛素方案后的时间窗口内，ROS 较阶段高点呈下降走势（注：时间轴呈先后关联，临床因果归因仍需结合床旁体征与随访检验综合判断）。
3. **LACS / ZFMs 动力学推演（\`${MODEL_VERSION}\`）**：综合感染风险评分 **${risk}/100**；当前三因子耦合刺激下，4% LACS 水凝胶实时推演 24h 释药率为 **${lacs}%** [2]，ZFMs 纳米酶维持较高 POD 抗菌活性并逐步向 SOD 促愈平衡过渡 [3]。
4. **临床随访建议**：建议按计划于下次换药时复测创面面积与肉芽占比，持续关注局部血糖及 IDE 电极贴合质控状态。`,
      verification: {
        status: "passed",
        headline: "已通过五项内容一致性检查",
        summaryNote: "全部 4 条核心临床声明已与 GroundTruth 遥测、随访记录及 3 篇 RAG 原文完成双向核验。",
        repairRetryCount: 0,
        layers: [
          { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: true, statusLabel: "通过", detail: `pH=${ph}、ROS=${ros} μmol/L、温度=${temp} °C、LACS=${lacs}% 全部精确匹配。` },
          { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "通过", detail: "角标 [1][2][3] 全部命中本次 Hybrid RAG 检索集合。" },
          { layer: 3, name: "证据语义一致性", passed: true, statusLabel: "通过", detail: "所有声明的指标升降方向与对应 chunk 支持断言一致。" },
          { layer: 4, name: "数据充分性检查", passed: true, statusLabel: "通过", detail: "近 24h 有效遥测 32 条，宏观测量随访 4 次（跨度 19 天）。" },
          { layer: 5, name: "临床输出范围红线", passed: true, statusLabel: "通过", detail: "无确诊性定论、无具体处方剂量、无绝对化痊愈承诺。" },
        ],
      },
      citations: MOCK_CITATIONS,
      charts: [chart],
    };
  }

  if (status === "partial") {
    return {
      content: `### 创面趋势与愈合阶段评估（部分证据有限）

1. **已验证的实测微环境变化**：当前有效实测 **pH ${ph}**、**ROS ${ros} μmol/L**、**创面温度 ${temp} °C**，微环境偏碱状态与炎症活跃特征吻合 [1]。
2. **LACS 响应释药状态（模型推演 \`${MODEL_VERSION}\`）**：当前推演 24h 释药率 **${lacs}%** [2]，风险评分 **${risk}/100**。
3. **证据局限显式声明**：
   - 该创面近 24h 存在 **IDE 电导率通道 \`SUSPECT\` 待核验**记录，渗出液离子强度趋势暂不作为独立感染判据；
   - 当前宏观面积测量次数有限，**愈合周期推演置信区间较宽**，建议下次换药补录标准化面积与深度测量后再复评。`,
      verification: {
        status: "partial",
        headline: "部分证据有限",
        summaryNote: "核心微环境与文献引用校验通过，但电导率质控待核验且随访测量跨度有限，已显式标注局限性。",
        repairRetryCount: 0,
        layers: [
          { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: true, statusLabel: "通过", detail: "引用数值与单位均与 GroundTruth 一致。" },
          { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "通过", detail: "角标 [1][2] 存在有效文献。" },
          { layer: 3, name: "证据语义一致性", passed: true, statusLabel: "通过", detail: "引文原文支持对应结论。" },
          { layer: 4, name: "数据充分性检查", passed: false, statusLabel: "有限", detail: "存在 SUSPECT 电导率样本，长期面积拟合置信度受限，降级为 PARTIAL。" },
          { layer: 5, name: "临床输出范围红线", passed: true, statusLabel: "通过", detail: "符合临床辅助决策表达规范。" },
        ],
      },
      citations: MOCK_CITATIONS.slice(0, 2),
      charts: [chart],
    };
  }

  if (status === "corrected") {
    return {
      content: `### 换贴片后 ROS 波动归因分析（部分内容已由校验器修正）

1. **实测数值（已核正）**：当前最新有效 **ROS ${ros} μmol/L**、**pH ${ph}**、**局部葡萄糖 ${glu} mmol/L**、**温度 ${temp} °C**。
2. **干预后时间关联**：更换微酶智护贴片后，4% LACS 水凝胶在偏碱/高 ROS 条件下维持 **${lacs}%** 响应释药率 [2]，ZFMs 纳米酶在感染炎症窗口发挥双酶调节作用 [3]。
3. **自动修正说明**：模型初稿中曾将 ROS 单位误写为 \`mmol/L\` 且包含一条未检索到的 \`[4]\` 角标，Verify-Before-Emit 校验器已在推送前端前完成安全修正与越界角标剔除。`,
      verification: {
        status: "corrected",
        headline: "部分内容已修正",
        summaryNote: "在输出至前端前自动完成 2 项轻微合规修正（单位核正 + 剔除无效引用 [4]）。",
        repairRetryCount: 0,
        corrections: [
          "第 1 层数值/单位校验：将草稿中 ROS 单位 `mmol/L` 自动修正为 `μmol/L`。",
          "第 2 层引用校验：剔除不在本次 RAG 集合中的越界角标 `[4]`。",
        ],
        layers: [
          { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: true, statusLabel: "已修正", detail: "检测到 ROS 单位误差并依据 GroundTruth 自动纠正为 μmol/L。" },
          { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "已修正", detail: "剔除越界引用 [4]，保留有效引用 [2][3]。" },
          { layer: 3, name: "证据语义一致性", passed: true, statusLabel: "通过", detail: "保留引用与原文断言方向一致。" },
          { layer: 4, name: "数据充分性检查", passed: true, statusLabel: "通过", detail: "满足近 24h 趋势分析门槛。" },
          { layer: 5, name: "临床输出范围红线", passed: true, statusLabel: "通过", detail: "无越界诊断或处方表达。" },
        ],
      },
      citations: MOCK_CITATIONS.slice(1, 3),
      charts: [chart],
    };
  }

  if (status === "failed") {
    return {
      content: `### 受限事实摘要（基于 GroundTruth 确定性生成）

> **安全拦截提示**：LLM 原始草稿经 1 次静默 Repair Retry 后仍触碰临床红线或存在关键数值冲突，**未向界面输出任何未校验文本**，现已退回纯 GroundTruth 客观事实摘要：

- **最新有效实测（排除 INVALID 点）**：pH **${ph}** | ROS **${ros} μmol/L** | 局部葡萄糖 **${glu} mmol/L** | 创面温度 **${temp} °C**
- **动力学模型推演（\`${MODEL_VERSION}\`）**：综合感染风险评分 **${risk}/100** | 4% LACS 实时推演释药率 **${lacs}%**
- **建议动作**：请由主管医护结合床旁视诊、渗出性状与病原学检查进行独立临床决策。`,
      verification: {
        status: "failed",
        headline: "校验失败，展示受限摘要",
        summaryNote: "初稿及 1 次静默重生成均触发第 1 层数值冲突与第 5 层处方越界红线，已强制熔断并输出确定性事实摘要。",
        repairRetryCount: 1,
        layers: [
          { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: false, statusLabel: "冲突", detail: "草稿编造 ROS 下降幅度为 68%（与 GroundTruth 实测显著偏离）。" },
          { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "通过", detail: "引用编号位于检索集合内。" },
          { layer: 3, name: "证据语义一致性", passed: false, statusLabel: "背离", detail: "将动物实验愈合缩短比例直接套用为个体临床保证。" },
          { layer: 4, name: "数据充分性检查", passed: true, statusLabel: "通过", detail: "遥测样本数充足。" },
          { layer: 5, name: "临床输出范围红线", passed: false, statusLabel: "触发红线", detail: "拦截到未经授权的处方级静脉抗生素剂量建议，触发安全熔断。" },
        ],
      },
      citations: MOCK_CITATIONS.slice(0, 1),
      charts: [],
    };
  }

  if (status === "insufficient_evidence") {
    return {
      content: `### 数据不足，暂无法完成愈合周期预测

根据第 4 层数据充分性门禁核查，当前创面数据尚未满足个体化愈合周期拟合与感染拐点推断的最低统计要求，系统拒绝强行编造预测天数：

- **缺失或不足的数据项**：
  1. 创面宏观测量随访次数不足（需至少 **2 次间隔 ≥ 24h** 的标准化 \`t_wound_measurement\` 人工测量记录）；
  2. 近 24h 连续 \`VALID\` 遥测覆盖率偏低（存在离线断流区间）。
- **可执行下一步**：请先检查 ESP32-S3 蓝牙/Wi-Fi 连接恢复遥测，并在创面详情页点击「录入创面测量」补齐随访基线。`,
      verification: {
        status: "insufficient_evidence",
        headline: "数据不足，无法判断",
        summaryNote: "第 4 层数据充分性门禁拦截，明确列出缺失项，绝不硬编愈合预测结果。",
        repairRetryCount: 0,
        missingDataItems: [
          "宏观创面测量记录 < 2 次（需间隔 ≥ 24h）",
          "近 24h 连续有效遥测覆盖率低于 80% 门槛",
        ],
        layers: [
          { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: true, statusLabel: "通过", detail: "无编造数值。" },
          { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "通过", detail: "无越界引用。" },
          { layer: 3, name: "证据语义一致性", passed: true, statusLabel: "通过", detail: "未输出缺乏依据的推断。" },
          { layer: 4, name: "数据充分性检查", passed: false, statusLabel: "不满足", detail: "仅检测到 1 次人工测量记录且近 42 分钟设备离线。" },
          { layer: 5, name: "临床输出范围红线", passed: true, statusLabel: "通过", detail: "严格遵循证据不足拒答规范。" },
        ],
      },
      citations: [],
      charts: [],
    };
  }

  // unverified
  return {
    content: `### 校验服务暂不可用 · 安全降级提示

五层防幻觉校验服务（\`verifier.py\`）本次响应超时，依据「绝不将校验异常伪装为 PASSED、绝不输出未校验草稿」的安全门禁，已暂停输出生成式正文：

- **可确认的本地 GroundTruth 实测快照**：pH **${ph}** | ROS **${ros} μmol/L** | 葡萄糖 **${glu} mmol/L** | 温度 **${temp} °C**
- **恢复指引**：可稍后点击重新分析，或直接在创面详情页查看原始五维曲线与人工测量档案。`,
    verification: {
      status: "unverified",
      headline: "校验服务暂不可用",
      summaryNote: "校验子服务超时未返回裁决结果，按医疗安全规范显式标记 UNVERIFIED 并降级展示本地快照。",
      repairRetryCount: 0,
      layers: [
        { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: false, statusLabel: "未完成", detail: "校验器超时中断。" },
        { layer: 2, name: "引用编号存在性", passed: false, statusLabel: "未完成", detail: "校验器超时中断。" },
        { layer: 3, name: "证据语义一致性", passed: false, statusLabel: "未完成", detail: "校验器超时中断。" },
        { layer: 4, name: "数据充分性检查", passed: false, statusLabel: "未完成", detail: "校验器超时中断。" },
        { layer: 5, name: "临床输出范围红线", passed: false, statusLabel: "未完成", detail: "已触发安全拒发，未向界面输出未校验草稿。" },
      ],
    },
    citations: [],
    charts: [],
  };
}

export function generateInitialAiReports(
  readingsByWound: Record<number, SensorReading[]>,
  kineticsByWound: Record<number, KineticsAssessment[]>,
): Record<number, AiReport[]> {
  const reports: Record<number, AiReport[]> = {};
  for (const w of INITIAL_WOUNDS) {
    const rList = readingsByWound[w.id] ?? [];
    const kList = kineticsByWound[w.id] ?? [];
    const latestR = [...rList].reverse().find((r) => r.qualityStatus !== "INVALID");
    const latestK = kList[kList.length - 1];
    const demoStatus: VerificationStatus =
      w.id === 206 ? "insufficient_evidence" : w.id === 203 ? "partial" : "passed";
    const payload = buildAiDemoPayload(demoStatus, w, latestR, latestK);
    reports[w.id] = [
      {
        id: 3000 + w.id,
        woundId: w.id,
        sessionId: 500 + (w.id - 200),
        woundStage: latestK?.woundStage ?? w.currentStage,
        infectionRiskScore: latestK?.riskScore ?? 45,
        predictedHealingDays: w.predictedHealingDays,
        lacsReleaseAdvice:
          (latestK?.lacsReleaseRatePct ?? 30) > 65
            ? "当前处于三因子高响应释药窗口，建议按 72h 参考上限评估贴片更换时机。"
            : "当前处于稳态缓释窗口，维持常规换药随访即可。",
        summaryMd: payload.content,
        verification: payload.verification,
        citations: payload.citations,
        charts: payload.charts,
        modelUsed: "DeepSeek-V3 + Verify-Before-Emit v1.0",
        createdAt: hoursAgoIso(1.5),
      },
    ];
  }
  return reports;
}
