/** AI report archive, conversation session, and verified SSE streaming APIs. */

import { apiFetch, apiStreamSse, currentToken, USE_MOCK_DATA } from "@/api/client";
import {
  mapAiReport,
  mapAiSession,
  mapAiText,
  mapBackendChart,
  mapEvidenceToCitation,
  mapPipelineSteps,
  mapVerification,
} from "@/api/mappers";
import { buildAiDemoPayload } from "@/api/mockData";
import type {
  AiChartSpec,
  AiPipelineStep,
  AiReport,
  AiSessionRecord,
  AiStreamDoneMeta,
  KineticsAssessment,
  LiteratureCitation,
  SensorReading,
  VerificationResult,
  VerificationStatus,
  WoundRecord,
} from "@/api/types";

export interface StreamAiCallbacks {
  onStage: (steps: AiPipelineStep[]) => void;
  onVerification: (verification: VerificationResult) => void;
  onChunk: (accumulatedText: string) => void;
  onCharts: (charts: AiChartSpec[]) => void;
  onCitations: (citations: LiteratureCitation[]) => void;
  onDone: (totalDurationMs: number, meta?: AiStreamDoneMeta) => void;
  onError?: (error: Error) => void;
}

/** The server refused a reused AI session because it does not belong to this wound. */
export class AiSessionMismatchError extends Error {
  readonly sessionMismatch = true;
  constructor() {
    super("当前对话与该创面不匹配，已开启新对话，请重新提问。");
    this.name = "AiSessionMismatchError";
  }
}

export function isAiSessionMismatch(error: unknown): boolean {
  return error instanceof AiSessionMismatchError;
}

const positiveInt = (value: unknown) => {
  const n = Number(value);
  return Number.isInteger(n) && n > 0 ? n : undefined;
};

export async function deleteAiReportApi(woundId: number, reportId: number): Promise<void> {
  if (!Number.isInteger(woundId) || woundId <= 0 || !Number.isInteger(reportId) || reportId <= 0) {
    throw new Error("无效的 AI 报告。");
  }
  if (USE_MOCK_DATA) return;
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}/${reportId}`, {
    method: "DELETE",
    token: currentToken(),
  });
  if (positiveInt(raw?.id) !== reportId || raw?.deleted !== true) {
    throw new Error("无法确认报告删除结果，请刷新 AI 报告列表核对。");
  }
}

export async function generateAiReportApi(woundId: number): Promise<AiReport> {
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}`, {
    method: "POST",
    token: currentToken(),
  });
  return mapAiReport(raw);
}

/** Persist a complete verified report message without rerunning AI/RAG when its snapshot exists. */
export async function archiveAiReportFromMessageApi(
  woundId: number,
  messageId: number,
): Promise<AiReport> {
  if (!Number.isInteger(messageId) || messageId <= 0) {
    throw new Error("无效的 AI 会话消息。");
  }
  const raw = await apiFetch<Record<string, unknown>>(`/ai/reports/${woundId}/archive`, {
    method: "POST",
    token: currentToken(),
    body: JSON.stringify({ message_id: messageId }),
  });
  return mapAiReport(raw);
}

/**
 * Historical AI sessions of ONE wound, newest first. Records of any other wound are dropped
 * here as well as in the mapper, so a mixed list can never reach a wound-scoped view.
 */
export async function fetchAiSessionsApi(
  woundId: number,
  context: { woundCode: string; patientName: string },
  signal?: AbortSignal,
): Promise<AiSessionRecord[]> {
  if (USE_MOCK_DATA) return [];
  const rows = await apiFetch<Record<string, unknown>[]>(`/ai/sessions?wound_id=${woundId}`, {
    token: currentToken(),
    signal,
  });
  return rows
    .map((row) => mapAiSession(row, { woundId, ...context }))
    .filter((session) => session.woundId === woundId);
}

/** Permanently delete one owned AI conversation; the server confirms this exact session id. */
export async function deleteAiSessionApi(aiSessionId: number): Promise<void> {
  if (!Number.isInteger(aiSessionId) || aiSessionId <= 0) {
    throw new Error("无效的 AI 会话。");
  }
  if (USE_MOCK_DATA) return;
  const raw = await apiFetch<Record<string, unknown>>(`/ai/sessions/${aiSessionId}`, {
    token: currentToken(),
    method: "DELETE",
  });
  if (positiveInt(raw?.id) !== aiSessionId || raw?.deleted !== true) {
    throw new Error("无法确认会话删除结果，请刷新历史会话核对。");
  }
}

interface StreamAiParams {
  question: string;
  wound: WoundRecord;
  latestReading: SensorReading | undefined;
  latestKinetics: KineticsAssessment | undefined;
  forcedStatus?: VerificationStatus;
  patientSafeMode?: boolean;
  /** Reused only within the same wound; a positive integer is sent as ai_session_id. */
  aiSessionId?: number | null;
}

function handleAiErrorEvent(rawData: Record<string, unknown>, callbacks: StreamAiCallbacks): boolean {
  const err =
    String(rawData.code ?? "") === "session_mismatch"
      ? new AiSessionMismatchError()
      : new Error(String(rawData.message ?? "分析请求中断，请重试。"));
  if (!callbacks.onError) throw err;
  callbacks.onError(err);
  return true;
}

function handleAiDoneEvent(
  rawData: Record<string, unknown>,
  latestSteps: AiPipelineStep[],
  start: number,
  callbacks: StreamAiCallbacks,
): boolean {
  if (latestSteps.length > 0) {
    const finalized = latestSteps.map((s, idx) =>
      idx === latestSteps.length - 1 ? { ...s, status: "done" as const } : s,
    );
    callbacks.onStage(finalized);
  }
  callbacks.onDone(Number(rawData.total_duration_ms ?? Math.round(performance.now() - start)), {
    aiSessionId: positiveInt(rawData.ai_session_id),
    messageId: positiveInt(rawData.message_id),
  });
  return true;
}

function createAiSseDispatcher(start: number, callbacks: StreamAiCallbacks) {
  let latestSteps: AiPipelineStep[] = [];
  return ({ event, data }: { event: string; data: Record<string, unknown> }): boolean | void => {
    if (event === "stage" && Array.isArray(data.steps)) {
      latestSteps = mapPipelineSteps(data.steps);
      callbacks.onStage(latestSteps);
    } else if (event === "verification") {
      callbacks.onVerification(mapVerification(data));
    } else if (event === "verified_chunk") {
      callbacks.onChunk(mapAiText(String(data.accumulated ?? data.delta ?? "")));
    } else if (event === "charts" && Array.isArray(data.charts)) {
      callbacks.onCharts((data.charts as Record<string, unknown>[]).map(mapBackendChart));
    } else if (event === "citations" && Array.isArray(data.citations)) {
      callbacks.onCitations(
        (data.citations as Record<string, unknown>[]).map(mapEvidenceToCitation),
      );
    } else if (event === "error") {
      return handleAiErrorEvent(data, callbacks);
    } else if (event === "done") {
      return handleAiDoneEvent(data, latestSteps, start, callbacks);
    }
  };
}

async function runMockAiAnalysis(
  params: StreamAiParams,
  callbacks: StreamAiCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const start = performance.now();
  const steps: AiPipelineStep[] = [
    { key: "intent", label: "意图理解", sublabel: "结构化查询意图识别", status: "pending" },
    {
      key: "parallel_evidence",
      label: "三路证据分析",
      sublabel: "趋势分析 / 愈合评估 / 文献检索并行",
      status: "pending",
    },
    { key: "aggregate", label: "证据汇总", sublabel: "汇总监测事实与文献证据", status: "pending" },
    {
      key: "draft",
      label: "结构化草稿",
      sublabel: "服务端缓冲，绝不裸推未校验正文",
      status: "pending",
    },
    {
      key: "verify",
      label: "五项一致性校验",
      sublabel: "数值·引用·证据·充分性·红线",
      status: "pending",
    },
    { key: "emit", label: "裁决并输出", sublabel: "内容一致性门禁放行", status: "pending" },
  ];
  const sleep = (ms: number) =>
    new Promise<void>((resolve, reject) => {
      const id = window.setTimeout(resolve, ms);
      signal?.addEventListener("abort", () => {
        window.clearTimeout(id);
        reject(new DOMException("Aborted", "AbortError"));
      });
    });
  const advance = async (idx: number, ms: number, end: AiPipelineStep["status"] = "done") => {
    steps[idx] = { ...steps[idx], status: "running" };
    callbacks.onStage([...steps]);
    await sleep(ms);
    steps[idx] = { ...steps[idx], status: end, durationMs: ms };
    callbacks.onStage([...steps]);
  };

  await advance(0, 180);
  await advance(1, 320);
  await advance(2, 180);
  await advance(3, 260);
  const targetStatus: VerificationStatus = params.forcedStatus ?? "passed";
  const verifyEnd: AiPipelineStep["status"] =
    targetStatus === "passed"
      ? "done"
      : targetStatus === "partial" || targetStatus === "corrected"
        ? "warn"
        : "error";
  await advance(4, 280, verifyEnd);

  const payload = buildAiDemoPayload(
    targetStatus,
    params.wound,
    params.latestReading,
    params.latestKinetics,
  );
  callbacks.onVerification(payload.verification);
  steps[5] = { ...steps[5], status: "running" };
  callbacks.onStage([...steps]);

  const fullText = payload.content;
  for (let offset = 36; offset <= fullText.length + 36; offset += 36) {
    callbacks.onChunk(fullText.slice(0, offset));
    await sleep(20);
  }
  callbacks.onCharts(payload.charts);
  callbacks.onCitations(payload.citations);
  const totalDurationMs = Math.round(performance.now() - start);
  steps[5] = { ...steps[5], status: "done", durationMs: 120 };
  callbacks.onStage([...steps]);
  callbacks.onDone(totalDurationMs);
}

export async function streamAiAnalysis(
  params: StreamAiParams,
  callbacks: StreamAiCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  if (!USE_MOCK_DATA) {
    const start = performance.now();
    await apiStreamSse("/ai/chat/stream", {
      body: {
        wound_id: params.wound.id,
        question: params.question,
        ...(Number.isInteger(params.aiSessionId) && Number(params.aiSessionId) > 0
          ? { ai_session_id: params.aiSessionId }
          : {}),
      },
      signal,
      interruptedMessage: "分析流连接异常中断，请重试。",
      onHttpError: (status) =>
        status === 409
          ? new AiSessionMismatchError()
          : new Error(`AI 分析请求失败 (${status})`),
      onEvent: createAiSseDispatcher(start, callbacks),
      onError: callbacks.onError,
    });
    return;
  }

  // Status-scenario preview path (used only when judge selects an explicit forcedStatus demo)
  await runMockAiAnalysis(params, callbacks, signal);
}
