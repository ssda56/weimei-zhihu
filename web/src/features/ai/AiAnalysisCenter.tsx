import { useRouteWoundContext, WoundSelectionPrompt } from "@/components/shared/WoundRoute";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  BookOpen,
  Database,
  FileCheck2,
  Send,
  Sparkles,
  Trash2,
} from "lucide-react";
import {
  archiveAiReportFromMessageApi,
  deleteAiSessionApi,
  fetchAiSessionsApi,
  generateAiReportApi,
  isAiSessionMismatch,
  USE_MOCK_DATA,
} from "@/api/service";
import {
  EVIDENCE_LEVEL_LABELS,
  limitedScopeLabel,
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
  type AiMessage,
  type AiReport,
  type AiSessionRecord,
  type WoundRecord,
  type LiteratureCitation,
} from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button, Dialog, SegmentedTabs } from "@/components/ui/Primitives";
import { formatMetricValue, METRIC_REGISTRY } from "@/config/metrics";
import { AiEmbeddedChart } from "@/features/ai/AiEmbeddedChart";
import { AiPipelineTracker } from "@/features/ai/AiPipelineTracker";
import { CitationDrawer } from "@/features/ai/CitationDrawer";
import { RagKnowledgeTab } from "@/features/ai/RagKnowledgeTab";
import { VerificationBanner } from "@/features/ai/VerificationBanner";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { formatFullDateTime } from "@/lib/formatters";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";
import { useWoundAiStream } from "@/features/ai/useWoundAiStream";

type CenterTab = "workspace" | "rag";

type WorkspaceMessage = AiMessage & { archived?: boolean };

function hasEligibleStatus(msg: WorkspaceMessage) {
  const status = msg.verification?.status;
  return status === "passed" || status === "partial" || status === "corrected";
}

function canArchive(msg: WorkspaceMessage) {
  return !USE_MOCK_DATA && !msg.archived && hasEligibleStatus(msg)
    && (msg.serverMessageId != null || msg.totalDurationMs != null) && !!msg.content.trim();
}

const QUICK_PROMPTS = [
  "评估近 24h 感染风险趋势与关键微环境拐点",
  "预测创面愈合周期与 4% LACS 释药状态",
  "解释换贴片及干预后 ROS 变化的时间关联",
  "生成完整结构化 AI 临床诊断报告",
];

export function AiAnalysisCenter() {
  const hydrated = useTelemetryStore((s) => s.hydrated);
  const userId = useAuthStore((s) => s.user?.userId ?? 0);
  const { wound, patient } = useRouteWoundContext();
  if (!hydrated) return <p>正在获取创面资料…</p>;
  if (!wound || !patient) return <WoundSelectionPrompt />;

  // A new key discards the entire conversation, including chart and drawer state, before paint.
  return (
    <WoundAiWorkspace
      key={`${userId}:${wound.patientId}:${wound.id}`}
      wound={wound}
      patientName={patient.name}
    />
  );
}

function WoundAiWorkspace({ wound, patientName }: { wound: WoundRecord; patientName: string }) {
  const devices = useTelemetryStore((s) => s.devices);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const addAiReport = useTelemetryStore((s) => s.addAiReport);

  const activeSession = sessions.find(
    (s) => s.woundId === wound.id && s.status === "ACTIVE",
  );
  const device = devices.find((d) => d.id === activeSession?.deviceId);
  const telemetry = useMemo(
    () =>
      selectSessionTelemetry(
        readingsByWound[wound.id] ?? [],
        kineticsByWound[wound.id] ?? [],
        activeSession?.id,
      ),
    [readingsByWound, kineticsByWound, wound.id, activeSession?.id],
  );
  const latestValid = telemetry.latestReading;
  const latestKinetics = telemetry.latestKinetics;
  const provenance = resolveSessionProvenance(latestValid, device);
  const readingHint = sessionReadingHint(activeSession, telemetry.readings);

  const [activeTab, setActiveTab] = useState<CenterTab>("workspace");
  const [question, setQuestion] = useState("");
  const { isStreaming, runStream, cancelStream } = useWoundAiStream(wound.id);
  const [activeCitation, setActiveCitation] = useState<LiteratureCitation | null>(null);
  const [savedNotice, setSavedNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [archivingMsgId, setArchivingMsgId] = useState<string | null>(null);
  const archiveLock = useRef(false);

  // AI conversation session of THIS wound only (null = a new, not yet persisted conversation).
  const [activeAiSessionId, setActiveAiSessionId] = useState<number | null>(null);
  const [historySessions, setHistorySessions] = useState<AiSessionRecord[]>([]);
  const [historyState, setHistoryState] = useState<"loading" | "ready" | "error">(
    USE_MOCK_DATA ? "ready" : "loading",
  );
  const [switchingSession, setSwitchingSession] = useState(false);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [sessionStatus, setSessionStatus] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<{ id: number; title: string } | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const deleteLock = useRef(false);
  const mountedRef = useRef(true);
  const currentWoundIdRef = useRef(wound.id);
  // Bumped by every conversation action; a stale history response can never land.
  const actionSeqRef = useRef(0);
  const listSeqRef = useRef(0);
  const historyAbortRef = useRef<AbortController | null>(null);
  const rejectedSessionIdsRef = useRef<Set<number>>(new Set());
  const messageSeqRef = useRef(0);

  const welcomeMessage = (): WorkspaceMessage => ({
    id: "welcome-msg",
    role: "assistant",
    woundId: wound.id,
    woundCode: wound.woundCode,
    patientName,
    createdAt: new Date().toISOString(),
    content: `### 欢迎使用微酶智护 AI 临床决策工作台

当前创面部位为 **${wound.woundSite}**。请选择下方快捷提问或输入临床问题。系统将在完成一致性检查后展示分析结果与参考文献。`,
  });
  const [messages, setMessages] = useState<WorkspaceMessage[]>(() => [welcomeMessage()]);
  const visibleMessages = messages.filter((msg) =>
    msg.woundId === wound.id && msg.woundCode === wound.woundCode && msg.patientName === patientName,
  );
  const latest = visibleMessages.at(-1);

  const isStillCurrent = (requestWoundId: number) =>
    mountedRef.current && currentWoundIdRef.current === requestWoundId;

  useLayoutEffect(() => {
    currentWoundIdRef.current = wound.id;
  });

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  /**
   * Load this wound's sessions. `restore` and `switch` change the conversation and are bound
   * to an action sequence; `list` only refreshes the session list.
   */
  const requestHistory = (action: "restore" | "switch" | "list", sessionId?: number) => {
    const requestWoundId = wound.id;
    const actionSeq = action === "list" ? null : ++actionSeqRef.current;
    const listSeq = ++listSeqRef.current;
    historyAbortRef.current?.abort();
    const controller = new AbortController();
    historyAbortRef.current = controller;
    if (action === "switch") {
      cancelStream();
      setSwitchingSession(true);
    }
    return fetchAiSessionsApi(
      requestWoundId,
      { woundCode: wound.woundCode, patientName },
      controller.signal,
    )
      .then((sessions) => {
        if (!isStillCurrent(requestWoundId)) return;
        if (actionSeq !== null && actionSeqRef.current !== actionSeq) return;
        // A session the server just refused for this wound stays out of this view.
        const list = sessions.filter((s) => !rejectedSessionIdsRef.current.has(s.id));
        if (listSeqRef.current === listSeq) setHistorySessions(list);
        setHistoryState("ready");
        if (action === "restore") {
          const latestSession = list[0];
          // Never fall back to an older session, and never overwrite a started conversation.
          if (latestSession && latestSession.messages.length > 0) {
            setMessages(latestSession.messages);
            setActiveAiSessionId(latestSession.id);
          }
        } else if (action === "switch") {
          const target = list.find((s) => s.id === sessionId);
          if (target) {
            setMessages(target.messages);
            setActiveAiSessionId(target.id);
            setSessionNotice(null);
            setSessionStatus(null);
          } else {
            setSessionNotice("该会话已不存在或不属于当前创面。");
          }
        }
      })
      .catch(() => {
        if (!isStillCurrent(requestWoundId)) return;
        if (actionSeq !== null && actionSeqRef.current !== actionSeq) return;
        if (action === "list") return;
        setHistoryState("error");
        if (action === "switch") setSessionNotice("历史会话加载失败，请稍后重试。");
      })
      .finally(() => {
        // Only the newest switch request may unlock the selector.
        if (
          action === "switch" &&
          actionSeqRef.current === actionSeq &&
          historyAbortRef.current === controller &&
          isStillCurrent(requestWoundId)
        ) {
          setSwitchingSession(false);
        }
      });
  };

  // Mount: restore the latest session of this wound (the workspace is keyed by user + wound).
  useEffect(() => {
    if (USE_MOCK_DATA) return;
    void requestHistory("restore");
    return () => {
      actionSeqRef.current += 1;
      historyAbortRef.current?.abort();
      historyAbortRef.current = null;
    };
  }, [wound.id, wound.woundCode, patientName]);

  const runAnalysis = (promptText: string) => {
    const cleanPrompt = promptText.trim();
    // A pending session switch must never be bypassed by a question bound to the old session.
    if (!cleanPrompt || isStreaming || switchingSession || deletingSession) return;

    const { id: requestWoundId, woundCode: requestWoundCode } = wound;
    const requestPatientName = patientName;
    const context = {
      woundId: requestWoundId,
      woundCode: requestWoundCode,
      patientName: requestPatientName,
      createdAt: new Date().toISOString(),
    };
    messageSeqRef.current += 1;
    const assistantId = `ai-${messageSeqRef.current}`;
    const userId = `user-${messageSeqRef.current}`;
    const updateAnswer = (patch: Partial<AiMessage>) =>
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId && m.woundId === requestWoundId ? { ...m, ...patch } : m,
        ),
      );
    const failAnswer = (content: string) =>
      updateAnswer({
        content,
        verification: undefined,
        pipelineSteps: [],
        charts: [],
        citations: [],
      });

    return runStream(
      {
        question: cleanPrompt,
        wound,
        latestReading: latestValid,
        latestKinetics,
        aiSessionId: activeAiSessionId,
      },
      {
        onStart: () => {
          // A question makes a pending restore or switch obsolete; refresh the session list only.
          actionSeqRef.current += 1;
          setSwitchingSession(false);
          void requestHistory("list");
          setMessages((prev) => [
            ...prev,
            { ...context, id: userId, role: "user", content: cleanPrompt },
            { ...context, id: assistantId, role: "assistant", content: "" },
          ]);
          setQuestion("");
          setSavedNotice(null);
          setSessionNotice(null);
          setSessionStatus(null);
        },
        onStage: (pipelineSteps) => updateAnswer({ pipelineSteps }),
        onVerification: (verification) => updateAnswer({ verification }),
        onChunk: (content) => updateAnswer({ content }),
        onCharts: (charts) => updateAnswer({ charts }),
        onCitations: (citations) => updateAnswer({ citations }),
        onDone: (totalDurationMs, meta) => {
          // The hook delivers callbacks only for the current wound and the current request.
          if (!isStillCurrent(requestWoundId)) return;
          updateAnswer({ totalDurationMs, serverMessageId: meta?.messageId });
          const nextSessionId = meta?.aiSessionId;
          if (nextSessionId) setActiveAiSessionId(nextSessionId);
          // Keep the session list (titles, order, stored turns) in step with the server.
          void requestHistory("list");
        },
        onError: (error) => {
          if (!isStillCurrent(requestWoundId)) return;
          if (isAiSessionMismatch(error)) {
            // Never reuse a refused session: start clean and keep it out of this view.
            if (activeAiSessionId !== null) {
              rejectedSessionIdsRef.current.add(activeAiSessionId);
            }
            setActiveAiSessionId(null);
            setMessages([welcomeMessage()]);
            setHistorySessions((prev) => prev.filter((s) => s.id !== activeAiSessionId));
            setSessionNotice("当前对话与该创面不匹配，已为您开启新对话，请重新提问。");
            return;
          }
          failAnswer("分析未完成，请重试。");
        },
      },
    );
  };

  const handleNewConversation = () => {
    if (deletingSession) return;
    cancelStream();
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    actionSeqRef.current += 1;
    setSwitchingSession(false);
    setActiveAiSessionId(null);
    setMessages([welcomeMessage()]);
    setQuestion("");
    setSavedNotice(null);
    setSessionNotice(null);
    setSessionStatus(null);
  };

  const handleSelectSession = (sessionId: number) => {
    if (deletingSession || sessionId === activeAiSessionId) return;
    void requestHistory("switch", sessionId);
  };

  const handleOpenDelete = () => {
    if (activeAiSessionId === null || isStreaming || switchingSession || deletingSession) return;
    const target = historySessions.find((s) => s.id === activeAiSessionId);
    setDeleteError(null);
    setSessionStatus(null);
    setPendingDelete({
      id: activeAiSessionId,
      title: target?.title || `会话 #${activeAiSessionId}`,
    });
  };

  const handleCancelDelete = () => {
    if (deletingSession) return;
    setPendingDelete(null);
    setDeleteError(null);
  };

  const handleConfirmDelete = async () => {
    const target = pendingDelete;
    if (!target || deletingSession || deleteLock.current) return;
    const requestWoundId = wound.id;
    deleteLock.current = true;
    setDeletingSession(true);
    setDeleteError(null);
    // Invalidate pending history responses so a stale list cannot restore the deleted row.
    actionSeqRef.current += 1;
    listSeqRef.current += 1;
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    try {
      await deleteAiSessionApi(target.id);
      if (!isStillCurrent(requestWoundId)) return;
      setHistorySessions((prev) => prev.filter((s) => s.id !== target.id));
      if (activeAiSessionId === target.id) {
        setActiveAiSessionId(null);
        setMessages([welcomeMessage()]);
        setQuestion("");
        setSavedNotice(null);
        setActiveCitation(null);
      }
      setPendingDelete(null);
      setSessionNotice(null);
      setSessionStatus(`已删除会话「${target.title}」。`);
    } catch (error) {
      if (!isStillCurrent(requestWoundId)) return;
      if (error instanceof Error && error.message.startsWith("API 404:")) {
        // Already deleted elsewhere: reconcile the view instead of offering a futile retry.
        setHistorySessions((prev) => prev.filter((s) => s.id !== target.id));
        if (activeAiSessionId === target.id) {
          setActiveAiSessionId(null);
          setMessages([welcomeMessage()]);
          setQuestion("");
          setSavedNotice(null);
          setActiveCitation(null);
        }
        setPendingDelete(null);
        setSessionNotice("该会话已不存在，已从当前视图移除。");
        setSessionStatus(null);
        void requestHistory("list");
      } else {
        setDeleteError("删除失败，会话仍保留。请检查网络连接后重试。");
      }
    } finally {
      deleteLock.current = false;
      setDeletingSession(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runAnalysis(question);
  };

  const handleSaveLatestAsReport = async (msg: WorkspaceMessage) => {
    if (!msg.verification || msg.woundId !== wound.id) return;
    if (
      useUiStore.getState().selectedWoundId !== msg.woundId ||
      msg.woundCode !== wound.woundCode || msg.patientName !== patientName ||
      !canArchive(msg) || archiveLock.current
    ) return;

    const targetId = msg.woundId;
    const requestWoundId = wound.id;
    const target = `${msg.patientName}（${msg.woundCode}）`;
    archiveLock.current = true;
    setArchivingMsgId(msg.id);
    setSavedNotice(null);
    try {
      let report: AiReport;
      if (msg.serverMessageId != null) {
        try {
          report = await archiveAiReportFromMessageApi(targetId, msg.serverMessageId);
        } catch (error) {
          // Only a non-archivable/legacy snapshot triggers the slower full report generation.
          if (!(error instanceof Error && error.message.startsWith("API 409:"))) throw error;
          setSavedNotice({
            error: false,
            text: "该会话不包含完整正式报告快照，正在生成完整报告，请稍候…",
          });
          report = await generateAiReportApi(targetId);
        }
      } else {
        setSavedNotice({ error: false, text: "正在生成完整正式报告，请稍候…" });
        report = await generateAiReportApi(targetId);
      }
      // A late response must never touch another wound's UI after a switch or unmount.
      if (!isStillCurrent(requestWoundId)) return;
      if (report.woundId !== targetId || !report.id) {
        setSavedNotice({ error: true, text: `无法确认${target}的报告归属，请核对报告列表。` });
        return;
      }
      addAiReport(targetId, report);
      setMessages((prev) => prev.map((m) =>
        m.id === msg.id && m.woundId === targetId ? { ...m, archived: true } : m,
      ));
      setSavedNotice({ error: false, text: `已生成并保存至${target}「AI 报告」列表。` });
    } catch {
      if (!isStillCurrent(requestWoundId)) return;
      setSavedNotice({ error: true, text: `${target}报告归档失败，请核对报告列表后重试。` });
    } finally {
      archiveLock.current = false;
      if (isStillCurrent(requestWoundId)) setArchivingMsgId(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* Header & Top 2-Tab Switch */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-ink-primary tracking-tight">
            AI 临床分析中心
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            三路并行取证 · 先校验后输出 · 医学文献原文溯源
          </p>
        </div>
        <SegmentedTabs<CenterTab>
          layoutGroup="ai-center-main-tab"
          value={activeTab}
          onChange={setActiveTab}
          items={[
            {
              value: "workspace",
              label: "AI 临床决策工作台",
              icon: <Sparkles className="w-3.5 h-3.5" />,
            },
            {
              value: "rag",
              label: "医学知识库管理",
              icon: <Database className="w-3.5 h-3.5" />,
            },
          ]}
        />
      </div>

      {activeTab === "rag" ? (
        <RagKnowledgeTab onSourceChange={(ids, removed) => {
          const update = (cite: LiteratureCitation) => ids.includes(cite.docId)
            ? { ...cite, sourceRemoved: removed, sourceStatusLabel: null }
            : cite;
          setMessages(prev => prev.map(msg => msg.citations
            ? { ...msg, citations: msg.citations.map(update) }
            : msg));
          useTelemetryStore.setState(({ aiReportsByWound }) => ({
            aiReportsByWound: Object.fromEntries(Object.entries(aiReportsByWound).map(
              ([id, reports]) => [id, reports.map(report => ({
                ...report, citations: report.citations.map(update),
              }))],
            )),
          }));
        }} />
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
          {/* Left 4 Cols: Clinical Context */}
          <aside className="xl:col-span-4 space-y-4">
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink-primary">
                  当前授权临床上下文
                </h3>
                {provenance ? (
                  <DataProvenanceBadge kind={provenance} />
                ) : (
                  <span className="text-[11px] text-ink-secondary">{readingHint}</span>
                )}
              </div>

              <div className="rounded-xl bg-subtle/70 border border-hairline p-3 text-xs space-y-1">
                <div className="font-semibold text-ink-primary">
                  {patientName} · {wound.woundCode}
                </div>
                <div className="text-ink-secondary">
                  {WOUND_TYPE_LABELS[wound.woundType]} · {wound.woundSite} ·{" "}
                  {WOUND_STAGE_LABELS[wound.currentStage]}
                </div>
                <div className="grid grid-cols-2 gap-2 pt-2 tabular-nums">
                  <div>
                    <span className="text-ink-secondary">pH：</span>
                    <span className="font-semibold">
                      {formatMetricValue("ph", latestValid?.phValue)}
                    </span>
                  </div>
                  <div>
                    <span className="text-ink-secondary">ROS：</span>
                    <span className="font-semibold">
                      {formatMetricValue("ros", latestValid?.rosUmol)} {METRIC_REGISTRY.ros.unit}
                    </span>
                  </div>
                  <div>
                    <span className="text-ink-secondary">葡萄糖：</span>
                    <span className="font-semibold">
                      {formatMetricValue("glucose", latestValid?.glucoseMmol)}{" "}
                      {METRIC_REGISTRY.glucose.unit}
                    </span>
                  </div>
                  <div>
                    <span className="text-ink-secondary">温度：</span>
                    <span className="font-semibold">
                      {formatMetricValue("temp", latestValid?.tempC)} {METRIC_REGISTRY.temp.unit}
                    </span>
                  </div>
                </div>
              </div>
              <div className="space-y-1.5 pt-1 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-ink-secondary shrink-0">AI 会话</span>
                  {historySessions.length > 0 ? (
                    <select
                      aria-label="当前创面的 AI 会话"
                      value={activeAiSessionId ?? ""}
                      disabled={isStreaming || switchingSession || deletingSession}
                      onChange={(e) => {
                        const value = e.target.value;
                        if (value === "") handleNewConversation();
                        else handleSelectSession(Number(value));
                      }}
                      className="min-w-0 flex-1 px-2 py-1 rounded-lg bg-subtle border border-hairline text-ink-primary"
                    >
                      <option value="">新对话（未开始）</option>
                      {activeAiSessionId !== null &&
                      !historySessions.some((s) => s.id === activeAiSessionId) ? (
                        <option value={activeAiSessionId}>当前会话 #{activeAiSessionId}</option>
                      ) : null}
                      {historySessions.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.title} · {formatFullDateTime(s.updatedAt)}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="text-ink-secondary">
                      {activeAiSessionId === null ? "新对话" : `会话 #${activeAiSessionId}`}
                    </span>
                  )}
                  <Button
                    size="xs"
                    variant="outline"
                    disabled={deletingSession}
                    onClick={handleNewConversation}
                  >
                    新建对话
                  </Button>
                  <Button
                    size="xs"
                    variant="outline"
                    className="border-red-200 text-red-600 hover:bg-red-50"
                    disabled={
                      activeAiSessionId === null || isStreaming || switchingSession || deletingSession
                    }
                    onClick={handleOpenDelete}
                    aria-label="删除当前 AI 会话"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    删除会话
                  </Button>
                </div>
                {historyState === "loading" ? (
                  <p className="text-[11px] text-ink-secondary">正在加载该创面的历史会话…</p>
                ) : historyState === "error" ? (
                  <p role="alert" className="text-[11px] text-red-700">
                    历史会话加载失败，当前仅显示新对话。
                  </p>
                ) : null}
                {sessionNotice ? (
                  <p role="alert" className="text-[11px] text-amber-800">{sessionNotice}</p>
                ) : null}
                {sessionStatus ? (
                  <p role="status" className="text-[11px] text-emerald-700">{sessionStatus}</p>
                ) : null}
              </div>
            </div>
          </aside>

          {/* Right 8 Cols: Conversation & Report Area */}
          <section className="xl:col-span-8 space-y-4">
            {/* Persistent Auto-Collapsing Verify-Before-Emit Pipeline Tracker */}
            <AiPipelineTracker
              steps={latest?.pipelineSteps ?? []}
              isRunning={isStreaming}
              verificationStatus={latest?.verification?.status}
              totalDurationMs={latest?.totalDurationMs}
              citationCount={latest?.citations?.length}
            />

            {/* Message Feed */}
            <div className="space-y-4">
              {visibleMessages.map((msg) => {
                if (msg.role === "user") {
                  return (
                    <div key={msg.id} className="flex justify-end">
                      <div className="max-w-2xl rounded-2xl rounded-tr-md bg-brand text-white px-4 py-2.5 text-sm shadow-sm">
                        {msg.content}
                      </div>
                    </div>
                  );
                }

                return (
                  <article
                    key={msg.id}
                    className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 sm:p-5 space-y-4"
                  >
                    <div className="text-xs font-semibold text-ink-secondary">
                      归属上下文：{msg.patientName} · {msg.woundCode}
                    </div>
                    {/* 1. Six-State Verification Banner */}
                    {msg.verification ? (
                      <VerificationBanner verification={msg.verification} />
                    ) : null}

                    {/* 2. Horizontal Sources Strip */}
                    {msg.citations && msg.citations.length > 0 ? (
                      <div className="space-y-1.5">
                        <div className="text-[11px] font-semibold text-ink-secondary flex items-center gap-1.5">
                          <BookOpen className="w-3.5 h-3.5 text-brand" />
                          <span>参考文献（点击查看原文）</span>
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                          {msg.citations.map((cite) => (
                            <button
                              key={cite.id}
                              type="button"
                              onClick={() => setActiveCitation(cite)}
                              className="text-left rounded-xl bg-subtle/60 hover:bg-brand-soft/60 border border-hairline hover:border-brand/40 p-2.5 transition-colors space-y-1"
                            >
                              <div className="flex items-center justify-between gap-1">
                                <span className="px-1.5 py-0.2 rounded-full bg-blue-50 text-blue-700 border border-blue-200 text-[10px] font-bold">
                                  [{cite.id}]
                                  {limitedScopeLabel(cite.contentScope) && (
                                    <span className="ml-1 rounded bg-amber-50 px-1 text-amber-900">
                                      {limitedScopeLabel(cite.contentScope)}
                                    </span>
                                  )}
                                  {cite.sourceRemoved && <span className="ml-1 text-amber-800">已移出</span>}
                                </span>
                                <span className="text-[10px] font-mono text-ink-secondary">
                                  {EVIDENCE_LEVEL_LABELS[cite.evidenceLevel] ?? "证据等级未标注"}{cite.year ? " · " + cite.year : ""}
                                </span>
                              </div>
                              <div className="text-xs font-semibold text-ink-primary line-clamp-2 leading-snug">
                                {cite.title}
                              </div>
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : null}

                    {/* 3. Verified Markdown Body (strictly never streamed before verification!) */}
                    {msg.content ? (
                      <SafeMarkdown
                        content={msg.content}
                        citations={msg.citations}
                        onCitationClick={(cite) => setActiveCitation(cite)}
                      />
                    ) : (
                      <div className="text-xs text-ink-secondary py-2">
                        正在分析创面资料并核验结果…
                      </div>
                    )}

                    {/* 4. Embedded Interactive ECharts */}
                    {msg.charts && msg.charts.length > 0 ? (
                      <div className="space-y-3 pt-1">
                        {msg.charts.map((chart) => (
                          <AiEmbeddedChart key={chart.id} spec={chart} />
                        ))}
                      </div>
                    ) : null}

                    {/* Save as persisted report action */}
                    {msg.verification ? (
                      <div className="pt-2.5 border-t border-hairline flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-secondary">
                        <span>
                          {!hasEligibleStatus(msg)
                            ? "当前结果未通过核验或数据不足，暂不可归档为正式报告。"
                            : msg.totalDurationMs != null
                              ? `分析耗时 ${(msg.totalDurationMs / 1000).toFixed(1)} 秒`
                              : msg.serverMessageId != null
                                ? "已校验会话记录，可归档为正式报告。"
                                : "分析完成后可生成报告。"}
                        </span>
                        <Button
                          size="xs"
                          variant="outline"
                          disabled={!canArchive(msg) || archivingMsgId !== null}
                          onClick={() => void handleSaveLatestAsReport(msg)}
                        >
                          <FileCheck2 className="w-3.5 h-3.5" />
                          <span>
                            {msg.archived
                              ? `${msg.woundCode} 正式报告已归档`
                              : archivingMsgId === msg.id
                                ? `正在生成并归档 ${msg.woundCode} 正式报告…`
                                : `生成并归档 ${msg.woundCode} 正式报告`}
                          </span>
                        </Button>
                      </div>
                    ) : null}
                  </article>
                );
              })}
            </div>

            {savedNotice ? (
              <div
                role={savedNotice.error ? "alert" : "status"}
                className={`rounded-xl border px-3.5 py-2 text-xs font-medium ${
                  savedNotice.error
                    ? "bg-red-50 border-red-200 text-red-800"
                    : "bg-emerald-50 border-emerald-200 text-emerald-800"
                }`}
              >
                {savedNotice.text}
              </div>
            ) : null}

            {/* Bottom Prompt Input & 4 Clinical Quick-Prompt Pills */}
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex flex-wrap gap-1.5">
                {QUICK_PROMPTS.map((qp) => (
                  <button
                    key={qp}
                    type="button"
                    disabled={isStreaming || switchingSession || deletingSession}
                    onClick={() => void runAnalysis(qp)}
                    className="px-3 py-1 rounded-full bg-subtle hover:bg-brand-soft border border-hairline hover:border-brand/30 text-xs text-ink-primary transition-colors disabled:opacity-50"
                  >
                    {qp}
                  </button>
                ))}
              </div>
              <form onSubmit={handleSubmit} className="flex gap-2">
                <input
                  type="text"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  disabled={isStreaming || switchingSession || deletingSession}
                  placeholder={`向微酶智护 AI 提问关于 ${wound.woundCode} 的临床趋势、释药或愈合分析...`}
                  className="flex-1 px-3.5 py-2.5 rounded-xl bg-subtle/70 border border-hairline text-sm text-ink-primary focus:outline-none focus:border-brand"
                />
                <Button
                  type="submit"
                  disabled={isStreaming || switchingSession || deletingSession || !question.trim()}
                >
                  <Send className="w-4 h-4" />
                  <span>分析</span>
                </Button>
              </form>
            </div>
          </section>
        </div>
      )}

      {/* Slide-out Citation Original Text Highlighter Drawer */}
      <CitationDrawer
        citation={activeCitation}
        onClose={() => setActiveCitation(null)}
      />

      {pendingDelete ? (
        <Dialog
          open
          closeDisabled={deletingSession}
          onClose={handleCancelDelete}
          title="删除 AI 会话？"
          description={`会话 #${pendingDelete.id}`}
        >
          <div className="space-y-3 text-sm leading-relaxed">
            <p>
              即将永久删除会话「<strong className="break-words">{pendingDelete.title}</strong>」及其全部对话消息。
            </p>
            <p className="rounded-xl p-3 bg-red-50 text-red-800">
              <strong>删除后无法恢复。</strong>其他 AI 会话及已归档的 AI 报告不受影响。
            </p>
            {deleteError ? (
              <p role="alert" className="rounded-xl p-3 bg-red-50 text-red-800">
                {deleteError}
              </p>
            ) : null}
            <div className="flex justify-end gap-2">
              <Button
                variant="secondary"
                disabled={deletingSession}
                onClick={handleCancelDelete}
              >
                取消
              </Button>
              <Button
                variant="outline"
                className="border-red-200 text-red-600 hover:bg-red-50"
                disabled={deletingSession}
                onClick={() => void handleConfirmDelete()}
              >
                <Trash2 className="w-4 h-4" />
                {deletingSession ? "正在删除…" : "确认删除会话"}
              </Button>
            </div>
          </div>
        </Dialog>
      ) : null}
    </div>
  );
}
