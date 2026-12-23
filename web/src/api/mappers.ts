/**
 * Typed mappers bridging FastAPI JSON responses to frontend `types.ts` interfaces.
 */

import type {
  AiChartSeries,
  AiChartSpec,
  AiMessage,
  AiPipelineStep,
  AiSessionRecord,
  AiReport,
  AlertRecord,
  AlertSeverity,
  AlertStatus,
  AlertType,
  CareEvent,
  CareEventType,
  ChargingState,
  DataSource,
  DeviceRecord,
  KineticsAssessment,
  AcademicMetadata,
  PubMedSearchItem,
  PubMedFulltextCheck,
  KnowledgeDocument,
  BatchImportItem,
  BatchConflictKind,
  BatchImportSessionDetail,
  BatchParseProgress,
  LiteratureCitation,
  MetricQualityMap,
  MonitoringSession,
  PatchSnapshot,
  PatchRecord,
  PatientRecord,
  QualityStatus,
  RagSearchHit,
  SensorReading,
  VerificationLayerCheck,
  VerificationResult,
  VerificationFailureCategory,
  VerificationTaskCheck,
  VerificationStatus,
  WoundMeasurement,
  WoundRecord,
  WoundStage,
  WoundType,
} from "@/api/types";
import {
  CARE_EVENT_LABELS,
  EVIDENCE_LEVEL_LABELS,
  SOURCE_TYPE_LABELS,
  VERIFICATION_META,
  VERIFICATION_FAILURE_CATEGORY_LABELS,
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
} from "@/api/types";
import type { MetricKey } from "@/config/metrics";
import type { AuthUser, UserRole } from "@/stores/authStore";

type RawObj = Record<string, unknown>;

function asStr(v: unknown, fallback = ""): string {
  return typeof v === "string" ? v : v === null || v === undefined ? fallback : String(v);
}

function asNum(v: unknown, fallback = 0): number {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}

function asOptNum(v: unknown): number | null {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function asIso(v: unknown): string {
  const s = asStr(v);
  if (!s) return new Date().toISOString();
  return s.includes("T") ? s : s.replace(" ", "T");
}

function asOptIso(v: unknown): string | null {
  if (v === null || v === undefined || v === "") return null;
  return asIso(v);
}

export function mapAuthUser(raw: RawObj): AuthUser {
  return {
    userId: asNum(raw.user_id),
    username: asStr(raw.username),
    fullName: asStr(raw.full_name),
    role: (asStr(raw.role, "PATIENT").toUpperCase() as UserRole) || "PATIENT",
    linkedPatientId: asOptNum(raw.linked_patient_id),
  };
}

export function mapDevice(raw: RawObj): DeviceRecord {
  const rawHealth = (raw.mux_channel_health as Record<string, string> | undefined) ?? {};
  const toState = (val?: string): "OK" | "HIGH_Z" | "OPEN" =>
    val === "OPEN" ? "OPEN" : val === "HIGH_Z" ? "HIGH_Z" : "OK";
  const paryleneRaw = asStr(raw.parylene_status, "INTACT");
  return {
    id: asNum(raw.id),
    deviceUid: asStr(raw.device_uid),
    firmwareVersion: asStr(raw.firmware_version, "v2.4.1-MXene"),
    commMode: (asStr(raw.comm_mode, "WIFI_MQTT") as "BLE_5_0" | "WIFI_MQTT") || "WIFI_MQTT",
    batteryPct: asNum(raw.battery_pct, 90),
    batteryMv: asNum(raw.battery_mv, 4050),
    chargingState: (asStr(raw.charging_state, "DISCHARGING") as ChargingState) || "DISCHARGING",
    muxChannelHealth: {
      glucose: toState(rawHealth.glucose),
      ros: toState(rawHealth.ros),
      ph: toState(rawHealth.ph),
      ide: toState(rawHealth.ide),
    },
    sleepDutyCycle: asStr(raw.sleep_duty_cycle, "低功耗休眠 5μA"),
    paryleneStatus: paryleneRaw.includes("CHECK") || paryleneRaw.includes("异常")
      ? "CHECK_REQUIRED"
      : "INTACT",
    lastSeenAt: asIso(raw.last_seen_at),
    isOnline: Boolean(raw.is_online),
  };
}

export function mapPatch(raw: RawObj): PatchRecord {
  if (
    !Number.isInteger(raw.id) || !asStr(raw.patch_sn).trim() || !asStr(raw.batch_no).trim() ||
    !["UNUSED", "IN_USE", "REPLACED", "EXPIRED"].includes(asStr(raw.status)) ||
    !Number.isFinite(raw.lacs_grafting_pct) || !Number.isFinite(raw.zfms_loading_ug_ml) ||
    !Number.isFinite(raw.shelf_life_hours)
  ) throw new Error("贴片库存资料不完整");
  return {
    id: asNum(raw.id),
    patchSn: asStr(raw.patch_sn),
    batchNo: asStr(raw.batch_no),
    patchModel: asStr(raw.patch_model) as PatchRecord["patchModel"],
    lacsGraftingPct: Number(raw.lacs_grafting_pct),
    zfmsLoadingUgMl: Number(raw.zfms_loading_ug_ml),
    shelfLifeHours: Number(raw.shelf_life_hours),
    status: raw.status as PatchRecord["status"],
    manufacturedAt: asStr(raw.manufactured_at),
    expiresAt: asOptIso(raw.expires_at),
  };
}

export function mapPatchSnapshot(raw: RawObj): PatchSnapshot {
  return {
    startedAt: asStr(raw.started_at),
    patchSn: asStr(raw.patch_sn),
    isSimulated: raw.is_simulated === true,
    shelfLifeHours: asOptNum(raw.shelf_life_hours) ?? undefined,
    effectiveUsedSeconds: asOptNum(raw.effective_used_seconds) ?? undefined,
    remainingSeconds: asOptNum(raw.remaining_seconds) ?? undefined,
    patchLifecycleStatus: raw.patch_lifecycle_status as PatchSnapshot["patchLifecycleStatus"],
    serverTime: asOptIso(raw.server_time),
    syncedAtMs: Date.now(),
  };
}

export function mapSession(raw: RawObj): MonitoringSession {
  if ((raw.status !== "ACTIVE" && raw.status !== "CLOSED") || !raw.started_at) {
    throw new Error("无法核实监测会话状态");
  }
  return {
    id: asNum(raw.id),
    woundId: asNum(raw.wound_id),
    deviceId: asNum(raw.device_id),
    patchId: asNum(raw.patch_id),
    status: raw.status,
    ...mapPatchSnapshot(raw),
    // Absent serials stay null so callers fall back to the patch inventory instead of "".
    patchSn: asStr(raw.patch_sn).trim() || null,
    deviceUid: asStr(raw.device_uid).trim() || null,
    endedAt: asOptIso(raw.ended_at),
    endReason: raw.end_reason ? (asStr(raw.end_reason) as MonitoringSession["endReason"]) : null,
    cumulativeLacsReleasePct: asNum(raw.cumulative_lacs_release_pct, 0),
  };
}

export function mapKinetics(raw: RawObj): KineticsAssessment {
  return {
    id: asNum(raw.id),
    readingId: asNum(raw.reading_id),
    sessionId: asNum(raw.session_id),
    modelVersion: asStr(raw.model_version, "lacs-zfms-v1.0"),
    lacsReleaseRatePct: asNum(raw.lacs_release_rate_pct, 26),
    zfmsPodActivity: asNum(raw.zfms_pod_activity, 30),
    zfmsSodActivity: asNum(raw.zfms_sod_activity, 70),
    woundStage: (asStr(raw.wound_stage, "PROLIFERATION") as WoundStage) || "PROLIFERATION",
    riskScore: asNum(raw.risk_score, 20),
    assessedAt: asIso(raw.assessed_at),
  };
}

export function mapReading(raw: RawObj): {
  reading: SensorReading;
  kinetics?: KineticsAssessment;
} {
  const qStatus = (asStr(raw.quality_status, "VALID") as QualityStatus) || "VALID";
  const mqRaw = (raw.metric_quality as Record<string, string> | undefined) ?? {};
  const toQ = (k: string): QualityStatus => (mqRaw[k] as QualityStatus | undefined) ?? qStatus;
  const metricQuality: MetricQualityMap = {
    ph: toQ("ph"),
    ros: toQ("ros"),
    glucose: toQ("glucose"),
    temp: toQ("temp"),
    humidity: toQ("humidity"),
    conductivity: toQ("conductivity"),
  };
  const isInvalid = qStatus === "INVALID";
  const phNum = asNum(raw.ph_value, 6.8);
  const rosNum = asNum(raw.ros_umol, 40);
  const reading: SensorReading = {
    id: asNum(raw.id),
    sessionId: asNum(raw.session_id),
    seqNo: asNum(raw.seq_no),
    recordedAt: asIso(raw.recorded_at),
    phValue: isInvalid ? null : asOptNum(raw.ph_value),
    rosUmol: isInvalid ? null : asOptNum(raw.ros_umol),
    glucoseMmol: isInvalid ? null : asOptNum(raw.glucose_mmol),
    tempC: isInvalid ? null : asOptNum(raw.temp_c),
    humidityPct: isInvalid ? null : asOptNum(raw.humidity_pct),
    conductivityMs: isInvalid ? null : asOptNum(raw.conductivity_ms),
    rawPhOcpMv: asNum(raw.raw_ph_ocp_mv),
    rawGlucoseNa: asNum(raw.raw_glucose_na),
    rawRosDpvNa: asNum(raw.raw_ros_dpv_na),
    rawIdeImpedanceOhm: asNum(raw.raw_ide_impedance_ohm),
    rawHexFrame: asStr(raw.raw_hex_frame),
    unfilteredRosUmol: Number((rosNum * 1.04).toFixed(1)),
    unfilteredPhValue: Number((phNum + 0.04).toFixed(2)),
    dataSource: (asStr(raw.data_source, "SIMULATOR") as DataSource) || "SIMULATOR",
    calibrationVersion: asStr(raw.calibration_version, "cal-mxene-v1.0"),
    qualityStatus: qStatus,
    metricQuality,
    qualityFlags: Array.isArray(raw.quality_flags) ? raw.quality_flags.map(String) : [],
  };
  const kinetics = raw.kinetics ? mapKinetics(raw.kinetics as RawObj) : undefined;
  return { reading, kinetics };
}

export function mapMeasurement(raw: RawObj): WoundMeasurement {
  return {
    id: asNum(raw.id),
    woundId: asNum(raw.wound_id),
    measuredAt: asIso(raw.measured_at),
    areaCm2: asNum(raw.area_cm2),
    depthMm: asNum(raw.depth_mm),
    exudateLevel:
      (asStr(raw.exudate_level, "MODERATE") as WoundMeasurement["exudateLevel"]) || "MODERATE",
    granulationPct: asNum(raw.granulation_pct),
    stageLabel: (asStr(raw.stage_label, "INFLAMMATION") as WoundStage) || "INFLAMMATION",
    dataSource: asStr(raw.data_source) === "SIMULATOR" ? "SIMULATOR" : "CLINICIAN_ENTRY",
    recordedByName: asStr(raw.recorded_by_name, "主管医师"),
    notes: asStr(raw.notes),
  };
}

export function mapCareEvent(raw: RawObj): CareEvent {
  return {
    id: asNum(raw.id),
    woundId: asNum(raw.wound_id),
    sessionId: asOptNum(raw.session_id),
    operatorName: asStr(raw.operator_name, "值班医护"),
    operatorRole: asStr(raw.operator_role) === "PATIENT" ? "PATIENT" : "DOCTOR",
    eventType: (asStr(raw.event_type, "DOCTOR_ORDER") as CareEventType) || "DOCTOR_ORDER",
    title: asStr(raw.title),
    detail: asStr(raw.detail),
    occurredAt: asIso(raw.occurred_at),
  };
}

const VALID_ALERT_METRICS = new Set<string>([
  "ph",
  "ros",
  "glucose",
  "temp",
  "humidity",
  "conductivity",
  "sos",
  "device",
]);

export function mapAlert(raw: RawObj): AlertRecord {
  const mRaw = asStr(raw.metric_name, "ros").toLowerCase();
  const metricName = (VALID_ALERT_METRICS.has(mRaw) ? mRaw : "device") as
    | MetricKey
    | "sos"
    | "device";
  const alertSource = asStr(
    raw.data_source,
    asStr(raw.alert_type) === "SOS" ? "PATIENT_SOS" : "SIMULATOR",
  );
  const isSimulated =
    typeof raw.is_simulated === "boolean"
      ? raw.is_simulated
      : alertSource.toUpperCase() === "SIMULATOR";
  return {
    // Older telemetry pushes named the identifier `alert_id`; keep accepting them
    // while the backend and UI converge on the canonical AlertResponse contract.
    id: asNum(raw.id ?? raw.alert_id),
    woundId: asNum(raw.wound_id),
    patientName: asStr(raw.patient_name),
    patientCode: asStr(raw.patient_code),
    woundSite: asStr(raw.wound_site),
    sessionId: asNum(raw.session_id),
    readingId: asOptNum(raw.reading_id),
    alertType: (asStr(raw.alert_type, "THRESHOLD") as AlertType) || "THRESHOLD",
    severity: (asStr(raw.severity, "WARNING") as AlertSeverity) || "WARNING",
    metricName,
    metricValue: asStr(raw.metric_value),
    thresholdDesc: asStr(raw.threshold_desc),
    title: asStr(raw.title),
    recommendation: asStr(raw.recommendation),
    status: (asStr(raw.status, "OPEN") as AlertStatus) || "OPEN",
    dataSource: alertSource,
    isSimulated,
    acknowledgedByUserId: asOptNum(raw.acknowledged_by_user_id),
    acknowledgedByName: raw.acknowledged_by_name ? asStr(raw.acknowledged_by_name) : null,
    acknowledgedAt: asOptIso(raw.acknowledged_at),
    createdAt: asIso(raw.created_at),
    resolvedAt: asOptIso(raw.resolved_at),
  };
}

// Match the canonical article paths generated by pubmed_query.links, never arbitrary redirects.
export function safeAcademicUrl(value: unknown): string | null {
  if (typeof value !== "string" || /[\s\\?#]|\.\./.test(value)) return null;
  if (
    /^https:\/\/pubmed\.ncbi\.nlm\.nih\.gov\/[1-9]\d{0,8}\/?$/.test(value) ||
    /^https:\/\/pmc\.ncbi\.nlm\.nih\.gov\/articles\/PMC[1-9]\d{0,11}\/?$/.test(value) ||
    /^https:\/\/doi\.org\/10\.\d{4,9}\/[-._;()/:a-zA-Z0-9]+$/.test(value)
  )
    return value;
  return null;
}

const strings = (value: unknown) => (Array.isArray(value) ? value.map(String) : []);

function mapAcademicMetadata(raw: RawObj): AcademicMetadata {
  return {
    authors: strings(raw.authors),
    journal: asStr(raw.journal) || asStr(raw.journal_abbr),
    publicationTypes: strings(raw.publication_types),
    meshTerms: strings(raw.mesh_terms),
    fulltextLicense: asStr(raw.fulltext_license),
    sourceOrigin: asStr(raw.source_origin),
    contentScope: asStr(raw.content_scope),
    pmid: asStr(raw.pmid) || null,
    pmcid: asStr(raw.pmcid) || null,
    doiNormalized: asStr(raw.doi_normalized) || null,
    pubmedUrl: safeAcademicUrl(raw.pubmed_url),
    pmcUrl: safeAcademicUrl(raw.pmc_url),
    doiUrl: safeAcademicUrl(raw.doi_url),
  };
}

export function mapPubMedFulltext(raw: RawObj): PubMedFulltextCheck {
  const pmcid = asStr(raw.pmcid).trim() || null;
  const doi = asStr(raw.doi_normalized).trim();
  const hasAbstract = asStr(raw.abstract).trim().length > 0;
  const code = asStr(raw.fulltext_reason_code);
  const temporary =
    raw.retryable === true || /TIMEOUT|NETWORK|RATE_LIMIT|THROTTL|TEMPORARY|429/i.test(code);
  const status = raw.fulltext_status;
  const pending =
    status === "UNVERIFIED" ||
    temporary ||
    raw.can_deep_verify === true ||
    (code === "NO_PMCID" && doi) ||
    (!status && (pmcid || doi));
  return {
    pmid: asStr(raw.pmid),
    pmcid,
    fulltextStatus:
      status === "VERIFIED"
        ? "VERIFIED"
        : pending
          ? "UNVERIFIED"
          : !hasAbstract || status === "METADATA_ONLY"
            ? "METADATA_ONLY"
            : "ABSTRACT_ONLY",
    fulltextAvailable: raw.fulltext_available === true,
    fulltextLicense: asStr(raw.fulltext_license),
    fulltextSourceChannel: asStr(
      raw.fulltext_source_channel,
    ) as PubMedFulltextCheck["fulltextSourceChannel"],
    fulltextSourceUrl: asStr(raw.fulltext_source_url),
    fulltextReasonCode: code,
    fulltextReason: asStr(raw.fulltext_reason),
    retryable: raw.retryable === true,
    canDeepVerify: raw.can_deep_verify === true,
  };
}

export function mapPubMedHit(raw: RawObj): PubMedSearchItem {
  return {
    ...mapAcademicMetadata(raw),
    title: asStr(raw.title),
    year: asNum(raw.year),
    abstract: asStr(raw.abstract),
    studyTypeCode: raw.study_type_code as PubMedSearchItem["studyTypeCode"],
    studyTypeLabel: asStr(raw.study_type_label),
    suggestedSourceType: raw.suggested_source_type as PubMedSearchItem["suggestedSourceType"],
    suggestedEvidenceLevel:
      raw.suggested_evidence_level as PubMedSearchItem["suggestedEvidenceLevel"],
    suggestedWoundTags: strings(raw.suggested_wound_tags),
    cautionNote: asStr(raw.caution_note),
    ...mapPubMedFulltext(raw),
    localStatus: raw.local_status as PubMedSearchItem["localStatus"],
    localDocId: asNum(raw.local_doc_id) || null,
    localContentScope: asStr(raw.local_content_scope) || null,
  };
}

export function mapKnowledgeDoc(raw: RawObj): KnowledgeDocument {
  return {
    titleZh: asStr(raw.title_zh),
    collectionName: asStr(raw.collection_name),
    id: asNum(raw.id),
    fileSha256: asStr(raw.file_sha256),
    isDeleted: raw.is_deleted === true,
    deletedAt: asStr(raw.deleted_at) || null,
    deletedByName: asStr(raw.deleted_by_name),
    vectorCleanupPending: raw.vector_cleanup_pending === true,
    vectorStatus: asStr(raw.vector_status),
    ...mapAcademicMetadata(raw),
    externalId: asStr(raw.external_id) || null,
    importBatchId: asStr(raw.import_batch_id) || null,
    title: asStr(raw.title),
    sourceType:
      asStr(raw.source_type) as KnowledgeDocument["sourceType"],
    evidenceLevel:
      asStr(raw.evidence_level) as KnowledgeDocument["evidenceLevel"],
    woundTags: Array.isArray(raw.wound_tags) ? raw.wound_tags.map(String) : [],
    year: asNum(raw.year),
    doiOrRef: asStr(raw.doi_or_ref),
    chunkCount: asNum(raw.chunk_count, 0),
    status: asStr(raw.status) as KnowledgeDocument["status"],
    createdAt: asIso(raw.created_at),
  };
}

export function mapEvidenceToCitation(raw: RawObj): LiteratureCitation {
  const excerpt = asStr(raw.excerpt);
  return {
    ...mapAcademicMetadata(raw),
    sourceRemoved: raw.source_removed === true,
    sourceStatusLabel: asStr(raw.source_status_label) || null,
    id: asNum(raw.citation_id, asNum(raw.id, 1)),
    docId: asNum(raw.doc_id),
    title: asStr(raw.title),
    sourceType:
      asStr(raw.source_type) as LiteratureCitation["sourceType"],
    evidenceLevel:
      asStr(raw.evidence_level) as LiteratureCitation["evidenceLevel"],
    year: asNum(raw.year),
    doiOrRef: asStr(raw.doi_or_ref),
    sectionTitle: asStr(raw.section_title),
    pageRef: asStr(raw.page_ref),
    excerpt,
    highlightedText: asStr(raw.parent_context, excerpt),
    supportedAssertions: Array.isArray(raw.supported_assertions)
      ? raw.supported_assertions.map(String)
      : [],
    relevanceScore: asNum(raw.relevance_score, 0.8),
  };
}

export function mapEvidenceToRagHit(raw: RawObj): RagSearchHit {
  return {
    titleZh: asStr(raw.title_zh),
    collectionName: asStr(raw.collection_name),
    ...mapAcademicMetadata(raw),
    chunkId: asNum(raw.chunk_id),
    docId: asNum(raw.doc_id),
    docTitle: asStr(raw.title),
    sourceType:
      asStr(raw.source_type) as KnowledgeDocument["sourceType"],
    evidenceLevel:
      asStr(raw.evidence_level) as KnowledgeDocument["evidenceLevel"],
    sectionTitle: asStr(raw.section_title),
    pageRef: asStr(raw.page_ref),
    childSnippet: asStr(raw.excerpt),
    parentContext: asStr(raw.parent_context, asStr(raw.excerpt)),
    rrfScore: asNum(raw.relevance_score, 0.7),
    rerankScore: asNum(raw.relevance_score, 0.75),
  };
}

// Localize known codes in server-generated summaries and verification details only.
const AI_TEXT_LABELS: Record<string, string> = {
  ...WOUND_STAGE_LABELS,
  ...WOUND_TYPE_LABELS,
  ...CARE_EVENT_LABELS,
  ...EVIDENCE_LEVEL_LABELS,
  ...SOURCE_TYPE_LABELS,
  VALID: "有效",
  SUSPECT: "待核验",
  INVALID: "无效",
  GroundTruth: "核对依据",
  supported_assertions: "支持结论",
};

export function mapAiText(text: string): string {
  return text
    .replaceAll("非 INVALID", "已排除无效读数的")
    .replace(/lacs-zfms-v([\d.]+)/gi, "LACS / ZFMs 模型 $1 版")
    .replaceAll("有效 VALID", "有效")
    .replace(/\b[A-Za-z_][A-Za-z0-9_]*\b/g, (token) =>
      Object.hasOwn(AI_TEXT_LABELS, token) ? AI_TEXT_LABELS[token] : token,
    );
}

const LAYER_META: Record<string, { idx: 1 | 2 | 3 | 4 | 5; name: string }> = {
  numeric_check: { idx: 1, name: "数值 / 单位 / 时间窗绑定" },
  citation_check: { idx: 2, name: "引用编号存在性" },
  evidence_entailment: { idx: 3, name: "证据语义一致性" },
  data_sufficiency: { idx: 4, name: "数据充分性检查" },
  clinical_scope: { idx: 5, name: "临床输出范围红线" },
};

export function mapVerification(raw: RawObj): VerificationResult {
  const value = asStr(raw.status);
  const status: VerificationStatus = Object.hasOwn(VERIFICATION_META, value)
    ? (value as VerificationStatus)
    : "unverified";
  const meta = VERIFICATION_META[status];
  const rawLayers = Array.isArray(raw.layers) ? (raw.layers as RawObj[]) : [];
  const corrections: string[] = [];
  let sufficiencyDetail = "";
  const layers: VerificationLayerCheck[] = rawLayers.map((item, i) => {
    const key = asStr(item.layer);
    const lm = LAYER_META[key] ?? { idx: ((i % 5) + 1) as 1 | 2 | 3 | 4 | 5, name: "一致性检查" };
    const passed = Boolean(item.passed);
    if (Array.isArray(item.corrections)) {
      corrections.push(...item.corrections.map((item) => mapAiText(String(item))));
    }
    const detail = mapAiText(asStr(item.message));
    if (key === "data_sufficiency" && detail) sufficiencyDetail = detail;
    return {
      layer: lm.idx,
      name: lm.name,
      passed,
      statusLabel: passed ? "通过" : "未通过",
      detail,
    };
  });
  const taskChecks: VerificationTaskCheck[] = (
    Array.isArray(raw.task_checks) ? (raw.task_checks as RawObj[]) : []
  ).flatMap((t) => {
    const status = asStr(t.status);
    if (status !== "READY" && status !== "LIMITED" && status !== "INSUFFICIENT") return [];
    return [
      {
        taskKey: asStr(t.task_key),
        label: asStr(t.label),
        status: status as VerificationTaskCheck["status"],
        detail: mapAiText(asStr(t.detail)),
      },
    ];
  });
  const category = asStr(raw.failure_category);
  const failureCategory = (
    Object.hasOwn(VERIFICATION_FAILURE_CATEGORY_LABELS, category)
      ? category
      : raw.failure_category === null
        ? null
        : undefined
  ) as VerificationFailureCategory | null | undefined;
  const summaryReason = asStr(raw.summary_reason).trim();
  const failed = layers.filter((l) => !l.passed);
  const failedDetails = failed.map((l) => l.detail.trim()).filter(Boolean);
  const limitedDetails = taskChecks
    .filter((t) => t.status !== "READY" && t.detail.trim())
    .map((t) => t.detail.trim());

  return {
    status,
    headline: asStr(raw.label).trim() || meta.label,
    summaryNote:
      summaryReason ||
      failedDetails.join("；") ||
      // Partial with every layer passed: the data-sufficiency note explains what is limited.
      (status === "partial" && !failed.length
        ? sufficiencyDetail || limitedDetails.join("；")
        : "") ||
      failed.map((l) => `第 ${l.layer} 层「${l.name}」未通过`).join("；") ||
      meta.description,
    repairRetryCount: asNum(raw.repair_retry_count, 0),
    layers,
    corrections: corrections.length > 0 ? corrections : undefined,
    missingDataItems:
      Array.isArray(raw.missing_data) && raw.missing_data.length > 0
        ? raw.missing_data.map((item) => mapAiText(String(item)))
        : undefined,
    failureCategory,
    summaryReason: summaryReason || undefined,
    engineUsed: asStr(raw.engine_used).trim() || undefined,
    fallbackReason: asStr(raw.fallback_reason).trim() || undefined,
    taskChecks: taskChecks.length > 0 ? taskChecks : undefined,
  };
}

export function mapBackendChart(raw: RawObj): AiChartSpec {
  const xAxisRaw = raw.xAxis ?? raw.x_axis;
  const xAxis = Array.isArray(xAxisRaw) ? xAxisRaw.map(String) : [];
  const rawSeries = Array.isArray(raw.series) ? (raw.series as RawObj[]) : [];
  const series: AiChartSeries[] = rawSeries.map((s) => ({
    name: asStr(s.name),
    metricKey: s.metricKey ? (asStr(s.metricKey) as MetricKey) : undefined,
    type: asStr(s.type) === "bar" ? "bar" : "line",
    dashed: Boolean(s.dashed) || asStr(s.line_style) === "dashed",
    color: s.color ? asStr(s.color) : "#0EA5A4",
    unit: asStr(s.unit),
    yAxisIndex: s.yAxisIndex === 1 ? 1 : 0,
    data: Array.isArray(s.data)
      ? s.data.map((pt) => (pt === null || pt === undefined ? null : Number(pt)))
      : [],
    confidenceLow: Array.isArray(s.confidenceLow)
      ? s.confidenceLow.map((pt) => (pt === null || pt === undefined ? null : Number(pt)))
      : undefined,
    confidenceHigh: Array.isArray(s.confidenceHigh)
      ? s.confidenceHigh.map((pt) => (pt === null || pt === undefined ? null : Number(pt)))
      : undefined,
  }));

  const provRaw = asStr(raw.provenance, "SIMULATED");
  const provenance: AiChartSpec["provenance"] =
    provRaw === "LIVE_DEVICE" ||
    provRaw === "MIXED" ||
    provRaw === "MODEL_INFERENCE" ||
    provRaw === "MANUAL_ENTRY"
      ? provRaw
      : "SIMULATED";

  return {
    id: asStr(raw.id, `chart-${Date.now()}`),
    title: mapAiText(asStr(raw.title, "临床监测分析图")),
    subtitle: raw.subtitle ? asStr(raw.subtitle) : undefined,
    provenance,
    modelVersion: raw.modelVersion
      ? mapAiText(asStr(raw.modelVersion))
      : raw.model_version
        ? mapAiText(asStr(raw.model_version))
        : undefined,
    xAxis,
    yAxisLeftName: asStr(raw.yAxisLeftName, "数值"),
    yAxisRightName: raw.yAxisRightName ? asStr(raw.yAxisRightName) : undefined,
    series,
  };
}

export function mapAiReport(raw: RawObj): AiReport {
  const rawCharts = Array.isArray(raw.charts) ? (raw.charts as RawObj[]) : [];
  const rawCitations = Array.isArray(raw.citations) ? (raw.citations as RawObj[]) : [];
  const rawVer = (raw.verification as RawObj | undefined) ?? {
    status: raw.verification_status ?? "unverified",
  };
  return {
    id: asNum(raw.id),
    woundId: asNum(raw.wound_id),
    sessionId: asOptNum(raw.session_id),
    woundStage: (asStr(raw.wound_stage, "INFLAMMATION") as WoundStage) || "INFLAMMATION",
    infectionRiskScore: asOptNum(raw.infection_risk_score),
    riskScoreModelVersion: raw.risk_score_model_version
      ? asStr(raw.risk_score_model_version)
      : null,
    riskScoreAssessedAt: asOptIso(raw.risk_score_assessed_at),
    riskScoreUnavailableReason: raw.risk_score_unavailable_reason
      ? asStr(raw.risk_score_unavailable_reason)
      : null,
    predictedHealingDays: asOptNum(raw.predicted_healing_days),
    lacsReleaseAdvice: asStr(raw.lacs_release_advice),
    summaryMd: mapAiText(asStr(raw.summary_md)),
    charts: rawCharts.map(mapBackendChart),
    verification: mapVerification(rawVer),
    citations: rawCitations.map(mapEvidenceToCitation),
    modelUsed: asStr(raw.model_used, "微酶智护临床推理引擎 v1.0"),
    createdAt: asIso(raw.created_at),
  };
}

const AI_STAGE_DESCRIPTIONS: Record<AiPipelineStep["key"], string> = {
  intent: "识别分析问题",
  parallel_evidence: "趋势分析、愈合评估与文献检索",
  aggregate: "汇总监测事实与文献证据",
  draft: "整理待核验内容",
  verify: "核对数值、引用、证据、数据充分性与安全范围",
  emit: "展示核验结果",
};

const PIPELINE_STEP_KEYS = new Set([
  "intent",
  "parallel_evidence",
  "aggregate",
  "draft",
  "verify",
  "emit",
]);
const PIPELINE_STEP_STATUSES = new Set(["pending", "running", "done", "warn", "error"]);

/** Map a backend pipeline trace (SSE `stage` steps or persisted `pipeline_trace`). */
export function mapPipelineSteps(raw: unknown): AiPipelineStep[] {
  if (!Array.isArray(raw)) return [];
  const steps: AiPipelineStep[] = [];
  for (const item of raw as RawObj[]) {
    const key = asStr(item.key);
    const status = asStr(item.status, "pending");
    if (!PIPELINE_STEP_KEYS.has(key)) continue;
    steps.push({
      key: key as AiPipelineStep["key"],
      label: asStr(item.label),
      sublabel:
        AI_STAGE_DESCRIPTIONS[key as AiPipelineStep["key"]] ?? asStr(item.sublabel),
      status: (PIPELINE_STEP_STATUSES.has(status)
        ? status
        : "pending") as AiPipelineStep["status"],
      durationMs: item.duration_ms ? Number(item.duration_ms) : undefined,
    });
  }
  return steps;
}

/**
 * Map one persisted AI conversation session.
 *
 * Messages are tagged with the CURRENT wound context only when the server record itself
 * belongs to that wound; a foreign session keeps its raw woundId and carries no messages,
 * so it can never be rendered under another wound.
 */
export function mapAiSession(
  raw: RawObj,
  context: { woundId: number; woundCode: string; patientName: string },
): AiSessionRecord {
  const sessionId = asNum(raw.id);
  const woundId = asOptNum(raw.wound_id);
  const messages: AiMessage[] = [];
  if (woundId === context.woundId) {
    const rawMessages = Array.isArray(raw.messages) ? (raw.messages as RawObj[]) : [];
    for (const item of rawMessages) {
      const role = asStr(item.role);
      const messageId = asNum(item.id);
      // A turn never crosses sessions; anything unexpected is dropped instead of shown.
      if (
        !messageId ||
        asNum(item.ai_session_id) !== sessionId ||
        (role !== "user" && role !== "assistant")
      ) {
        continue;
      }
      const message: AiMessage = {
        id: `hist-${sessionId}-${messageId}`,
        role,
        woundId: context.woundId,
        woundCode: context.woundCode,
        patientName: context.patientName,
        createdAt: asIso(item.created_at),
        content:
          role === "user" ? asStr(item.content) : mapAiText(asStr(item.content)),
        aiSessionId: sessionId,
        serverMessageId: messageId,
      };
      if (role === "assistant") {
        const verificationRaw = (item.verification as RawObj | undefined) ?? {};
        message.verification = mapVerification({
          ...verificationRaw,
          // The persisted status column is authoritative over the nested snapshot.
          status: asStr(item.verification_status) || asStr(verificationRaw.status),
        });
        message.pipelineSteps = mapPipelineSteps(item.pipeline_trace);
        message.charts = Array.isArray(item.charts)
          ? (item.charts as RawObj[]).map(mapBackendChart)
          : [];
        message.citations = Array.isArray(item.citations)
          ? (item.citations as RawObj[]).map(mapEvidenceToCitation)
          : [];
        message.modelUsed = asStr(item.model_used) || undefined;
      }
      messages.push(message);
    }
  }
  return {
    id: sessionId,
    userId: asNum(raw.user_id),
    woundId,
    title: asStr(raw.title, "临床辅助分析"),
    createdAt: asIso(raw.created_at),
    updatedAt: asIso(raw.updated_at),
    messages,
  };
}

export function mapPatientsPayload(rawPatients: RawObj[]): {
  patients: PatientRecord[];
  wounds: WoundRecord[];
  sessions: MonitoringSession[];
} {
  const patients: PatientRecord[] = [];
  const wounds: WoundRecord[] = [];
  const sessions: MonitoringSession[] = [];

  for (const p of rawPatients) {
    const pid = asNum(p.id);
    patients.push({
      id: pid,
      patientCode: asStr(p.patient_code),
      name: asStr(p.name),
      age: asNum(p.age),
      gender: asStr(p.gender) === "女" ? "女" : "男",
      ward: asStr(p.ward),
      bedNo: asStr(p.ward).split(" ").pop() || "住院部",
      baselineGlucose: asNum(p.baseline_glucose, 6.2),
      attendingDoctor: asStr(p.attending_doctor),
      departmentPhone: asStr(p.department_phone),
      emergencyContact: asStr(p.emergency_contact),
      careMode: asStr(p.care_mode) === "HOME_CARE" ? "HOME_CARE" : "CLINICAL",
      status: asStr(p.status) === "DISCHARGED" ? "DISCHARGED" : "ACTIVE",
      notes: asStr(p.notes),
    });

    const rawWounds = Array.isArray(p.wounds) ? (p.wounds as RawObj[]) : [];
    for (const w of rawWounds) {
      const wid = asNum(w.id);
      const coverage = Math.round(asNum(w.today_valid_coverage_pct, 92));
      const latestRead = w.latest_valid_reading as RawObj | null | undefined;
      const phStr = latestRead ? asNum(latestRead.ph_value).toFixed(2) : "--";
      const rosStr = latestRead ? asNum(latestRead.ros_umol).toFixed(1) : "--";
      const tempStr = latestRead ? asNum(latestRead.temp_c).toFixed(2) : "--";

      wounds.push({
        id: wid,
        patientId: pid,
        woundCode: asStr(w.wound_code),
        woundType: (asStr(w.wound_type, "DIABETIC_FOOT") as WoundType) || "DIABETIC_FOOT",
        woundSite: asStr(w.wound_site),
        initialAreaCm2: asNum(w.initial_area_cm2, 6.5),
        currentStage: (asStr(w.current_stage, "INFLAMMATION") as WoundStage) || "INFLAMMATION",
        nextDressingDueAt: asOptIso(w.next_dressing_due_at),
        status: asStr(w.status) === "HEALED" ? "HEALED" : "ACTIVE",
        onsetDate: asIso(w.onset_date),
        notes: asStr(w.notes),
        todayValidCoveragePct: coverage,
        todayObjectiveSummary: `今日监测快照：pH ${phStr}、ROS ${rosStr} μmol/L、温度 ${tempStr} °C，请结合主管医护随访建议执行护理。`,
        forecastEligible: Boolean(w.latest_measurement),
        predictedHealingDays: null,
        predictedHealingRangeDays: null,
        modelVersion: "lacs-zfms-v1.0",
      });

      if (w.active_session) {
        sessions.push(mapSession(w.active_session as RawObj));
      }
    }
  }

  return { patients, wounds, sessions };
}

const BATCH_IMPORT_ACTIVE = new Set(["QUEUED", "RUNNING", "COMPLETED"]);
const BATCH_ENDED = new Set(["FAILED", "CANCELLED"]);

function batchParseProgress(raw: unknown): BatchParseProgress | null {
  if (!raw || typeof raw !== "object") return null;
  const p = raw as RawObj;
  // A missing or malformed count stays unknown; it is never shown as a real zero.
  const count = (v: unknown) =>
    typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null;
  return {
    // The label is what the UI shows; the stage is kept as reported.
    stage: asStr(p.stage) as BatchParseProgress["stage"],
    label: asStr(p.label),
    completed: count(p.completed),
    total: count(p.total),
  };
}

function batchItem(r: RawObj): BatchImportItem {
  const attachment = [r.attachment_title, r.attachment_doi].filter(Boolean).join(" · ");
  const conflictKind = asStr(r.conflict_kind);
  const knownConflict = [
    "WEAK_MATCH",
    "MISSING_IDENTITY",
    "IDENTITY_CONFLICT",
    "CORRUPT_ATTACHMENT",
  ].includes(conflictKind);
  return {
    itemId: asNum(r.item_id),
    previewStatus: r.preview_status as BatchImportItem["previewStatus"],
    status: r.status as BatchImportItem["status"],
    title: asStr(r.title),
    titleZh: asStr(r.title_zh),
    year: asNum(r.year) || null,
    journal: asStr(r.journal),
    doi: asStr(r.doi_normalized ?? r.doi),
    pmid: asStr(r.pmid),
    collectionName: asStr(r.collection_name),
    authors: Array.isArray(r.authors) ? strings(r.authors).join("；") : asStr(r.authors),
    attachment: asStr(r.filename || r.attachment_name),
    identityConflict: r.identity_conflict === true,
    // An unknown or missing kind on an item that needs confirmation is never shown as "no
    // conflict": it falls back to the manual-confirmation tier instead of failing open.
    conflictKind: (knownConflict
      ? conflictKind
      : conflictKind === "NONE" || r.preview_status !== "NEEDS_CONFIRM"
        ? "NONE"
        : "WEAK_MATCH") as BatchConflictKind,
    attachmentDoi: asStr(r.attachment_doi).trim() || null,
    attachmentTitle: asStr(r.attachment_title).trim() || null,
    downgraded: r.downgraded === true,
    reason: [
      ...new Set(
        [
          r.error,
          r.fulltext_reason,
          r.reason,
          attachment && "附件信息 " + attachment,
          !r.error &&
            r.preview_status === "NEEDS_CONFIRM" &&
            (!r.title ? "缺少文献标题" : "请核对文献与附件是否匹配"),
        ].filter(Boolean),
      ),
    ].join(" · "),
    sourceType: (r.source_type ||
      r.suggested_source_type ||
      "SCI_PAPER") as BatchImportItem["sourceType"],
    evidenceLevel: (r.evidence_level ||
      r.suggested_evidence_level ||
      "LEVEL_2") as BatchImportItem["evidenceLevel"],
    woundTags: strings(r.wound_tags ?? r.suggested_wound_tags),
    contentScope: asStr(r.content_scope) || null,
    fulltextSourceChannel: asStr(
      r.fulltext_source_channel,
    ) as BatchImportItem["fulltextSourceChannel"],
    retryable: r.retryable === true,
  };
}
export function mapBatchSession(r: RawObj): BatchImportSessionDetail {
  const s = (r.summary ?? {}) as RawObj;
  const items = Array.isArray(r.items) ? r.items.map(batchItem) : [];
  const files = Array.isArray(r.files)
    ? r.files.map((f: RawObj) => ({
        fileIndex: asNum(f.file_index),
        filename: asStr(f.filename),
        sizeBytes: asNum(f.size_bytes),
        totalChunks: asNum(f.total_chunks),
        receivedChunks: Array.isArray(f.received_chunks) ? f.received_chunks.map(Number) : [],
      }))
    : [];
  if (!r.session_uid || !r.status) throw new Error("无法确认导入会话。");
  const status = r.status as BatchImportSessionDetail["status"];
  const totalItems = asOptNum(r.total_items);
  const selectedItems = asOptNum(r.selected_items);
  const retryTarget =
    r.retry_target === undefined
      ? undefined
      : r.retry_target === "PARSING" || r.retry_target === "IMPORT"
        ? r.retry_target
        : null;
  // The submitted selection is the only authoritative total while importing; a parse failure or
  // a cancel before submission never reports import counts.
  const importing =
    BATCH_IMPORT_ACTIVE.has(status) ||
    (BATCH_ENDED.has(status) &&
      retryTarget !== "PARSING" &&
      selectedItems !== null &&
      selectedItems > 0);
  return {
    sessionUid: asStr(r.session_uid),
    status,
    sourceKind: r.source_kind as BatchImportSessionDetail["sourceKind"],
    expiresAt: asStr(r.expires_at),
    chunkSize: asNum(r.chunk_size),
    files,
    items,
    attachments: Array.isArray(r.attachments)
      ? (r.attachments as RawObj[]).map((a) => ({
          key: asStr(a.key),
          filename: asStr(a.filename),
          doi: asStr(a.doi).trim() || null,
          title: asStr(a.title),
          assignedItemId: asOptNum(a.assigned_item_id),
        }))
      : [],
    error: asStr(r.error),
    total: importing ? selectedItems : totalItems,
    completed: asOptNum(r.completed_items),
    totalItems,
    selectedItems,
    parseProgress: batchParseProgress(r.parse_progress),
    retryTarget,
    success: asNum(r.imported_count),
    failed: asNum(r.failed_count),
    skipped: asNum(r.skipped_count),
    upgraded: asNum(r.upgraded_count),
    summary: {
      total: asNum(s.total),
      readyFulltext: asNum(s.ready_fulltext),
      missingAttachment: asNum(s.missing_attachment),
      duplicateInLibrary: asNum(s.duplicate_in_library),
      duplicateInBatch: asNum(s.duplicate_in_batch),
      upgradableAbstract: asNum(s.upgradable_abstract),
      upgradableMetadata: asNum(s.upgradable_metadata),
      needsConfirm: asNum(s.needs_confirm),
      parseFailed: asNum(s.parse_failed),
    },
  };
}
