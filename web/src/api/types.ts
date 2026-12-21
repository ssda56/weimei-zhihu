import type { MetricKey } from "@/config/metrics";
import type { UserRole } from "@/stores/authStore";

export type WoundType =
  | "DIABETIC_FOOT"
  | "POST_OP_SSI"
  | "PRESSURE_ULCER"
  | "DRUG_RESISTANT";

export type WoundStage =
  | "INFECTION"
  | "INFLAMMATION"
  | "PROLIFERATION"
  | "REMODELING";

export type CareMode = "CLINICAL" | "HOME_CARE";

export type DataSource =
  | "HARDWARE_WIFI"
  | "HARDWARE_BLE"
  | "SIMULATOR"
  | "MANUAL";

export type QualityStatus = "VALID" | "SUSPECT" | "INVALID";

export type MetricQualityMap = Record<MetricKey, QualityStatus>;

export type ChargingState = "CHARGING" | "FULL" | "DISCHARGING";

export type CareEventType =
  | "DEBRIDEMENT"
  | "PATCH_CHANGE"
  | "MEDICATION"
  | "DOCTOR_ORDER"
  | "PATIENT_SYMPTOM"
  | "SOS_RESPONSE";

export type AlertType = "THRESHOLD" | "SOS" | "DEVICE_QUALITY";
export type AlertSeverity = "INFO" | "WARNING" | "CRITICAL";
export type AlertStatus = "OPEN" | "ACKNOWLEDGED" | "RESOLVED";

export type VerificationStatus =
  | "passed"
  | "partial"
  | "corrected"
  | "failed"
  | "insufficient_evidence"
  | "unverified";

export type SimulatorScenario =
  | "NORMAL_HEALING"
  | "MRSA_INFECTION"
  | "DIABETIC_OXIDATIVE"
  | "LACS_THERAPY_RESPONSE";

export interface PatientRecord {
  id: number;
  patientCode: string;
  name: string;
  age: number;
  gender: "男" | "女";
  ward: string;
  bedNo: string;
  baselineGlucose: number;
  attendingDoctor: string;
  careMode: CareMode;
  departmentPhone: string;
  emergencyContact: string;
  status: "ACTIVE" | "DISCHARGED";
  notes: string;
}

export const CHARGING_LABELS: Record<ChargingState, string> = {
  CHARGING: "充电中",
  FULL: "已充满",
  DISCHARGING: "放电中",
};

export interface DeviceRecord {
  id: number;
  deviceUid: string;
  firmwareVersion: string;
  commMode: "BLE_5_0" | "WIFI_MQTT";
  batteryPct: number;
  batteryMv: number;
  chargingState: ChargingState;
  muxChannelHealth: {
    glucose: "OK" | "HIGH_Z" | "OPEN";
    ros: "OK" | "HIGH_Z" | "OPEN";
    ph: "OK" | "HIGH_Z" | "OPEN";
    ide: "OK" | "HIGH_Z" | "OPEN";
  };
  sleepDutyCycle: string;
  paryleneStatus: "INTACT" | "CHECK_REQUIRED";
  lastSeenAt: string;
  isOnline: boolean;
}

// A rotation broadcast carries identity and usage only, without inventory metadata.
export interface PatchRecord {
  id: number;
  patchSn: string;
  batchNo?: string;
  patchModel?: "CHRONIC" | "POST_OP" | "DAILY" | "PEDIATRIC";
  lacsGraftingPct?: number;
  zfmsLoadingUgMl?: number;
  shelfLifeHours: number;
  status: "UNUSED" | "IN_USE" | "REPLACED" | "EXPIRED";
  manufacturedAt?: string;
  expiresAt: string | null;
}

export type PatchLifecycleStatus = "NORMAL" | "EXPIRING_SOON" | "CRITICAL" | "EXPIRED";

export interface PatchSnapshot {
  isSimulated?: boolean;
  shelfLifeHours?: number;
  effectiveUsedSeconds?: number;
  remainingSeconds?: number;
  patchLifecycleStatus?: PatchLifecycleStatus;
  serverTime?: string | null;
  syncedAtMs?: number;
  /** Null when the server snapshot carries no patch serial (widened for MonitoringSession). */
  patchSn?: string | null;
  startedAt: string;
}

export interface DemoPatchLifecycleItem extends PatchSnapshot {
  patientId: number;
  patientCode: string;
  woundCode: string;
  sessionId: number;
  patchId: number;
  deviceId: number;
  woundId: number;
  patientName: string;
  woundType: WoundType;
  deviceUid: string;
  autoRotateEnabled: boolean;
  holdExpired: boolean;
  nextAutoRotateAt: string | null;
  lastRotatedAt: string | null;
  defaultUsedHours: number;
  defaultScenario: string;
  rotationCount: number;
  /** Per-patient simulated telemetry maintenance (Phase 21; absent on an older backend). */
  autoTelemetryEnabled?: boolean;
  highFreqStreaming?: boolean;
  lastSampledAt?: string | null;
  nextSampleAt?: string | null;
  lastSampleError?: string | null;
  demoScenarioMode?: DemoScenarioMode;
  aiReadiness?: DemoAiReadiness;
}

export type DemoScenarioMode = "STANDARD" | "INSUFFICIENT_DEMO";

/** Backend-computed readiness of one simulated patient's demo data for AI analysis. */
export interface DemoAiReadiness {
  status: "READY" | "PARTIAL" | "INSUFFICIENT";
  label: string;
  recent24hValidCount: number;
  required24hValidCount: number;
  latestValidReadingAt?: string | null;
  measurementCount: number;
  requiredMeasurementCount: number;
  measurementSpanHours: number;
  requiredMeasurementSpanHours: number;
  kineticsAvailable: boolean;
  forecastEligible: boolean;
  forecastStatus: string;
  missingItems: string[];
  supportedTasks: string[];
  limitedTasks: string[];
}

export interface DemoLifecycleOverview {
  globalAutoRotateEnabled: boolean;
  serverTime: string;
  items: DemoPatchLifecycleItem[];
  /** Global simulated telemetry maintenance (Phase 21; absent on an older backend). */
  globalAutoTelemetryEnabled?: boolean;
  telemetryIntervalMinutes?: number;
  monitorRunning?: boolean;
  monitorLastError?: string | null;
}

export interface MonitoringSession extends PatchSnapshot {
  id: number;
  woundId: number;
  deviceId: number;
  patchId: number;
  status: "ACTIVE" | "CLOSED";
  endedAt: string | null;
  endReason: "PATCH_CHANGE" | "HEALED" | "DEVICE_SWAP" | null;
  cumulativeLacsReleasePct: number;
  /** Optional identity from GET /wounds/{id}/sessions; null when the backend omits it. */
  patchSn?: string | null;
  deviceUid?: string | null;
}

export interface SensorReading {
  id: number;
  sessionId: number;
  seqNo: number;
  recordedAt: string;
  phValue: number | null;
  rosUmol: number | null;
  glucoseMmol: number | null;
  tempC: number | null;
  humidityPct: number | null;
  conductivityMs: number | null;
  rawPhOcpMv: number;
  rawGlucoseNa: number;
  rawRosDpvNa: number;
  rawIdeImpedanceOhm: number;
  rawHexFrame: string;
  /** Unfiltered values for Kalman comparison in Digital Twin */
  unfilteredRosUmol: number;
  unfilteredPhValue: number;
  dataSource: DataSource;
  calibrationVersion: string;
  qualityStatus: QualityStatus;
  metricQuality: MetricQualityMap;
  qualityFlags: string[];
}

export interface KineticsAssessment {
  id: number;
  readingId: number;
  sessionId: number;
  modelVersion: string;
  lacsReleaseRatePct: number;
  zfmsPodActivity: number; // 0-100
  zfmsSodActivity: number; // 0-100
  woundStage: WoundStage;
  riskScore: number; // 0-100
  assessedAt: string;
}

export interface WoundMeasurement {
  id: number;
  woundId: number;
  measuredAt: string;
  areaCm2: number;
  depthMm: number;
  exudateLevel: "LOW" | "MODERATE" | "HIGH";
  granulationPct: number;
  stageLabel: WoundStage;
  dataSource: "CLINICIAN_ENTRY" | "SIMULATOR";
  recordedByName: string;
  notes: string;
}

export const EXUDATE_LEVEL_LABELS: Record<WoundMeasurement["exudateLevel"], string> = {
  LOW: "少量",
  MODERATE: "中等",
  HIGH: "较多",
};

export interface CareEvent {
  id: number;
  woundId: number;
  sessionId: number | null;
  operatorName: string;
  operatorRole: UserRole;
  eventType: CareEventType;
  title: string;
  detail: string;
  occurredAt: string;
}

export interface AlertRecord {
  id: number;
  woundId: number;
  patientName: string;
  patientCode: string;
  woundSite: string;
  sessionId: number;
  readingId: number | null;
  alertType: AlertType;
  severity: AlertSeverity;
  metricName: MetricKey | "sos" | "device";
  metricValue: string;
  thresholdDesc: string;
  title: string;
  recommendation: string;
  status: AlertStatus;
  dataSource?: string;
  isSimulated?: boolean;
  symptomTags?: string[];
  acknowledgedByUserId: number | null;
  acknowledgedByName: string | null;
  acknowledgedAt: string | null;
  createdAt: string;
  resolvedAt: string | null;
}

export interface WoundRecord {
  id: number;
  patientId: number;
  woundCode: string;
  woundType: WoundType;
  woundSite: string;
  initialAreaCm2: number;
  currentStage: WoundStage;
  nextDressingDueAt: string | null;
  status: "ACTIVE" | "HEALED";
  onsetDate: string;
  notes: string;
  /** Daily valid monitoring coverage (0-100), derived from VALID / expected readings */
  todayValidCoveragePct: number;
  /** Objective daily summary for patient overview */
  todayObjectiveSummary: string;
  /** Whether AI healing forecast is allowed by layer-4 sufficiency */
  forecastEligible: boolean;
  predictedHealingDays: number | null;
  predictedHealingRangeDays: [number, number] | null;
  modelVersion: string;
}

export interface VerificationLayerCheck {
  layer: 1 | 2 | 3 | 4 | 5;
  name: string;
  passed: boolean;
  statusLabel: string;
  detail: string;
}

export interface VerificationResult {
  status: VerificationStatus;
  headline: string;
  summaryNote: string;
  repairRetryCount: number;
  layers: VerificationLayerCheck[];
  corrections?: string[];
  missingDataItems?: string[];
  /** Phase 21 optional fields; absent on historical AI messages. */
  failureCategory?: VerificationFailureCategory | null;
  summaryReason?: string | null;
  engineUsed?: string | null;
  fallbackReason?: string | null;
  taskChecks?: VerificationTaskCheck[];
}

export type VerificationFailureCategory =
  | "INSUFFICIENT_DATA"
  | "FORMAT_ERROR"
  | "NUMERIC_BINDING"
  | "CITATION_ERROR"
  | "CLINICAL_SCOPE"
  | "VERIFIER_ERROR";
export const VERIFICATION_FAILURE_CATEGORY_LABELS: Record<VerificationFailureCategory, string> = {
  INSUFFICIENT_DATA: "真实数据不足",
  FORMAT_ERROR: "格式输出异常",
  NUMERIC_BINDING: "数值绑定失败",
  CITATION_ERROR: "引用错误",
  CLINICAL_SCOPE: "临床红线",
  VERIFIER_ERROR: "校验异常",
};
export interface VerificationTaskCheck {
  taskKey: string;
  label: string;
  status: "READY" | "LIMITED" | "INSUFFICIENT";
  detail: string;
}
export const VERIFICATION_TASK_STATUS_LABELS: Record<VerificationTaskCheck["status"], string> = {
  READY: "就绪",
  LIMITED: "部分受限",
  INSUFFICIENT: "数据不足",
};

export interface AcademicMetadata {
  authors?: string[];
  journal?: string;
  publicationTypes?: string[];
  meshTerms?: string[];
  fulltextLicense?: string;
  contentScope?: string;
  sourceOrigin?: string;
  pmid?: string | null;
  pmcid?: string | null;
  doiNormalized?: string | null;
  pubmedUrl?: string | null;
  pmcUrl?: string | null;
  doiUrl?: string | null;
}

export interface LiteratureCitation extends AcademicMetadata {
  sourceRemoved?: boolean;
  sourceStatusLabel?: string | null;
  id: number;
  docId: number;
  title: string;
  sourceType: "GUIDELINE" | "SCI_PAPER" | "PROJECT_EXP" | "SOP";
  evidenceLevel: "LEVEL_1A" | "LEVEL_2" | "PRECLINICAL";
  year: number;
  doiOrRef: string;
  sectionTitle: string;
  pageRef: string;
  excerpt: string;
  highlightedText: string;
  supportedAssertions: string[];
  relevanceScore: number;
}

export const EVIDENCE_LEVEL_LABELS: Record<LiteratureCitation["evidenceLevel"], string> = {
  LEVEL_1A: "1A 级证据",
  LEVEL_2: "二级证据",
  PRECLINICAL: "临床前证据",
};

export const SOURCE_TYPE_LABELS: Record<LiteratureCitation["sourceType"], string> = {
  GUIDELINE: "指南",
  SCI_PAPER: "学术论文",
  PROJECT_EXP: "项目实验",
  SOP: "标准操作规程",
};

export interface AiChartSeries {
  name: string;
  metricKey?: MetricKey;
  type: "line" | "bar";
  dashed?: boolean;
  color?: string;
  unit: string;
  yAxisIndex?: 0 | 1;
  data: (number | null)[];
  confidenceLow?: (number | null)[];
  confidenceHigh?: (number | null)[];
}

export interface AiChartSpec {
  id: string;
  title: string;
  subtitle?: string;
  provenance: "LIVE_DEVICE" | "SIMULATED" | "MIXED" | "MODEL_INFERENCE" | "MANUAL_ENTRY";
  modelVersion?: string;
  xAxis: string[];
  yAxisLeftName: string;
  yAxisRightName?: string;
  series: AiChartSeries[];
}

export interface AiPipelineStep {
  key:
    | "intent"
    | "parallel_evidence"
    | "aggregate"
    | "draft"
    | "verify"
    | "emit";
  label: string;
  sublabel: string;
  status: "pending" | "running" | "done" | "warn" | "error";
  durationMs?: number;
}

export interface AiMessage {
  woundId?: number;
  woundCode?: string;
  patientName?: string;
  id: string;
  role: "user" | "assistant";
  content: string;
  createdAt: string;
  verification?: VerificationResult;
  citations?: LiteratureCitation[];
  charts?: AiChartSpec[];
  pipelineSteps?: AiPipelineStep[];
  totalDurationMs?: number;
  modelUsed?: string;
  /** Server-side AI conversation session this turn belongs to (never shared across wounds). */
  aiSessionId?: number;
  /** Persisted message id returned by the backend (history turns only). */
  serverMessageId?: number;
}

/** Session identity returned by the SSE `done` event. */
export interface AiStreamDoneMeta {
  aiSessionId?: number;
  messageId?: number;
}

/** One persisted AI conversation session of a single wound. */
export interface AiSessionRecord {
  id: number;
  userId: number;
  woundId: number | null;
  title: string;
  createdAt: string;
  updatedAt: string;
  messages: AiMessage[];
}

export interface AiReport {
  id: number;
  woundId: number;
  sessionId: number | null;
  woundStage: WoundStage;
  infectionRiskScore: number | null;
  riskScoreModelVersion?: string | null;
  riskScoreAssessedAt?: string | null;
  riskScoreUnavailableReason?: string | null;
  predictedHealingDays: number | null;
  lacsReleaseAdvice: string;
  summaryMd: string;
  verification: VerificationResult;
  citations: LiteratureCitation[];
  charts: AiChartSpec[];
  modelUsed: string;
  createdAt: string;
}

export const DOC_STATUS_LABELS: Record<string, string> = {
  INDEXING: "索引中", INDEXED: "已索引", FAILED: "索引失败",
};
export const VECTOR_STATUS_LABELS: Record<string, string> = {
  NOT_CONFIGURED: "未启用语义检索",
  INDEXED: "语义索引就绪",
  FAILED: "语义索引失败",
  PENDING: "等待语义索引",
  INDEXING: "语义索引中",
};
export const SOURCE_ORIGIN_LABELS: Record<string, string> = {
  LOCAL_UPLOAD: "本地上传", SEED_BUILTIN: "预置文献", PUBMED_API: "PubMed 权威文献", EXTERNAL_IMPORT: "外部来源",
};
export const CONTENT_SCOPE_LABELS: Record<string, string> = {
  FULL_TEXT: "全文", ABSTRACT_ONLY: "仅摘要", METADATA_ONLY: "仅元数据",
};

export function limitedScopeLabel(scope?: string) {
  return scope === "ABSTRACT_ONLY" || scope === "METADATA_ONLY" ? CONTENT_SCOPE_LABELS[scope] : "";
}

export interface KnowledgeDocumentPage {
  items: KnowledgeDocument[];
  page: number;
  pageSize: number;
  total: number;
  activeCount: number;
  trashCount: number;
}

export interface DocumentLifecycleResult {
  docId: number;
  isDeleted: boolean;
  deletedAt: string | null;
  deletedByName: string;
  deletedByUserId: number | null;
  vectorCleanupPending: boolean;
  message: string;
}

export interface BatchDeleteResult {
  deletedIds: number[];
  alreadyDeletedIds: number[];
  failed: { docId: number; reason: string }[];
  vectorCleanupPendingIds: number[];
}

export interface UploadKnowledgeResult {
  docId: number;
  title: string;
  duplicate: boolean;
  inTrash: boolean;
  upgraded: boolean;
  /** The library copy holds less than this upload offers; a confirmed re-upload can upgrade it. */
  upgradable?: boolean;
  existingContentScope?: string | null;
  matchedBy: string;
  contentScope: string;
  message: string;
  chunkCount: number;
  status: string;
}

export interface KnowledgeDocument extends AcademicMetadata {
  titleZh?: string;
  collectionName?: string;
  isDeleted?: boolean;
  deletedAt?: string | null;
  deletedByName?: string;
  vectorCleanupPending?: boolean;
  vectorStatus?: string;
  externalId?: string | null;
  importBatchId?: string | null;
  id: number;
  fileSha256: string;
  title: string;
  sourceType: "GUIDELINE" | "SCI_PAPER" | "PROJECT_EXP" | "SOP";
  evidenceLevel: "LEVEL_1A" | "LEVEL_2" | "PRECLINICAL";
  woundTags: string[];
  year: number;
  doiOrRef: string;
  chunkCount: number;
  status: "INDEXING" | "INDEXED" | "FAILED";
  createdAt: string;
}

export type RagTranslationSource = "none" | "dictionary" | "ai" | "cache" | "fallback";

export interface RagSearchResult {
  mode: string;
  latencyMs: number;
  originalQuery: string;
  translatedQuery: string | null;
  translationSource: RagTranslationSource;
  crossLingual: boolean;
  recallSources: string[];
  hits: RagSearchHit[];
}

export interface RagSearchHit extends AcademicMetadata {
  titleZh?: string;
  collectionName?: string;
  chunkId: number;
  docId: number;
  docTitle: string;
  sourceType: KnowledgeDocument["sourceType"];
  evidenceLevel: KnowledgeDocument["evidenceLevel"];
  sectionTitle: string;
  pageRef: string;
  childSnippet: string;
  parentContext: string;
  rrfScore: number;
  rerankScore: number;
}

export interface HexFrameLogEntry {
  woundId?: number;
  id: string;
  timestamp: string;
  deviceUid: string;
  seqNo: number;
  hexFrame: string;
  crcValid: boolean;
  dedupStatus: "ACCEPTED" | "DUPLICATE_DROPPED" | "CRC_REJECTED_422";
  qualityStatus: QualityStatus;
  latencyMs?: number;
  summary: string;
}

export const WOUND_TYPE_LABELS: Record<WoundType, string> = {
  DIABETIC_FOOT: "糖尿病足溃疡",
  POST_OP_SSI: "术后切口",
  PRESSURE_ULCER: "压疮",
  DRUG_RESISTANT: "耐药菌感染创面",
};

export const WOUND_STAGE_LABELS: Record<WoundStage, string> = {
  INFECTION: "感染期",
  INFLAMMATION: "炎症期",
  PROLIFERATION: "增殖期",
  REMODELING: "重塑期",
};

export const CARE_EVENT_LABELS: Record<CareEventType, string> = {
  DEBRIDEMENT: "清创处理",
  PATCH_CHANGE: "更换智能贴片",
  MEDICATION: "临床给药",
  DOCTOR_ORDER: "医嘱记录",
  PATIENT_SYMPTOM: "患者自报症状",
  SOS_RESPONSE: "SOS 应急处置",
};

export const VERIFICATION_META: Record<
  VerificationStatus,
  {
    label: string;
    shortLabel: string;
    tone: "emerald" | "amber" | "blue" | "red" | "slate";
    description: string;
  }
> = {
  passed: {
    label: "已通过五项内容一致性检查",
    shortLabel: "一致性校验通过",
    tone: "emerald",
    description: "数值/单位/时间窗、引用存在性、证据一致性、数据充分性与临床红线全部通过。",
  },
  partial: {
    label: "部分证据有限",
    shortLabel: "部分证据有限",
    tone: "amber",
    description: "核心趋势与文献引用有效，但部分预测维度存在样本跨度或测量次数局限。",
  },
  corrected: {
    label: "部分内容已修正",
    shortLabel: "部分内容已修正",
    tone: "blue",
    description: "校验器自动修正了轻微舍入偏差或剔除了越界引用编号，已输出修正后正文。",
  },
  failed: {
    label: "校验失败，展示受限摘要",
    shortLabel: "校验失败 · 受限摘要",
    tone: "red",
    description: "当前结果未通过一致性校验，仅展示经核对的事实摘要。",
  },
  insufficient_evidence: {
    label: "数据不足，无法判断",
    shortLabel: "数据不足",
    tone: "red",
    description: "当前有效监测条数或创面宏观测量随访次数不足，未达到统计拟合与临床趋势推断门槛。",
  },
  unverified: {
    label: "校验服务暂不可用",
    shortLabel: "校验暂不可用",
    tone: "slate",
    description: "五层校验器服务响应超时或不可用，按安全红线禁止伪装通过并显式降级提示。",
  },
};

export const PUBMED_STUDY_TYPE_LABELS = {
  CLINICAL_GUIDELINE: "临床实践指南",
  META_ANALYSIS: "Meta 分析",
  SYSTEMATIC_REVIEW: "系统综述",
  RCT: "随机对照试验",
  OBSERVATIONAL_STUDY: "观察性研究",
  ANIMAL_STUDY: "动物实验",
  IN_VITRO_STUDY: "体外实验",
  OTHER: "其他研究",
};
export const PUBMED_LOCAL_STATUS_LABELS = {
  NOT_IMPORTED: "未入库",
  IN_LIBRARY: "已入库",
  IN_TRASH: "在回收站",
  UPGRADABLE_ABSTRACT: "可升级为全文",
  UPGRADABLE_METADATA: "可升级题录",
};
export const PUBMED_IMPORT_ITEM_STATUS_LABELS = {
  QUEUED: "排队中",
  FETCHING: "获取中",
  IMPORTED: "已入库",
  UPGRADED: "已升级全文",
  DUPLICATE: "已存在",
  IN_TRASH: "在回收站",
  FAILED: "导入失败",
  SKIPPED: "已跳过",
};
export const PUBMED_TRANSLATION_LABELS: Record<string, string> = {
  dictionary_mesh: "医学词典 + MeSH 主题词",
  ai_assisted: "AI 辅助转换",
  passthrough_english: "英文原式",
  direct_identifier: "文献标识符直达",
};
export const PUBMED_TAG_LABELS: Record<string, string> = {
  DIABETIC_FOOT: "糖尿病足",
  POST_OP_SSI: "术后切口感染",
  PRESSURE_ULCER: "压力性损伤",
  DRUG_RESISTANT: "耐药感染",
  ZFMs: "纳米酶",
  LACS: "壳聚糖",
};

export type PubMedTranslationFallbackReason =
  | "ai_timeout"
  | "ai_service_error"
  | "ai_invalid_response"
  | "dictionary_uncovered";

export interface PubMedQueryTranslation {
  fallbackReason?: PubMedTranslationFallbackReason | null;
  originalQuery: string;
  translatedQuery: string;
  translationMode: string;
  matchedTerms: string[];
  directIdentifiers: Record<string, string>;
  warnings: string[];
}
export interface PubMedSearchParams {
  query: string;
  translatedQuery: string;
  yearFrom?: number;
  yearTo?: number;
  studyTypes: (keyof typeof PUBMED_STUDY_TYPE_LABELS)[];
  fulltextOnly: boolean;
  sort: "relevance" | "pub_date";
  page: number;
  pageSize: number;
}
export type PubMedFulltextStatus = "VERIFIED" | "UNVERIFIED" | "ABSTRACT_ONLY" | "METADATA_ONLY";
export type PubMedImportMode = "PREFER_FULLTEXT" | "FULLTEXT_ONLY" | "ABSTRACT_ONLY";
export type PubMedVerifyStrategy = "PMC_ONLY" | "ALL_CHANNELS";

export const PUBMED_CHANNEL_LABELS = {
  PMC: "PMC",
  EUROPE_PMC: "Europe PMC",
  PUBLISHER_PDF: "出版商 PDF",
  PUBLISHER_HTML: "出版商 HTML",
};

interface PubMedAcquisition {
  fulltextLicense: string;
  fulltextSourceChannel: keyof typeof PUBMED_CHANNEL_LABELS | "";
  fulltextSourceUrl: string;
  fulltextReasonCode: string;
  fulltextReason: string;
  retryable: boolean;
}

export interface PubMedFulltextCheck extends PubMedAcquisition {
  pmid: string;
  pmcid: string | null;
  fulltextStatus: PubMedFulltextStatus;
  fulltextAvailable: boolean;
  canDeepVerify: boolean;
}

export interface PubMedSearchItem
  extends Omit<AcademicMetadata, keyof PubMedFulltextCheck>, PubMedFulltextCheck {
  title: string;
  year: number;
  abstract: string;
  studyTypeCode: keyof typeof PUBMED_STUDY_TYPE_LABELS;
  studyTypeLabel: string;
  suggestedSourceType: KnowledgeDocument["sourceType"];
  suggestedEvidenceLevel: KnowledgeDocument["evidenceLevel"];
  suggestedWoundTags: string[];
  cautionNote: string;
  localStatus: keyof typeof PUBMED_LOCAL_STATUS_LABELS;
  localDocId: number | null;
  localContentScope: string | null;
}
export interface PubMedSearchResult {
  total: number;
  page: number;
  pageSize: number;
  translatedQuery: string;
  items: PubMedSearchItem[];
}
export interface PubMedImportRequestItem {
  importMode?: PubMedImportMode;
  pmid: string;
  sourceType?: KnowledgeDocument["sourceType"] | null;
  evidenceLevel?: KnowledgeDocument["evidenceLevel"] | null;
  woundTags?: string[] | null;
  allowContentUpgrade?: boolean;
}
export interface PubMedImportItemProgress extends PubMedImportRequestItem, PubMedAcquisition {
  importMode: PubMedImportMode;
  downgraded: boolean;
  status: keyof typeof PUBMED_IMPORT_ITEM_STATUS_LABELS;
  docId: number | null;
  contentScope: string | null;
  error: string;
}
export interface PubMedImportJob {
  jobId: string;
  importBatchId: string;
  status: "QUEUED" | "FETCHING" | "COMPLETED" | "FAILED";
  total: number;
  completed: number;
  failed: number;
  items: PubMedImportItemProgress[];
}

export const BATCH_PREVIEW_LABELS = {
  READY_FULLTEXT: "已匹配全文",
  MISSING_ATTACHMENT: "缺失附件",
  UPGRADABLE_ABSTRACT: "可升级摘要",
  UPGRADABLE_METADATA: "可升级题录",
  DUPLICATE_IN_LIBRARY: "知识库已存在",
  DUPLICATE_IN_BATCH: "包内重复",
  NEEDS_CONFIRM: "待确认",
  PARSE_FAILED: "解析失败",
};
export type BatchImportPreviewStatus = keyof typeof BATCH_PREVIEW_LABELS;
export interface BatchImportSummary {
  total: number;
  readyFulltext: number;
  missingAttachment: number;
  duplicateInLibrary: number;
  duplicateInBatch: number;
  upgradableAbstract: number;
  upgradableMetadata: number;
  needsConfirm: number;
  parseFailed: number;
}
export interface BatchImportItem {
  itemId: number;
  previewStatus: BatchImportPreviewStatus;
  status: BatchImportItemStatus;
  title: string;
  titleZh: string;
  authors: string;
  year: number | null;
  journal: string;
  doi: string;
  pmid: string;
  collectionName: string;
  attachment: string;
  identityConflict: boolean;
  conflictKind: BatchConflictKind;
  attachmentDoi: string | null;
  attachmentTitle: string | null;
  downgraded: boolean;
  reason: string;
  sourceType: KnowledgeDocument["sourceType"];
  evidenceLevel: KnowledgeDocument["evidenceLevel"];
  woundTags: string[];
  contentScope: string | null;
  fulltextSourceChannel: PubMedAcquisition["fulltextSourceChannel"] | "LOCAL_PDF";
  retryable: boolean;
}
export type BatchConflictKind =
  | "NONE"
  | "WEAK_MATCH"
  | "MISSING_IDENTITY"
  | "IDENTITY_CONFLICT"
  | "CORRUPT_ATTACHMENT";
export const BATCH_CONFLICT_KIND_LABELS: Record<BatchConflictKind, string> = {
  NONE: "无冲突",
  WEAK_MATCH: "题录与附件匹配待确认",
  MISSING_IDENTITY: "缺少题录标识，需人工确认",
  IDENTITY_CONFLICT: "身份冲突",
  CORRUPT_ATTACHMENT: "附件损坏",
};
/** One uploaded attachment that can be bound to an item. */
export interface BatchAttachmentOption {
  key: string;
  filename: string;
  doi: string | null;
  title: string;
  assignedItemId: number | null;
}
/** Server-side correction of one batch item; the response is the refreshed session detail. */
export interface BatchItemPatch {
  title?: string;
  authors?: string;
  year?: number | null;
  doiNormalized?: string;
  pmid?: string;
  useAttachmentIdentity?: boolean;
  detachAttachment?: boolean;
  attachmentKey?: string;
}
export interface BatchReview {
  itemId: number;
  selected: boolean;
  allowUpgrade: boolean;
  confirmAttachment: boolean;
  title: string;
  authors: string;
  year: string;
  sourceType: BatchImportItem["sourceType"];
  evidenceLevel: BatchImportItem["evidenceLevel"];
  tags: string;
}
export interface BatchSubmission {
  importMode: PubMedImportMode;
  enrichMissingFulltext: boolean;
  preserveCollection: boolean;
  items: BatchReview[];
}

export type BatchImportSourceKind = "MULTI_PDF" | "MEDCITE_ZIP" | "ZIP_PDF" | "EXCEL_LIST";
/** Server-side stages of the background parse, in pipeline order. */
export type BatchParseStage =
  | "ASSEMBLING"
  | "EXTRACTING"
  | "PARSING_EXCEL"
  | "PROBING_PDF"
  | "MATCHING"
  | "DEDUPLICATING"
  | "AWAITING_CONFIRM";
/** Real parse progress; counts are shown only when both are present and `total > 0`. */
export interface BatchParseProgress {
  stage: BatchParseStage;
  label: string;
  completed: number | null;
  total: number | null;
}
export type BatchRetryTarget = "PARSING" | "IMPORT";
export const BATCH_STAGE_LABELS = {
  UPLOADING: "上传中",
  PARSING: "解析中",
  PREVIEW: "待复核",
  QUEUED: "等待导入",
  RUNNING: "处理中",
  COMPLETED: "已完成",
  CANCELLED: "已取消",
  FAILED: "失败",
  EXPIRED: "已过期",
};
export const BATCH_ITEM_LABELS = {
  PREVIEW: "待复核",
  RUNNING: "处理中",
  UNSELECTED: "未选中",
  QUEUED: "等待导入",
  IMPORTED: "已入库",
  UPGRADED: "已升级",
  FAILED: "失败",
  SKIPPED: "已跳过",
  CANCELLED: "已取消",
};
export type BatchImportItemStatus = keyof typeof BATCH_ITEM_LABELS;
export interface BatchImportSessionSummary {
  sessionUid: string;
  sourceKind: BatchImportSourceKind;
  status: keyof typeof BATCH_STAGE_LABELS;
  /** Phase-authoritative count: submitted selection while importing, parsed items otherwise. */
  total: number | null;
  completed: number | null;
  /** Parsed items (`total_items`); null when the server does not report it. */
  totalItems: number | null;
  /** Items actually submitted for import (`selected_items`); 0 before submission. */
  selectedItems: number | null;
  parseProgress: BatchParseProgress | null;
  /** Omitted by a server that does not report it; null means nothing can be retried. */
  retryTarget?: BatchRetryTarget | null;
  success: number;
  upgraded: number;
  skipped: number;
  failed: number;
  expiresAt: string;
  error: string;
  files: {
    fileIndex: number;
    filename: string;
    sizeBytes: number;
    totalChunks: number;
    receivedChunks: number[];
  }[];
}
export interface BatchImportSessionDetail extends BatchImportSessionSummary {
  chunkSize: number;
  items: BatchImportItem[];
  attachments: BatchAttachmentOption[];
  summary: BatchImportSummary;
}
