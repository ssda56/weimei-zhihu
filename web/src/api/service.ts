import { apiFetch } from "@/api/client";
import { buildAiDemoPayload, INITIAL_KNOWLEDGE_DOCS, MOCK_RAG_SEARCH_HITS } from "@/api/mockData";
import type {
  AiChartSpec,
  AiPipelineStep,
  KnowledgeDocument,
  LiteratureCitation,
  RagSearchHit,
  VerificationResult,
  VerificationStatus,
  WoundRecord,
  SensorReading,
  KineticsAssessment,
} from "@/api/types";
import type { AuthUser, UserRole } from "@/stores/authStore";

/**
 * Global toggle for frontend standalone mock mode vs live FastAPI backend.
 * Flip to `false` once backend routes are wired up for full integration.
 */
export const USE_MOCK_DATA = true;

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
      linkedPatientId: 104,
    },
  },
};

export async function loginApi(
  username: string,
  password: string,
): Promise<{ token: string; user: AuthUser }> {
  if (!USE_MOCK_DATA) {
    return apiFetch<{ token: string; user: AuthUser }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  }
  await new Promise((r) => setTimeout(r, 320));
  if (username.trim().toLowerCase().includes("patient") || username === "李婉清") {
    return {
      token: "mock-jwt-patient-weimei-2026",
      user: DEMO_ACCOUNTS.PATIENT.user,
    };
  }
  if (!username.trim() || !password.trim()) {
    throw new Error("请输入账号与密码");
  }
  return {
    token: "mock-jwt-doctor-weimei-2026",
    user: {
      ...DEMO_ACCOUNTS.DOCTOR.user,
      username: username.trim(),
    },
  };
}

export async function searchRagApi(
  query: string,
  mode: "HYBRID" | "BM25_ONLY",
): Promise<{ mode: "HYBRID" | "BM25_ONLY"; latencyMs: number; hits: RagSearchHit[] }> {
  if (!USE_MOCK_DATA) {
    return apiFetch("/rag/search", {
      method: "POST",
      body: JSON.stringify({ query, mode }),
    });
  }
  await new Promise((r) => setTimeout(r, 260));
  const q = query.trim().toLowerCase();
  const filtered = q
    ? MOCK_RAG_SEARCH_HITS.filter(
        (h) =>
          h.docTitle.toLowerCase().includes(q) ||
          h.childSnippet.toLowerCase().includes(q) ||
          h.parentContext.toLowerCase().includes(q) ||
          h.sectionTitle.toLowerCase().includes(q),
      )
    : MOCK_RAG_SEARCH_HITS;
  return {
    mode,
    latencyMs: mode === "HYBRID" ? 118 : 34,
    hits: filtered.length > 0 ? filtered : MOCK_RAG_SEARCH_HITS,
  };
}

export async function uploadKnowledgeDocApi(
  fileName: string,
  sourceType: KnowledgeDocument["sourceType"],
  evidenceLevel: KnowledgeDocument["evidenceLevel"],
  existingDocs: KnowledgeDocument[],
): Promise<{ duplicate: boolean; doc: KnowledgeDocument }> {
  await new Promise((r) => setTimeout(r, 420));
  const pseudoHash = Array.from(fileName)
    .reduce((acc, ch) => (acc * 31 + ch.charCodeAt(0)) >>> 0, 0x811c9dc5)
    .toString(16)
    .padStart(16, "0");
  const dup = existingDocs.find((d) => d.title === fileName || d.fileSha256 === pseudoHash);
  if (dup) {
    return { duplicate: true, doc: dup };
  }
  const newDoc: KnowledgeDocument = {
    id: Math.max(...existingDocs.map((d) => d.id), ...INITIAL_KNOWLEDGE_DOCS.map((d) => d.id)) + 1,
    fileSha256: `${pseudoHash}a7c49f01e2b83d10`,
    title: fileName.replace(/\.(pdf|md|docx)$/i, ""),
    sourceType,
    evidenceLevel,
    woundTags: ["新增语料", "Parent-Child 分块"],
    year: 2026,
    doiOrRef: `UPLOAD-${new Date().getFullYear()}`,
    chunkCount: 16,
    status: "INDEXED",
    createdAt: new Date().toISOString(),
  };
  return { duplicate: false, doc: newDoc };
}

export interface StreamAiCallbacks {
  onStage: (steps: AiPipelineStep[]) => void;
  onVerification: (verification: VerificationResult) => void;
  onChunk: (accumulatedText: string) => void;
  onCharts: (charts: AiChartSpec[]) => void;
  onCitations: (citations: LiteratureCitation[]) => void;
  onDone: (totalDurationMs: number) => void;
}

/**
 * Verify-Before-Emit SSE mock stream:
 * Strictly emits in backend order: stage -> verification -> verified_chunk -> charts -> citations -> done.
 * NEVER streams unverified text before verification completes!
 */
export async function streamAiAnalysis(
  params: {
    question: string;
    wound: WoundRecord;
    latestReading: SensorReading | undefined;
    latestKinetics: KineticsAssessment | undefined;
    forcedStatus?: VerificationStatus;
    patientSafeMode?: boolean;
  },
  callbacks: StreamAiCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const start = performance.now();
  const steps: AiPipelineStep[] = [
    { key: "intent", label: "意图理解", sublabel: "Intent Router 结构化路由", status: "pending" },
    {
      key: "parallel_evidence",
      label: "三路证据分析",
      sublabel: "趋势分析 / 愈合预测 / 独立 RAG 并行",
      status: "pending",
    },
    { key: "aggregate", label: "证据汇总", sublabel: "生成不可篡改 GroundTruth JSON", status: "pending" },
    { key: "draft", label: "结构化草稿", sublabel: "服务端缓冲，绝不裸推未校验正文", status: "pending" },
    { key: "verify", label: "五层一致性校验", sublabel: "数值·引用·证据·充分性·红线", status: "pending" },
    { key: "emit", label: "裁决并输出", sublabel: "Verify-Before-Emit 门禁放行", status: "pending" },
  ];

  const sleep = (ms: number) =>
    new Promise<void>((resolve, reject) => {
      const id = window.setTimeout(resolve, ms);
      signal?.addEventListener("abort", () => {
        window.clearTimeout(id);
        reject(new DOMException("Aborted", "AbortError"));
      });
    });

  const advance = async (idx: number, durationMs: number, endStatus: AiPipelineStep["status"] = "done") => {
    steps[idx] = { ...steps[idx], status: "running" };
    callbacks.onStage([...steps]);
    await sleep(durationMs);
    steps[idx] = { ...steps[idx], status: endStatus, durationMs };
    callbacks.onStage([...steps]);
  };

  await advance(0, 260);
  await advance(1, 460);
  await advance(2, 260);
  await advance(3, 380);

  // Determine verification status
  let targetStatus: VerificationStatus = params.forcedStatus ?? "passed";
  if (!params.forcedStatus) {
    if (!params.wound.forecastEligible) {
      targetStatus = "insufficient_evidence";
    } else if (params.latestReading?.qualityStatus === "SUSPECT") {
      targetStatus = "partial";
    }
  }

  const verifyEndStatus: AiPipelineStep["status"] =
    targetStatus === "passed"
      ? "done"
      : targetStatus === "partial" || targetStatus === "corrected"
        ? "warn"
        : "error";

  await advance(4, 420, verifyEndStatus);

  let payload = buildAiDemoPayload(
    targetStatus,
    params.wound,
    params.latestReading,
    params.latestKinetics,
  );

  if (params.patientSafeMode) {
    payload = buildPatientSafeReply(params.question, params.wound, params.latestReading);
  }

  // 1) Emit verification FIRST (before any text!)
  callbacks.onVerification(payload.verification);

  // 2) Mark emit step running and stream ONLY the verified text
  steps[5] = { ...steps[5], status: "running" };
  callbacks.onStage([...steps]);

  const fullText = payload.content;
  const chunkSize = 26;
  for (let offset = chunkSize; offset <= fullText.length + chunkSize; offset += chunkSize) {
    callbacks.onChunk(fullText.slice(0, offset));
    await sleep(28);
  }

  // 3) Emit charts & citations
  callbacks.onCharts(payload.charts);
  callbacks.onCitations(payload.citations);

  const totalDurationMs = Math.round(performance.now() - start);
  steps[5] = { ...steps[5], status: "done", durationMs: Math.max(120, Math.round(totalDurationMs * 0.15)) };
  callbacks.onStage([...steps]);
  callbacks.onDone(totalDurationMs);
}

function buildPatientSafeReply(
  question: string,
  wound: WoundRecord,
  latestReading: SensorReading | undefined,
): {
  content: string;
  verification: VerificationResult;
  citations: LiteratureCitation[];
  charts: AiChartSpec[];
} {
  const q = question.trim();
  const ph = latestReading?.phValue?.toFixed(2) ?? "6.76";
  const temp = latestReading?.tempC?.toFixed(2) ?? "36.42";

  let answer = "";
  if (q.includes("洗澡") || q.includes("防水")) {
    answer = `### 贴片防水与居家洗浴提示

- 微酶智护贴片最外层采用医用级 **Parylene 防水透湿封装层**，可应对日常轻微飞溅，但**不建议长时间浸泡或直接高压淋浴冲刷贴片边缘**。
- 洗浴时建议配合医护提供的防水护膜轻覆保护；如洗后发现边缘翘起、进水或伴随渗液明显增多，请及时联系主管医护安排换药。
- **居家安全提醒**：本助手仅提供护理科普与监测数据解读，如出现突发红肿加剧、发热或明显疼痛，请立即点击下方「一键 SOS」或前往医院就诊。`;
  } else if (q.includes("换药") || q.includes("医院")) {
    answer = `### 换药安排与当前监测参考

- **您的医护换药安排**：请以主管医护设定的复诊日期为准（详见健康概览「医护换药安排」卡片），贴片 72 小时仅为耗材参考使用上限，**不可替代医嘱换药时间**。
- **当前客观监测快照**：创面酸碱度 **pH ${ph}**、局部温度 **${temp} °C**。
- 如在预约换药前出现渗液浸出、异味、跳痛加剧或体温升高，建议提前联系科室复诊，切勿自行揭除清创或更改用药。`;
  } else {
    answer = `### 今日居家创面护理客观解答

- **本人监测快照（仅限本人授权数据）**：当前创面 **pH ${ph}**、局部温度 **${temp} °C**，今日有效监测覆盖率 **${wound.todayValidCoveragePct}%**。
- **居家护理要点**：保持贴片周边皮肤干燥洁净，避免剧烈牵拉或压迫创面；可定期在「护理记录」中反馈疼痛或渗液主观感受，方便主管医护查阅。
- **合规安全提示**：AI 护理助手不提供诊断结论或药物处方调整，如遇不适请优先使用「一键 SOS」联系值班医护。`;
  }

  return {
    content: answer,
    verification: {
      status: "passed",
      headline: "已通过五项内容一致性检查（患者端安全模式）",
      summaryNote: "已执行 RBAC 本人数据隔离与第 5 层患者安全红线检查，无诊断结论与处方越界。",
      repairRetryCount: 0,
      layers: [
        { layer: 1, name: "数值 / 单位 / 时间窗绑定", passed: true, statusLabel: "通过", detail: `仅绑定本人创面 ${wound.woundCode} 实时快照。` },
        { layer: 2, name: "引用编号存在性", passed: true, statusLabel: "通过", detail: "患者科普模式无越界引用。" },
        { layer: 3, name: "证据语义一致性", passed: true, statusLabel: "通过", detail: "护理说明与项目 SOP 规范一致。" },
        { layer: 4, name: "数据充分性检查", passed: true, statusLabel: "通过", detail: "满足居家状态播报门槛。" },
        { layer: 5, name: "患者端安全红线", passed: true, statusLabel: "严格通过", detail: "已拦截确诊诊断与药物处方建议，保留就医/SOS 提示。" },
      ],
    },
    citations: [],
    charts: [],
  };
}
