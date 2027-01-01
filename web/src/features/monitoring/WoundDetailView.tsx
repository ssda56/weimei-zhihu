import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ClipboardPlus, FileText, History, Ruler } from "lucide-react";
import { MODEL_VERSION } from "@/api/mockData";
import { deleteAiReportApi } from "@/api/service";
import type { AiReport, LiteratureCitation, MonitoringSession, PatchRecord, WoundRecord } from "@/api/types";
import { downsamplePreserveExtrema } from "@/components/shared/EChartCard";
import { buildWoundRoute, useRouteWoundContext, WoundSelectionPrompt } from "@/components/shared/WoundRoute";
import { SegmentedTabs } from "@/components/ui/Primitives";
import type { MetricKey } from "@/config/metrics";
import { CitationDrawer } from "@/features/ai/CitationDrawer";
import {
  DeleteAiReportDialog,
  WoundAiReportsTab,
  type ReportNotice,
} from "@/features/monitoring/WoundAiReportsPanel";
import { WoundCareEventsTab } from "@/features/monitoring/WoundCareEventsTab";
import {
  buildMeasurementChartOption,
  buildPrimaryChartOption,
  canShowAreaForecast,
  formatPatchLabel,
  METRIC_FIELD_GETTER,
  resolveViewedSession,
  sliceReadingsByWindow,
  sortWoundSessions,
  toggleActiveMetrics,
  type BottomTab,
  type RailTab,
  type TimeWindow,
} from "@/features/monitoring/woundDetailData";
import { WoundHistoryTab } from "@/features/monitoring/WoundHistoryTab";
import { WoundLiveMetricsPanel } from "@/features/monitoring/WoundLiveMetricsPanel";
import { WoundMeasurementsTab } from "@/features/monitoring/WoundMeasurementsTab";
import { WoundPrimaryChartPanel } from "@/features/monitoring/WoundPrimaryChartPanel";
import { WoundRightRail } from "@/features/monitoring/WoundRightRail";
import {
  AddCareEventDialog,
  AddMeasurementDialog,
  ReplacePatchDialog,
} from "@/features/patients/WoundActionDialogs";
import { formatFullDateTime } from "@/lib/formatters";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { useTelemetryStore } from "@/stores/telemetryStore";

function HistorySessionSelector({
  woundSessions,
  patches,
  viewedSessionId,
  sessionHistoryAvailable,
  onSelectSession,
}: {
  woundSessions: MonitoringSession[];
  patches: PatchRecord[];
  viewedSessionId: number;
  sessionHistoryAvailable: boolean;
  onSelectSession: (id: number) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="text-ink-secondary">监测会话：</span>
      <select
        value={viewedSessionId}
        onChange={(e) => onSelectSession(Number(e.target.value))}
        className="px-2.5 py-1 rounded-lg bg-subtle border border-hairline text-xs"
      >
        {woundSessions.map((s) => (
          <option key={s.id} value={s.id}>
            {formatPatchLabel(s, patches)} · {formatFullDateTime(s.startedAt)} →{" "}
            {s.status === "ACTIVE"
              ? "进行中"
              : `${formatFullDateTime(s.endedAt ?? "")}（已结束）`}
          </option>
        ))}
      </select>
      {!sessionHistoryAvailable ? (
        <span className="text-ink-secondary">
          当前服务端未提供历史会话列表，仅显示进行中的会话。
        </span>
      ) : null}
    </div>
  );
}

function useReportDeletion({
  woundId,
  aiReports,
  expandedReportId,
  setExpandedReportId,
  clearCitation,
  removeAiReport,
}: {
  woundId: number;
  aiReports: AiReport[];
  expandedReportId: number | null;
  setExpandedReportId: React.Dispatch<React.SetStateAction<number | null>>;
  clearCitation: () => void;
  removeAiReport: (woundId: number, reportId: number) => void;
}) {
  const [pendingReportDelete, setPendingReportDelete] = useState<AiReport | null>(null);
  const [deletingReport, setDeletingReport] = useState(false);
  const [reportDeleteError, setReportDeleteError] = useState<string | null>(null);
  const [reportNotice, setReportNotice] = useState<ReportNotice | null>(null);
  const lockRef = useRef(false);

  const openDelete = (report: AiReport) => {
    if (deletingReport) return;
    setReportDeleteError(null);
    setReportNotice(null);
    setPendingReportDelete(report);
  };

  const cancelDelete = () => {
    if (deletingReport) return;
    setPendingReportDelete(null);
    setReportDeleteError(null);
  };

  const confirmDelete = async () => {
    const target = pendingReportDelete;
    if (!target || deletingReport || lockRef.current) return;
    lockRef.current = true;
    setDeletingReport(true);
    setReportDeleteError(null);
    setReportNotice(null);
    const reconcile = (warning?: string) => {
      removeAiReport(woundId, target.id);
      const remaining = aiReports.filter((report) => report.id !== target.id);
      setExpandedReportId((current) => (current === target.id ? remaining[0]?.id ?? null : current));
      if (expandedReportId === target.id) clearCitation();
      setPendingReportDelete(null);
      setReportNotice({
        tone: warning ? "warning" : "success",
        text: warning ?? `已删除 AI 临床分析报告 #${target.id}。`,
      });
    };
    try {
      await deleteAiReportApi(woundId, target.id);
      reconcile();
    } catch (error) {
      const missing =
        error instanceof Error &&
        error.message.startsWith("API 404:") &&
        error.message.includes("AI report not found");
      if (missing) {
        reconcile(`报告 #${target.id} 已不存在，已从当前列表移除。`);
      } else {
        setReportDeleteError("未能确认删除结果，请刷新 AI 报告列表核对后重试。");
      }
    } finally {
      lockRef.current = false;
      setDeletingReport(false);
    }
  };

  return {
    pendingReportDelete,
    deletingReport,
    reportDeleteError,
    reportNotice,
    openDelete,
    cancelDelete,
    confirmDelete,
  };
}

function useWoundSessionState(wound: WoundRecord) {
  const patients = useTelemetryStore((s) => s.patients);
  const devices = useTelemetryStore((s) => s.devices);
  const patches = useTelemetryStore((s) => s.patches);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const measurementsByWound = useTelemetryStore((s) => s.measurementsByWound);
  const careEventsByWound = useTelemetryStore((s) => s.careEventsByWound);
  const aiReportsByWound = useTelemetryStore((s) => s.aiReportsByWound);
  const removeAiReport = useTelemetryStore((s) => s.removeAiReport);
  const liveTick = useTelemetryStore((s) => s.liveTick);
  const readingsBySession = useTelemetryStore((s) => s.readingsBySession);
  const kineticsBySession = useTelemetryStore((s) => s.kineticsBySession);
  const historyStatusBySession = useTelemetryStore((s) => s.historyStatusBySession);
  const sessionHistoryAvailable = useTelemetryStore((s) => s.sessionHistoryAvailable);
  const loadSessionHistory = useTelemetryStore((s) => s.loadSessionHistory);

  const patient = patients.find((p) => p.id === wound.patientId);
  const woundSessions = useMemo(() => sortWoundSessions(sessions, wound.id), [sessions, wound.id]);
  const initialActive = woundSessions.find((s) => s.status === "ACTIVE");
  const [selectedSessionId, setSelectedSessionId] = useState<number>(
    initialActive?.id ?? woundSessions[0]?.id ?? 0,
  );

  const { activeSession, viewedSession, isHistoricalSession } = useMemo(
    () => resolveViewedSession(woundSessions, selectedSessionId),
    [woundSessions, selectedSessionId],
  );

  useEffect(() => {
    if (activeSession) setSelectedSessionId(activeSession.id);
  }, [activeSession?.id]);

  useEffect(() => {
    if (viewedSession?.status === "CLOSED") {
      void loadSessionHistory(wound.id, viewedSession.id);
    }
  }, [wound.id, viewedSession?.id, viewedSession?.status, loadSessionHistory]);

  const device = devices.find((d) => d.id === activeSession?.deviceId);
  const patch = patches.find((p) => p.id === activeSession?.patchId);

  // Upper area is strictly bound to the ACTIVE session and its authoritative readings only.
  const liveTelemetry = useMemo(
    () =>
      selectSessionTelemetry(
        readingsByWound[wound.id] ?? [],
        kineticsByWound[wound.id] ?? [],
        activeSession?.id,
      ),
    [readingsByWound, kineticsByWound, wound.id, activeSession?.id],
  );

  // A closed session is read-only and loaded on demand; it never feeds the live view above.
  const viewedTelemetry = useMemo(
    () =>
      isHistoricalSession
        ? selectSessionTelemetry(
            readingsBySession[viewedSession?.id ?? 0] ?? [],
            kineticsBySession[viewedSession?.id ?? 0] ?? [],
            viewedSession?.id,
          )
        : liveTelemetry,
    [isHistoricalSession, viewedSession?.id, readingsBySession, kineticsBySession, liveTelemetry],
  );

  const historyStatus = isHistoricalSession
    ? historyStatusBySession[viewedSession?.id ?? 0] ?? "loading"
    : undefined;

  return {
    patient,
    device,
    patch,
    patches,
    woundSessions,
    activeSession,
    viewedSession,
    isHistoricalSession,
    setSelectedSessionId,
    liveTelemetry,
    viewedTelemetry,
    historyStatus,
    sessionHistoryAvailable,
    loadSessionHistory,
    measurements: measurementsByWound[wound.id] ?? [],
    careEvents: careEventsByWound[wound.id] ?? [],
    aiReports: aiReportsByWound[wound.id] ?? [],
    removeAiReport,
    liveTick,
  };
}

export function WoundDetailView() {
  const { wound } = useRouteWoundContext();
  if (!wound) return <WoundSelectionPrompt />;
  return <WoundDetail key={wound.id} wound={wound} />;
}

function WoundDetail({ wound }: { wound: WoundRecord }) {
  const navigate = useNavigate();
  const state = useWoundSessionState(wound);
  const {
    patient,
    device,
    patch,
    patches,
    woundSessions,
    activeSession,
    viewedSession,
    isHistoricalSession,
    setSelectedSessionId,
    liveTelemetry,
    viewedTelemetry,
    historyStatus,
    sessionHistoryAvailable,
    loadSessionHistory,
    measurements,
    careEvents,
    aiReports,
    removeAiReport,
    liveTick,
  } = state;

  const allReadings = liveTelemetry.readings;
  const latestValid = liveTelemetry.latestReading;
  const latestKinetics = liveTelemetry.latestKinetics;
  const latestAiReport = aiReports[0];

  const [activeMetrics, setActiveMetrics] = useState<MetricKey[]>(["ros", "ph"]);
  const [timeWindow, setTimeWindow] = useState<TimeWindow>("24h");
  const [smoothCurve, setSmoothCurve] = useState(false);
  const [railTab, setRailTab] = useState<RailTab>("model");
  const [bottomTab, setBottomTab] = useState<BottomTab>("measurements");
  const [citation, setCitation] = useState<LiteratureCitation | null>(null);
  const [expandedReportId, setExpandedReportId] = useState<number | null>(
    latestAiReport?.id ?? null,
  );
  const [measureOpen, setMeasureOpen] = useState(false);
  const [eventOpen, setEventOpen] = useState(false);
  const [patchOpen, setPatchOpen] = useState(false);

  const reportDelete = useReportDeletion({
    woundId: wound.id,
    aiReports,
    expandedReportId,
    setExpandedReportId,
    clearCitation: () => setCitation(null),
    removeAiReport,
  });

  const handleToggleMetric = (key: MetricKey) =>
    setActiveMetrics((prev) => toggleActiveMetrics(prev, key));

  const windowedReadings = useMemo(() => {
    const sliced = sliceReadingsByWindow(allReadings, timeWindow);
    return downsamplePreserveExtrema(
      sliced,
      44,
      (r) => METRIC_FIELD_GETTER[activeMetrics[0]](r),
      (r) => r.qualityStatus !== "VALID",
    );
  }, [allReadings, timeWindow, activeMetrics]);

  const primaryChartOption = useMemo(
    () => buildPrimaryChartOption({ readings: windowedReadings, activeMetrics, smoothCurve }),
    [windowedReadings, activeMetrics, smoothCurve],
  );

  const hasForecast = canShowAreaForecast(wound.forecastEligible, measurements);
  const measurementChartOption = useMemo(
    () =>
      buildMeasurementChartOption({
        measurements,
        hasForecast,
        initialAreaCm2: wound.initialAreaCm2,
        modelVersion: MODEL_VERSION,
      }),
    [measurements, hasForecast, wound.initialAreaCm2],
  );

  const provenance = resolveSessionProvenance(latestValid, device);
  const readingHint = sessionReadingHint(activeSession, allReadings);

  return (
    <div className="space-y-4">
      <CitationDrawer citation={citation} onClose={() => setCitation(null)} />

      <WoundLiveMetricsPanel
        wound={wound}
        patient={patient}
        activeSession={activeSession}
        device={device}
        patch={patch}
        latestValid={latestValid}
        provenance={provenance}
        readingHint={readingHint}
        activeMetrics={activeMetrics}
        onToggleMetric={handleToggleMetric}
        onBack={() => navigate("/clinician/monitor")}
        onOpenMeasure={() => setMeasureOpen(true)}
        onOpenEvent={() => setEventOpen(true)}
        onOpenPatch={() => setPatchOpen(true)}
      />

      <section className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-stretch">
        <WoundPrimaryChartPanel
          woundId={wound.id}
          activeSessionId={activeSession?.id ?? 0}
          option={primaryChartOption}
          provenance={provenance}
          readingHint={readingHint}
          latestValid={latestValid}
          activeMetrics={activeMetrics}
          timeWindow={timeWindow}
          smoothCurve={smoothCurve}
          liveTick={liveTick}
          careEvents={careEvents}
          onTimeWindowChange={setTimeWindow}
          onSmoothChange={setSmoothCurve}
          onToggleMetric={handleToggleMetric}
        />

        <WoundRightRail
          railTab={railTab}
          onRailTabChange={setRailTab}
          device={device}
          patch={patch}
          activeSession={activeSession}
          latestKinetics={latestKinetics}
          latestAiReport={latestAiReport}
          onCitationClick={setCitation}
          onOpenAiCenter={() => navigate(buildWoundRoute("/clinician/ai", wound.id))}
        />
      </section>

      <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <SegmentedTabs<BottomTab>
            layoutGroup="wound-bottom-tabs"
            value={bottomTab}
            onChange={setBottomTab}
            items={[
              { value: "history", label: "监测历史", icon: <History className="w-3.5 h-3.5" /> },
              {
                value: "measurements",
                label: "创面测量",
                icon: <Ruler className="w-3.5 h-3.5" />,
                badge: measurements.length,
              },
              {
                value: "events",
                label: "护理事件",
                icon: <ClipboardPlus className="w-3.5 h-3.5" />,
                badge: careEvents.length,
              },
              {
                value: "reports",
                label: "AI 报告",
                icon: <FileText className="w-3.5 h-3.5" />,
                badge: aiReports.length,
              },
            ]}
          />

          {bottomTab === "history" ? (
            <HistorySessionSelector
              woundSessions={woundSessions}
              patches={patches}
              viewedSessionId={viewedSession?.id ?? 0}
              sessionHistoryAvailable={sessionHistoryAvailable}
              onSelectSession={setSelectedSessionId}
            />
          ) : null}
        </div>

        {bottomTab === "history" ? (
          <WoundHistoryTab
            viewedSession={viewedSession}
            activeSession={activeSession}
            isHistoricalSession={isHistoricalSession}
            patches={patches}
            device={device}
            readings={viewedTelemetry.readings}
            historyStatus={historyStatus}
            onReturnToActive={setSelectedSessionId}
            onRetryHistory={() =>
              viewedSession && void loadSessionHistory(wound.id, viewedSession.id, true)
            }
          />
        ) : null}

        {bottomTab === "measurements" ? (
          <WoundMeasurementsTab
            measurements={measurements}
            initialAreaCm2={wound.initialAreaCm2}
            hasForecast={hasForecast}
            chartOption={measurementChartOption}
            onOpenMeasure={() => setMeasureOpen(true)}
          />
        ) : null}

        {bottomTab === "events" ? (
          <WoundCareEventsTab careEvents={careEvents} onOpenEvent={() => setEventOpen(true)} />
        ) : null}

        {bottomTab === "reports" ? (
          <WoundAiReportsTab
            aiReports={aiReports}
            expandedReportId={expandedReportId}
            deletingReport={reportDelete.deletingReport}
            reportNotice={reportDelete.reportNotice}
            onToggleExpand={setExpandedReportId}
            onRequestDelete={reportDelete.openDelete}
            onCitationClick={setCitation}
          />
        ) : null}
      </section>

      <AddMeasurementDialog
        key={`measurement-${wound.id}`}
        open={measureOpen}
        onClose={() => setMeasureOpen(false)}
        woundId={wound.id}
      />
      <AddCareEventDialog
        key={`care-${wound.id}`}
        open={eventOpen}
        onClose={() => setEventOpen(false)}
        woundId={wound.id}
      />
      <ReplacePatchDialog open={patchOpen} onClose={() => setPatchOpen(false)} woundId={wound.id} />

      <DeleteAiReportDialog
        report={reportDelete.pendingReportDelete}
        deleting={reportDelete.deletingReport}
        error={reportDelete.reportDeleteError}
        onCancel={reportDelete.cancelDelete}
        onConfirm={() => void reportDelete.confirmDelete()}
      />
    </div>
  );
}
