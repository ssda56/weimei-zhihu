import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  ArrowUpDown,
  BatteryCharging,
  BellRing,
  Cpu,
  LayoutGrid,
  List,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
} from "lucide-react";
import {
  WOUND_STAGE_LABELS,
  WOUND_TYPE_LABELS,
  type WoundStage,
  type WoundType,
} from "@/api/types";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { Button, SegmentedTabs, Switch } from "@/components/ui/Primitives";
import { formatMetricValue, METRIC_REGISTRY } from "@/config/metrics";
import { LiveTriageQueue } from "@/features/alerts/LiveTriageQueue";
import { SparklineSvg } from "@/features/monitoring/SparklineSvg";
import {
  formatRelativeMinutes,
  getMetricSeverity,
  resolveQualityBadge,
} from "@/lib/formatters";
import { pendingSortUpdateCount } from "@/lib/monitorOrder";
import {
  resolveSessionProvenance,
  selectSessionTelemetry,
  sessionReadingHint,
} from "@/lib/telemetrySelectors";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

type ViewMode = "card" | "table";
type SourceFilter = "ALL" | "HARDWARE" | "SIMULATOR";

export function MultiPatientMonitor() {
  const navigate = useNavigate();
  const patients = useTelemetryStore((s) => s.patients);
  const wounds = useTelemetryStore((s) => s.wounds);
  const devices = useTelemetryStore((s) => s.devices);
  const patches = useTelemetryStore((s) => s.patches);
  const sessions = useTelemetryStore((s) => s.sessions);
  const readingsByWound = useTelemetryStore((s) => s.readingsByWound);
  const kineticsByWound = useTelemetryStore((s) => s.kineticsByWound);
  const alerts = useTelemetryStore((s) => s.alerts);
  const liveTick = useTelemetryStore((s) => s.liveTick);

  const [viewMode, setViewMode] = useState<ViewMode>("card");
  const [typeFilter, setTypeFilter] = useState<WoundType | "ALL">("ALL");
  const [stageFilter, setStageFilter] = useState<WoundStage | "ALL">("ALL");
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("ALL");
  const [autoSort, setAutoSort] = useState(false); // Default OFF per FRONTEND_DESIGN.md 4.1A
  const [triageOpen, setTriageOpen] = useState(true);

  // Build enriched view models per wound
  const rows = useMemo(() => {
    return wounds.map((wound) => {
      const patient = patients.find((p) => p.id === wound.patientId);
      const session = sessions.find(
        (s) => s.woundId === wound.id && s.status === "ACTIVE",
      );
      const device = devices.find((d) => d.id === session?.deviceId);
      const patch = patches.find((p) => p.id === session?.patchId);
      const telemetry = selectSessionTelemetry(
        readingsByWound[wound.id] ?? [],
        kineticsByWound[wound.id] ?? [],
        session?.id,
      );
      const latestValid = telemetry.latestReading;
      const latestKinetics = telemetry.latestKinetics;
      // No kinetics (e.g. a freshly replaced patch) means no score: never a made-up default.
      const riskScore = latestKinetics?.riskScore;
      const sparklineRos = telemetry.readings.slice(-16).map((r) => r.rosUmol);
      const provenance = resolveSessionProvenance(latestValid, device);
      const qualityBadge = resolveQualityBadge(latestValid?.qualityStatus);

      return {
        wound,
        patient,
        session,
        device,
        patch,
        latestValid,
        latestKinetics,
        riskScore,
        sparklineRos,
        provenance,
        qualityBadge,
        readingHint: sessionReadingHint(session, telemetry.readings),
      };
    });
  }, [wounds, patients, sessions, devices, patches, readingsByWound, kineticsByWound]);

  // Compute live risk_score DESC order
  const liveRiskOrder = useMemo(() => {
    return [...rows]
      .sort((a, b) => (b.riskScore ?? -1) - (a.riskScore ?? -1))
      .map((r) => r.wound.id);
  }, [rows]);

  // Frozen order state: initialized to risk_score DESC, frozen while user browses
  const [frozenOrder, setFrozenOrder] = useState<number[]>(() => liveRiskOrder);
  const [pendingUpdatesCount, setPendingUpdatesCount] = useState(0);
  const lastLiveTickRef = useRef(liveTick);

  useEffect(() => {
    if (autoSort) {
      setFrozenOrder(liveRiskOrder);
      setPendingUpdatesCount(0);
      lastLiveTickRef.current = liveTick;
      return;
    }

    if (liveTick !== lastLiveTickRef.current) {
      lastLiveTickRef.current = liveTick;
      if (frozenOrder.length === 0 && liveRiskOrder.length > 0) {
        // First data load establishes the baseline; it is not a pending reorder.
        setFrozenOrder(liveRiskOrder);
        setPendingUpdatesCount(0);
      } else {
        // The badge represents the current displaced rows, not a lifetime event count.
        // Repeated telemetry ticks within the same ranking keep this value stable, and
        // a ranking that returns to the frozen order clears the badge automatically.
        setPendingUpdatesCount(pendingSortUpdateCount(frozenOrder, liveRiskOrder));
      }
    }
  }, [liveTick, liveRiskOrder, frozenOrder, autoSort]);

  const handleManualReorder = () => {
    setFrozenOrder(liveRiskOrder);
    setPendingUpdatesCount(0);
  };

  // Apply frozen ordering + filters
  const visibleRows = useMemo(() => {
    const orderIdx = new Map(frozenOrder.map((id, idx) => [id, idx]));
    return [...rows]
      .filter((r) => {
        if (typeFilter !== "ALL" && r.wound.woundType !== typeFilter) return false;
        if (stageFilter !== "ALL" && r.wound.currentStage !== stageFilter) return false;
        if (sourceFilter === "HARDWARE") {
          return (
            r.latestValid?.dataSource === "HARDWARE_WIFI" ||
            r.latestValid?.dataSource === "HARDWARE_BLE"
          );
        }
        if (sourceFilter === "SIMULATOR") {
          return r.latestValid?.dataSource === "SIMULATOR";
        }
        return true;
      })
      .sort(
        (a, b) =>
          (orderIdx.get(a.wound.id) ?? 999) - (orderIdx.get(b.wound.id) ?? 999),
      );
  }, [rows, frozenOrder, typeFilter, stageFilter, sourceFilter]);

  // Top 4 KPI summary counts
  const highAttentionCount = rows.filter((r) => (r.riskScore ?? -1) >= 70).length;
  const onlineDevicesCount = devices.filter((d) => d.isOnline).length;
  const pendingAlertsCount = alerts.filter((a) => a.status !== "RESOLVED").length;

  const openWoundDetail = (woundId: number) => {
    navigate(`/clinician/wounds/${woundId}`);
  };

  const getAttentionStyle = (risk: number | undefined) => {
    if (risk === undefined) {
      return {
        label: "暂无评分",
        cls: "bg-slate-100 text-slate-500 border-slate-200",
      };
    }
    if (risk >= 70) {
      return {
        label: "重点关注",
        cls: "bg-red-50 text-red-700 border-red-200",
      };
    }
    if (risk >= 45) {
      return {
        label: "密切观察",
        cls: "bg-amber-50 text-amber-700 border-amber-200",
      };
    }
    return {
      label: "稳定随访",
      cls: "bg-emerald-50 text-emerald-700 border-emerald-200",
    };
  };

  return (
    <div className="space-y-5">
      {/* Page Title */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-ink-primary tracking-tight">
            多患者实时监测中心
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            Remote Patient Monitoring · 实时排序冻结防误点 · 右侧高危告警与患者 SOS 独立分诊
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setTriageOpen((o) => !o)}
          >
            {triageOpen ? (
              <PanelRightClose className="w-3.5 h-3.5" />
            ) : (
              <PanelRightOpen className="w-3.5 h-3.5" />
            )}
            <span>{triageOpen ? "收起分诊队列" : `展开分诊队列 (${pendingAlertsCount})`}</span>
          </Button>
        </div>
      </div>

      {/* Top 4 KPI Overview Cards */}
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>在监创面总数</span>
            <Activity className="w-4 h-4 text-brand" />
          </div>
          <div className="text-2xl font-bold text-ink-primary mt-1.5 tabular-nums">
            {wounds.length}
            <span className="text-xs font-normal text-ink-secondary ml-1.5">处活跃</span>
          </div>
        </div>

        <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>当前待关注 (风险 ≥ 70)</span>
            <AlertTriangle className="w-4 h-4 text-red-600" />
          </div>
          <div className="text-2xl font-bold text-red-600 mt-1.5 tabular-nums">
            {highAttentionCount}
            <span className="text-xs font-normal text-ink-secondary ml-1.5">例重点</span>
          </div>
        </div>

        <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>在线 ESP32-S3 贴片</span>
            <Cpu className="w-4 h-4 text-teal-clinical" />
          </div>
          <div className="text-2xl font-bold text-ink-primary mt-1.5 tabular-nums">
            {onlineDevicesCount}
            <span className="text-xs font-normal text-ink-secondary ml-1">
              / {devices.length} 在线
            </span>
          </div>
        </div>

        <div className="rounded-2xl bg-surface border border-hairline shadow-clinical p-4">
          <div className="flex items-center justify-between text-xs text-ink-secondary">
            <span>待处置告警与 SOS</span>
            <BellRing className="w-4 h-4 text-amber-600" />
          </div>
          <div className="text-2xl font-bold text-amber-700 mt-1.5 tabular-nums">
            {pendingAlertsCount}
            <span className="text-xs font-normal text-ink-secondary ml-1.5">条待闭环</span>
          </div>
        </div>
      </section>

      {/* Filter & View Controls Bar */}
      <section className="rounded-2xl bg-surface border border-hairline shadow-clinical p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value as WoundType | "ALL")}
            aria-label="按创面类型筛选"
            className="px-2.5 py-1.5 rounded-xl bg-subtle border border-hairline text-xs text-ink-primary focus:outline-none focus:border-brand"
          >
            <option value="ALL">全部创面类型</option>
            {(Object.keys(WOUND_TYPE_LABELS) as WoundType[]).map((k) => (
              <option key={k} value={k}>
                {WOUND_TYPE_LABELS[k]}
              </option>
            ))}
          </select>

          <select
            value={stageFilter}
            onChange={(e) => setStageFilter(e.target.value as WoundStage | "ALL")}
            aria-label="按愈合阶段筛选"
            className="px-2.5 py-1.5 rounded-xl bg-subtle border border-hairline text-xs text-ink-primary focus:outline-none focus:border-brand"
          >
            <option value="ALL">全部临床阶段</option>
            {(Object.keys(WOUND_STAGE_LABELS) as WoundStage[]).map((k) => (
              <option key={k} value={k}>
                {WOUND_STAGE_LABELS[k]}
              </option>
            ))}
          </select>

          <SegmentedTabs<SourceFilter>
            layoutGroup="monitor-source-filter"
            size="sm"
            value={sourceFilter}
            onChange={setSourceFilter}
            items={[
              { value: "ALL", label: "全部来源" },
              { value: "HARDWARE", label: "仅真机硬件" },
              { value: "SIMULATOR", label: "仿真演示" },
            ]}
          />
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <Switch
            checked={autoSort}
            onCheckedChange={setAutoSort}
            label="自动重排"
          />
          <Button size="xs" variant="outline" onClick={handleManualReorder}>
            <ArrowUpDown className="w-3.5 h-3.5" />
            <span>手动重排</span>
          </Button>
          <SegmentedTabs<ViewMode>
            layoutGroup="monitor-view-mode"
            size="sm"
            value={viewMode}
            onChange={setViewMode}
            items={[
              { value: "card", label: "卡片模式", icon: <LayoutGrid className="w-3.5 h-3.5" /> },
              { value: "table", label: "列表模式", icon: <List className="w-3.5 h-3.5" /> },
            ]}
          />
        </div>
      </section>

      {/* Floating Sort-Freeze Update Notification Pill */}
      {!autoSort && pendingUpdatesCount > 0 ? (
        <div className="flex justify-center">
          <button
            type="button"
            onClick={handleManualReorder}
            className="inline-flex items-center gap-2 px-4 py-1.5 rounded-full bg-brand-soft text-brand border border-brand/30 text-xs font-semibold shadow-sm hover:bg-emerald-100 transition-colors"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            <span className="tabular-nums">
              有 {pendingUpdatesCount} 条监测状态更新 · 排序已冻结防误点 · 点击重新排序
            </span>
          </button>
        </div>
      ) : null}

      {/* Main Grid + Collapsible Right Triage Queue */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
        <div className={cn(triageOpen ? "xl:col-span-8" : "xl:col-span-12")}>
          {viewMode === "card" ? (
            <div
              className={cn(
                "grid grid-cols-1 md:grid-cols-2 gap-4",
                !triageOpen && "xl:grid-cols-3",
              )}
            >
              {visibleRows.map((item) => {
                const attn = getAttentionStyle(item.riskScore);
                const phVal = item.latestValid?.phValue;
                const rosVal = item.latestValid?.rosUmol;
                const tempVal = item.latestValid?.tempC;

                return (
                  <div
                    key={item.wound.id}
                    onClick={() => openWoundDetail(item.wound.id)}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        openWoundDetail(item.wound.id);
                      }
                    }}
                    className="group rounded-2xl bg-surface border border-hairline shadow-clinical hover:border-brand/45 transition-all p-4 cursor-pointer space-y-3"
                  >
                    {/* Header: Patient code + Bed + Online/Provenance */}
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-sm font-bold text-ink-primary truncate">
                          {item.patient?.name}
                        </span>
                        <span className="px-1.5 py-0.5 rounded-md bg-subtle text-[11px] font-mono text-ink-secondary tabular-nums">
                          {item.patient?.bedNo}
                        </span>
                        <span className="text-[11px] font-mono text-ink-secondary hidden sm:inline">
                          {item.patient?.patientCode}
                        </span>
                      </div>
                      {item.provenance ? (
                        <DataProvenanceBadge kind={item.provenance} />
                      ) : (
                        <span className="text-[11px] text-ink-secondary whitespace-nowrap">
                          {item.readingHint}
                        </span>
                      )}
                    </div>

                    {/* Subheader: Wound site + Attention level */}
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <div className="text-ink-secondary truncate">
                        {WOUND_TYPE_LABELS[item.wound.woundType]} ·{" "}
                        <span className="text-ink-primary font-medium">
                          {item.wound.woundSite}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <span
                          className={cn(
                            "px-2 py-0.5 rounded-full text-[11px] font-semibold border tabular-nums",
                            attn.cls,
                          )}
                        >
                          {attn.label}
                          {item.riskScore === undefined ? "" : ` · ${item.riskScore}`}
                        </span>
                      </div>
                    </div>

                    {/* Core 3 metrics strictly from METRIC_REGISTRY (pH / ROS / Temp) */}
                    <div className="grid grid-cols-3 gap-2">
                      {(
                        [
                          { key: "ph" as const, val: phVal },
                          { key: "ros" as const, val: rosVal },
                          { key: "temp" as const, val: tempVal },
                        ] as const
                      ).map(({ key, val }) => {
                        const spec = METRIC_REGISTRY[key];
                        const sev = getMetricSeverity(key, val);
                        return (
                          <div
                            key={key}
                            className={cn(
                              "rounded-xl p-2.5 border",
                              sev === "critical"
                                ? "bg-red-50/60 border-red-200"
                                : sev === "warning"
                                  ? "bg-amber-50/60 border-amber-200"
                                  : "bg-subtle/60 border-hairline",
                            )}
                          >
                            <div className="flex items-center gap-1.5 text-[11px] text-ink-secondary">
                              <span
                                className="w-2 h-2 rounded-full"
                                style={{ backgroundColor: spec.color }}
                              />
                              <span>{spec.shortLabel}</span>
                            </div>
                            <div className="text-base font-bold text-ink-primary mt-1 tabular-nums leading-none">
                              {formatMetricValue(key, val)}
                              <span className="text-[10px] font-normal text-ink-secondary ml-0.5">
                                {spec.unit === "pH" ? "" : spec.unit}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    {/* 12h Minimal Sparkline */}
                    <div className="flex items-center justify-between gap-3 pt-1">
                      <div className="text-[11px] text-ink-secondary">
                        近 12h ROS 趋势
                        {item.qualityBadge ? (
                          <DataProvenanceBadge
                            kind={item.qualityBadge}
                            className="ml-1.5"
                          />
                        ) : null}
                      </div>
                      <SparklineSvg
                        values={item.sparklineRos}
                        color={METRIC_REGISTRY.ros.color}
                        width={132}
                        height={26}
                      />
                    </div>

                    {/* Footer: Patch lifecycle + MAX17048 battery */}
                    <div className="pt-2.5 border-t border-hairline flex flex-wrap gap-1 items-center justify-between text-[11px] text-ink-secondary tabular-nums">
                      <div className="flex items-center gap-1">贴片 <PatchLifecycleBadge snapshot={item.session} shelfLifeHours={item.patch?.shelfLifeHours} /></div>
                      <span className="inline-flex items-center gap-1">
                        <BatteryCharging className="w-3.5 h-3.5 text-teal-clinical" />
                        MAX17048 {item.device?.batteryPct ?? "--"}%
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            /* High-Density Table Mode */
            <div className="rounded-2xl bg-surface border border-hairline shadow-clinical overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="bg-subtle/80 border-b border-hairline text-[11px] font-semibold text-ink-secondary">
                      <th className="py-3 px-4">患者</th>
                      <th className="py-3 px-3">创面部位</th>
                      <th className="py-3 px-3">关注状态</th>
                      <th className="py-3 px-3">{METRIC_REGISTRY.ph.shortLabel}</th>
                      <th className="py-3 px-3">
                        {METRIC_REGISTRY.ros.shortLabel} ({METRIC_REGISTRY.ros.unit})
                      </th>
                      <th className="py-3 px-3">
                        {METRIC_REGISTRY.temp.shortLabel} ({METRIC_REGISTRY.temp.unit})
                      </th>
                      <th className="py-3 px-3">12h 趋势</th>
                      <th className="py-3 px-3">更新时间</th>
                      <th className="py-3 px-4">数据来源</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-hairline text-xs">
                    {visibleRows.map((item) => {
                      const attn = getAttentionStyle(item.riskScore);
                      return (
                        <tr
                          key={item.wound.id}
                          onClick={() => openWoundDetail(item.wound.id)}
                          className="hover:bg-brand-soft/35 cursor-pointer transition-colors"
                        >
                          <td className="py-3 px-4">
                            <div className="font-semibold text-ink-primary">
                              {item.patient?.name}
                            </div>
                            <div className="text-[11px] text-ink-secondary font-mono tabular-nums">
                              {item.patient?.bedNo} · {item.wound.woundCode}
                            </div>
                            <PatchLifecycleBadge snapshot={item.session} shelfLifeHours={item.patch?.shelfLifeHours} />
                          </td>
                          <td className="py-3 px-3">
                            <div className="text-ink-primary font-medium">
                              {item.wound.woundSite}
                            </div>
                            <div className="text-[11px] text-ink-secondary">
                              {WOUND_TYPE_LABELS[item.wound.woundType]}
                            </div>
                          </td>
                          <td className="py-3 px-3">
                            <span
                              className={cn(
                                "inline-flex px-2 py-0.5 rounded-full text-[11px] font-semibold border tabular-nums",
                                attn.cls,
                              )}
                            >
                              {attn.label}
                              {item.riskScore === undefined ? "" : ` · ${item.riskScore}`}
                            </span>
                          </td>
                          <td className="py-3 px-3 font-semibold tabular-nums">
                            {formatMetricValue("ph", item.latestValid?.phValue)}
                          </td>
                          <td className="py-3 px-3 font-semibold tabular-nums">
                            {formatMetricValue("ros", item.latestValid?.rosUmol)}
                          </td>
                          <td className="py-3 px-3 font-semibold tabular-nums">
                            {formatMetricValue("temp", item.latestValid?.tempC)}
                          </td>
                          <td className="py-3 px-3">
                            <SparklineSvg
                              values={item.sparklineRos}
                              color={METRIC_REGISTRY.ros.color}
                              width={88}
                              height={22}
                            />
                          </td>
                          <td className="py-3 px-3 text-ink-secondary tabular-nums">
                            {item.latestValid
                              ? formatRelativeMinutes(item.latestValid.recordedAt)
                              : "--"}
                          </td>
                          <td className="py-3 px-4">
                            <div className="flex items-center gap-1 flex-wrap">
                              {item.provenance ? (
                                <DataProvenanceBadge kind={item.provenance} />
                              ) : (
                                <span className="text-[11px] text-ink-secondary whitespace-nowrap">
                                  {item.readingHint}
                                </span>
                              )}
                              {item.qualityBadge ? (
                                <DataProvenanceBadge kind={item.qualityBadge} />
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>

        {/* Right Collapsible Live Triage Queue */}
        {triageOpen ? (
          <aside className="xl:col-span-4 rounded-2xl bg-surface border border-hairline shadow-clinical p-4 sticky top-20">
            <LiveTriageQueue />
          </aside>
        ) : null}
      </div>
    </div>
  );
}
