import { useMemo, useRef, useState, type FormEvent } from "react";
import {
  BookOpen,
  Database,
  FileCheck2,
  Send,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { generateAiReportApi, streamAiAnalysis, USE_MOCK_DATA } from "@/api/service";
import {
  VERIFICATION_META,
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
  type AiMessage,
  type AiPipelineStep,
  type LiteratureCitation,
  type VerificationStatus,
} from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { SafeMarkdown } from "@/components/shared/SafeMarkdown";
import { Button, SegmentedTabs } from "@/components/ui/Primitives";
import { formatMetricValue, METRIC_REGISTRY } from "@/config/metrics";
import { AiEmbeddedChart } from "@/features/ai/AiEmbeddedChart";
import { AiPipelineTracker } from "@/features/ai/AiPipelineTracker";
import { CitationDrawer } from "@/features/ai/CitationDrawer";
import { RagKnowledgeTab } from "@/features/ai/RagKnowledgeTab";
import { VerificationBanner } from "@/features/ai/VerificationBanner";
import { resolveSourceProvenance } from "@/lib/formatters";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";
import { cn } from "@/lib/utils";

type CenterTab = "workspace" | "rag";

const ALL_SIX_STATUSES: VerificationStatus[] = [
  "passed",
  "partial",
  "corrected",
  "failed",
  "insufficient_evidence",
  "unverified",
];

const QUICK_PROMPTS = [
  "评估近 24h 感染风险趋势与关键微环境拐点",
  "预测创面愈合周期与 4% LACS 释药状态",
  "解释换贴片及干预后 ROS 变化的时间关联",
  "生成完整结构化 AI 临床诊断报告",
];

export function AiAnalysisCenter() {
  const patients = useTelemetryStore((s) => s.patients);
  const wounds = useTelemetryStore((s) => s.wounds);
  const devices = useTelemetryStore((s) => s.devices);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const addAiReport = useTelemetryStore((s) => s.addAiReport);
  const selectedWoundId = useUiStore((s) => s.selectedWoundId);

  const wound = wounds.find((w) => w.id === selectedWoundId) ?? wounds[0];
  const patient = patients.find((p) => p.id === wound.patientId);
  const activeSession = sessions.find(
    (s) => s.woundId === wound.id && s.status === "ACTIVE",
  );
  const device = devices.find((d) => d.id === activeSession?.deviceId);
  const readings = readingsByWound[wound.id] ?? [];
  const latestValid = useMemo(
    () => [...readings].reverse().find((r) => r.qualityStatus !== "INVALID"),
    [readings],
  );
  const kinetics = kineticsByWound[wound.id] ?? [];
  const latestKinetics = kinetics[kinetics.length - 1];

  const [activeTab, setActiveTab] = useState<CenterTab>("workspace");
  const [question, setQuestion] = useState("");
  const [forcedStatus, setForcedStatus] = useState<VerificationStatus | "auto">("auto");
  const [isStreaming, setIsStreaming] = useState(false);
  const [pipelineSteps, setPipelineSteps] = useState<AiPipelineStep[]>([]);
  const [lastStatus, setLastStatus] = useState<VerificationStatus | undefined>(undefined);
  const [lastDurationMs, setLastDurationMs] = useState<number | undefined>(undefined);
  const [lastCitationCount, setLastCitationCount] = useState(0);
  const [activeCitation, setActiveCitation] = useState<LiteratureCitation | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const [messages, setMessages] = useState<AiMessage[]>(() => [
    {
      id: "welcome-msg",
      role: "assistant",
      createdAt: new Date().toISOString(),
      content: `### 欢迎使用微酶智护可验证 AI 临床决策工作台

- 当前已绑定上下文：**${patient?.name ?? ""} · ${wound.woundCode} (${wound.woundSite})**。
- 所有回答均严格遵循 **先校验、后输出** 医疗安全规范：系统实时展示各分析节点进度，仅在完成五项内容一致性检查后才向界面呈现正文、内嵌图表与文献引用。
- 您可点击下方临床快捷提问，或在左侧栏体验系统在不同证据条件下的 **6 种核验状态**。`,
    },
  ]);

  const runAnalysis = async (promptText: string, overrideStatus?: VerificationStatus) => {
    const cleanPrompt = promptText.trim();
    if (!cleanPrompt || isStreaming) return;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const userMsg: AiMessage = {
      id: `user-${Date.now()}`,
      role: "user",
      content: cleanPrompt,
      createdAt: new Date().toISOString(),
    };
    const assistantId = `ai-${Date.now() + 1}`;
    const placeholderMsg: AiMessage = {
      id: assistantId,
      role: "assistant",
      content: "",
      createdAt: new Date().toISOString(),
      modelUsed: "微酶智护临床推理引擎 v1.0",
    };

    setMessages((prev) => [...prev, userMsg, placeholderMsg]);
    setQuestion("");
    setIsStreaming(true);
    setSavedNotice(null);
    setLastStatus(undefined);

    try {
      await streamAiAnalysis(
        {
          question: cleanPrompt,
          wound,
          latestReading: latestValid,
          latestKinetics,
          forcedStatus:
            overrideStatus ?? (forcedStatus === "auto" ? undefined : forcedStatus),
        },
        {
          onStage: (steps) => {
            setPipelineSteps(steps);
          },
          onVerification: (verification) => {
            setLastStatus(verification.status);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, verification } : m,
              ),
            );
          },
          onChunk: (accumulatedText) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, content: accumulatedText } : m,
              ),
            );
          },
          onCharts: (charts) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, charts } : m,
              ),
            );
          },
          onCitations: (citations) => {
            setLastCitationCount(citations.length);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, citations } : m,
              ),
            );
          },
          onDone: (totalDurationMs) => {
            setLastDurationMs(totalDurationMs);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, totalDurationMs } : m,
              ),
            );
          },
        },
        controller.signal,
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantId
              ? { ...m, content: "分析请求中断，请重试。" }
              : m,
          ),
        );
      }
    } finally {
      setIsStreaming(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runAnalysis(question);
  };

  const handleSaveLatestAsReport = async (msg: AiMessage) => {
    if (!msg.verification) return;
    if (!USE_MOCK_DATA) {
      try {
        const persisted = await generateAiReportApi(wound.id);
        addAiReport(wound.id, persisted);
        setSavedNotice("已通过后端校验并持久化保存至该创面「AI 报告」历史列表！");
        return;
      } catch {
        // fallback to local archival if offline
      }
    }
    addAiReport(wound.id, {
      id: Math.floor(4000 + Math.random() * 5000),
      woundId: wound.id,
      sessionId: activeSession?.id ?? 501,
      woundStage: latestKinetics?.woundStage ?? wound.currentStage,
      infectionRiskScore: latestKinetics?.riskScore ?? 50,
      predictedHealingDays: wound.predictedHealingDays,
      lacsReleaseAdvice: "已由 AI 分析中心持久化归档至创面报告历史。",
      summaryMd: msg.content,
      verification: msg.verification,
      citations: msg.citations ?? [],
      charts: msg.charts ?? [],
      modelUsed: msg.modelUsed ?? "微酶智护临床推理引擎 v1.0",
      createdAt: new Date().toISOString(),
    });
    setSavedNotice("已持久化保存至该创面「AI 报告」历史列表！");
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
              label: "医学知识库管理 (RAG)",
              icon: <Database className="w-3.5 h-3.5" />,
            },
          ]}
        />
      </div>

      {activeTab === "rag" ? (
        <RagKnowledgeTab />
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
          {/* Left 4 Cols: Clinical Context + 6-State Verification Demo Switcher */}
          <aside className="xl:col-span-4 space-y-4">
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink-primary">
                  当前授权临床上下文
                </h3>
                <DataProvenanceBadge
                  kind={resolveSourceProvenance(latestValid?.dataSource, device)}
                />
              </div>

              <div className="rounded-xl bg-subtle/70 border border-hairline p-3 text-xs space-y-1">
                <div className="font-semibold text-ink-primary">
                  {patient?.name} · {wound.woundCode}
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
            </div>

            {/* Interactive 6-State VerificationStatus Demo Panel */}
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex items-center gap-2">
                <ShieldCheck className="w-4 h-4 text-brand" />
                <h3 className="text-sm font-semibold text-ink-primary">
                  内容一致性核验场景体验
                </h3>
              </div>
              <p className="text-[11px] text-ink-secondary leading-relaxed">
                默认按当前创面真实数据充分性与质控状态自动判定；也可切换以下场景，直观查看五项内容一致性检查在不同条件下的处理结果：
              </p>

              <div className="space-y-1.5">
                <button
                  type="button"
                  onClick={() => setForcedStatus("auto")}
                  className={cn(
                    "w-full text-left px-3 py-2 rounded-xl border text-xs transition-colors flex items-center justify-between",
                    forcedStatus === "auto"
                      ? "bg-brand-soft border-brand text-brand font-semibold"
                      : "bg-subtle/50 border-hairline text-ink-primary hover:border-brand/40",
                  )}
                >
                  <span>按当前创面数据自动判定</span>
                  <span className="text-[10px]">推荐</span>
                </button>

                {ALL_SIX_STATUSES.map((st) => {
                  const meta = VERIFICATION_META[st];
                  const active = forcedStatus === st;
                  return (
                    <div
                      key={st}
                      className={cn(
                        "rounded-xl border px-3 py-2 text-xs flex items-center justify-between gap-2 transition-colors",
                        active
                          ? "bg-brand-soft/60 border-brand"
                          : "bg-subtle/40 border-hairline",
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => setForcedStatus(st)}
                        className="text-left min-w-0 flex-1"
                      >
                        <div className="font-semibold text-ink-primary truncate">
                          {meta.label}
                        </div>
                      </button>
                      <Button
                        size="xs"
                        variant="outline"
                        disabled={isStreaming}
                        onClick={() => {
                          setForcedStatus(st);
                          void runAnalysis(
                            `请结合当前创面数据生成分析（场景：${meta.label}）`,
                            st,
                          );
                        }}
                      >
                        体验
                      </Button>
                    </div>
                  );
                })}
              </div>
            </div>
          </aside>

          {/* Right 8 Cols: Perplexity-Style Conversation & Report Area */}
          <section className="xl:col-span-8 space-y-4">
            {/* Persistent Auto-Collapsing Verify-Before-Emit Pipeline Tracker */}
            <AiPipelineTracker
              steps={pipelineSteps}
              isRunning={isStreaming}
              verificationStatus={lastStatus}
              totalDurationMs={lastDurationMs}
              citationCount={lastCitationCount}
            />

            {/* Message Feed */}
            <div className="space-y-4">
              {messages.map((msg) => {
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
                    {/* 1. Six-State Verification Banner */}
                    {msg.verification ? (
                      <VerificationBanner verification={msg.verification} />
                    ) : null}

                    {/* 2. Perplexity Horizontal Sources Strip */}
                    {msg.citations && msg.citations.length > 0 ? (
                      <div className="space-y-1.5">
                        <div className="text-[11px] font-semibold text-ink-secondary flex items-center gap-1.5">
                          <BookOpen className="w-3.5 h-3.5 text-brand" />
                          <span>参考来源文献（点击滑出原文高亮抽屉）</span>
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
                                </span>
                                <span className="text-[10px] font-mono text-ink-secondary">
                                  {cite.evidenceLevel} · {cite.year}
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
                        服务端正在执行三路并行取证与五层一致性校验（校验完成前绝不输出未校验草稿）...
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
                        <span className="font-mono">
                          {msg.modelUsed}
                          {msg.totalDurationMs
                            ? ` · ${(msg.totalDurationMs / 1000).toFixed(1)}s`
                            : ""}
                        </span>
                        <Button
                          size="xs"
                          variant="outline"
                          onClick={() => handleSaveLatestAsReport(msg)}
                        >
                          <FileCheck2 className="w-3.5 h-3.5" />
                          <span>归档为创面 AI 报告</span>
                        </Button>
                      </div>
                    ) : null}
                  </article>
                );
              })}
            </div>

            {savedNotice ? (
              <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-3.5 py-2 text-xs text-emerald-800 font-medium">
                {savedNotice}
              </div>
            ) : null}

            {/* Bottom Prompt Input & 4 Clinical Quick-Prompt Pills */}
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-3">
              <div className="flex flex-wrap gap-1.5">
                {QUICK_PROMPTS.map((qp) => (
                  <button
                    key={qp}
                    type="button"
                    disabled={isStreaming}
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
                  disabled={isStreaming}
                  placeholder={`向微酶智护 AI 提问关于 ${wound.woundCode} 的临床趋势、释药或愈合分析...`}
                  className="flex-1 px-3.5 py-2.5 rounded-xl bg-subtle/70 border border-hairline text-sm text-ink-primary focus:outline-none focus:border-brand"
                />
                <Button type="submit" disabled={isStreaming || !question.trim()}>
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
    </div>
  );
}
