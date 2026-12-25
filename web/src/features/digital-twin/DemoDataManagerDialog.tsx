import { useEffect, useRef, useState } from "react";
import { Loader2, RotateCcw, RefreshCw } from "lucide-react";
import {
  fetchDemoPatchLifecycleApi,
  updateDemoLifecycleSettingsApi,
  updateDemoPatientSettingsApi,
  initializeDemoScenarioApi,
  rotateDemoPatchApi,
  setDemoPatchProgressApi,
  resetDemoScenarioApi,
} from "@/api/service";
import {
  WOUND_TYPE_LABELS,
  type DemoAiReadiness,
  type DemoLifecycleOverview,
} from "@/api/types";
import { Dialog, Switch, Button } from "@/components/ui/Primitives";
import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { formatFullDateTime } from "@/lib/formatters";
import { clinicalTime } from "@/lib/patchLifecycle";
import { cn } from "@/lib/utils";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useAuthStore } from "@/stores/authStore";

const presets = [
  [0, "全新贴片"],
  [12, "初期使用"],
  [36, "使用中期"],
  [60, "即将到期"],
  [71, "临近到期"],
  [72, "模拟到期"],
] as const;

type Confirm = {
  kind: "reset" | "init-all" | "init-standard" | "init-insufficient";
  id: number | null;
  name: string;
};

const CONFIRM_TEXT: Record<Confirm["kind"], (name: string) => string> = {
  reset: (name) => `确认恢复${name}的默认演示场景？历史记录与医学知识库均会保留。`,
  "init-all": () =>
    "确认一键初始化全部演示场景？仅作用于模拟患者，真实数据与医学知识库均会保留。",
  "init-standard": (name) =>
    `确认将${name}初始化为标准演示场景？仅作用于该模拟患者，真实数据与医学知识库均会保留。`,
  "init-insufficient": (name) =>
    `确认将${name}设为数据不足场景？仅作用于该模拟患者，真实数据与医学知识库均会保留。`,
};
const CONFIRM_LABEL: Record<Confirm["kind"], string> = {
  reset: "确认恢复",
  "init-all": "确认初始化",
  "init-standard": "确认初始化",
  "init-insufficient": "确认设置",
};

const READINESS_BADGE: Record<DemoAiReadiness["status"], { text: string; cls: string }> = {
  READY: { text: "已就绪", cls: "bg-brand-soft text-brand" },
  PARTIAL: { text: "部分就绪", cls: "bg-amber-50 text-amber-900" },
  INSUFFICIENT: { text: "数据不足", cls: "bg-red-50 text-red-800" },
};
const FORECAST_STATUS_LABELS: Record<string, string> = {
  ELIGIBLE: "符合预测条件",
  INSUFFICIENT_DATA: "数据不足",
  ZERO_AREA_PENDING_CONFIRMATION: "零面积待确认",
  NON_DECREASING_AREA: "面积未减小",
};
const hours = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

/** Readiness of one simulated patient, shown exactly as the backend computed it. */
function Readiness({
  r,
  open,
  toggle,
}: {
  r: DemoAiReadiness;
  open: boolean;
  toggle: () => void;
}) {
  const badge = READINESS_BADGE[r.status];
  const forecast = r.forecastStatus
    ? (FORECAST_STATUS_LABELS[r.forecastStatus] ?? r.forecastStatus)
    : "";
  return (
    <div className="rounded-xl bg-subtle/60 p-2.5 space-y-1.5 text-[11px]">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-semibold text-ink-primary">AI 演示数据就绪度</span>
        <span className={cn("rounded-full px-2 py-0.5 font-semibold", badge.cls)}>
          {badge.text}
        </span>
        <button
          type="button"
          className="ml-auto underline text-ink-secondary"
          aria-expanded={open}
          onClick={toggle}
        >
          {open ? "收起" : "展开"}
        </button>
      </div>
      {r.label && <p className="text-ink-secondary">{r.label}</p>}
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1">
        <div>
          近 24h 有效遥测{" "}
          <strong className="text-ink-primary">
            {r.recent24hValidCount} / {r.required24hValidCount}
          </strong>
        </div>
        <div>
          宏观测量{" "}
          <strong className="text-ink-primary">
            {r.measurementCount} / {r.requiredMeasurementCount} 次
          </strong>
        </div>
        <div>
          测量跨度{" "}
          <strong className="text-ink-primary">
            {hours(r.measurementSpanHours)} / {hours(r.requiredMeasurementSpanHours)} 小时
          </strong>
        </div>
        <div>
          动力学{" "}
          <strong className="text-ink-primary">
            {r.kineticsAvailable ? "可用" : "不可用"}
          </strong>
        </div>
        <div className="col-span-2">
          愈合预测{" "}
          <strong className="text-ink-primary">
            {r.forecastEligible ? "可预测" : "不可预测"}
          </strong>
          {forecast ? `（${forecast}）` : ""}
        </div>
      </dl>
      {open ? (
        <div className="space-y-1 pt-1 border-t border-hairline">
          <p>
            <span className="font-medium">缺失项：</span>
            {r.missingItems.length ? r.missingItems.join("；") : "无"}
          </p>
          <p>
            <span className="font-medium">已就绪任务：</span>
            {r.supportedTasks.length ? r.supportedTasks.join("、") : "无"}
          </p>
          <p>
            <span className="font-medium">受限任务：</span>
            {r.limitedTasks.length ? r.limitedTasks.join("、") : "无"}
          </p>
        </div>
      ) : null}
    </div>
  );
}

export function DemoDataManagerDialog({ onClose }: { onClose: () => void }) {
  const doctor = useAuthStore((s) => s.user?.role === "DOCTOR");
  const [data, setData] = useState<DemoLifecycleOverview>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirm, setConfirm] = useState<Confirm>();
  const [expanded, setExpanded] = useState<number[]>([]);
  const lock = useRef(false);
  const generation = useRef(0);
  const refresh = useTelemetryStore((s) => s.refreshActiveSessions);

  // Load once when the dialog opens. Session synchronization after patch
  // rotation must not invalidate this request and start another heavy overview.
  useEffect(() => {
    if (!doctor || lock.current) return;
    const version = ++generation.current;
    fetchDemoPatchLifecycleApi()
      .then((value) => {
        if (version === generation.current) {
          setData(value);
          setError("");
        }
      })
      .catch(() => {
        if (version === generation.current)
          setError("演示数据加载失败，请检查网络及医护账号权限。");
      });
    return () => {
      generation.current++;
    };
  }, [doctor]);

  async function run(label: string, action?: () => Promise<DemoLifecycleOverview>) {
    if (!doctor || lock.current) return;
    lock.current = true;
    generation.current++;
    setBusy(label);
    setNotice("");
    setError("");
    setConfirm(undefined);
    let accepted = false;
    try {
      if (action) {
        setData(await action());
        accepted = true;
      }
      await refresh();
      // Mutation endpoints already return the refreshed overview. Avoid a second
      // expensive readiness read; only an explicit refresh performs a new GET.
      if (!action) {
        setData(await fetchDemoPatchLifecycleApi());
      }
      setNotice(action ? "操作已确认，演示数据与贴片状态已同步。" : "已同步最新演示数据。");
    } catch {
      setError(
        accepted
          ? "操作已提交，最新状态同步失败。请刷新核对，勿重复操作。"
          : action
            ? "未能确认操作结果，请检查网络与账号权限后刷新核对。"
            : "刷新失败，请检查网络与医护账号权限。",
      );
    } finally {
      lock.current = false;
      setBusy("");
    }
  }

  function confirmAction(c: Confirm) {
    if (c.kind === "reset")
      return run("正在恢复默认场景…", () => resetDemoScenarioApi(c.id));
    if (c.kind === "init-all")
      return run("正在初始化全部演示场景…", () => initializeDemoScenarioApi(null));
    return run(
      c.kind === "init-standard" ? "正在初始化标准演示…" : "正在设置数据不足场景…",
      () =>
        initializeDemoScenarioApi(
          c.id,
          c.kind === "init-standard" ? "STANDARD" : "INSUFFICIENT_DEMO",
        ),
    );
  }

  if (!doctor) return null;
  const enabled = data?.globalAutoRotateEnabled;
  const next = enabled
    ? data?.items
        .filter((i) => i.autoRotateEnabled && !i.holdExpired && i.nextAutoRotateAt)
        .map((i) => i.nextAutoRotateAt!)
        .sort((a, b) => clinicalTime(a) - clinicalTime(b))[0]
    : null;
  // Every Phase 21 control appears only when the backend actually reports its field, so an
  // older backend shows neither dead buttons nor made-up values.
  const telemetry = typeof data?.globalAutoTelemetryEnabled === "boolean";
  const interval = data?.telemetryIntervalMinutes;
  const monitor = typeof data?.monitorRunning === "boolean";
  // The initialise endpoint ships with the Phase 21 overview: the top-level fields are the
  // primary signal, the per-item fields a fallback for a partial response.
  const canInit =
    telemetry ||
    typeof interval === "number" ||
    monitor ||
    !!data?.items.some(
      (i) => i.demoScenarioMode !== undefined || i.aiReadiness !== undefined,
    );
  const intervalOptions =
    typeof interval === "number" && ![15, 30, 60].includes(interval)
      ? [interval, 15, 30, 60]
      : [15, 30, 60];
  return (
    <Dialog
      open
      title="演示数据管理"
      description="仅管理模拟贴片。自动换片与医嘱换药安排相互独立。"
      maxWidth="max-w-4xl"
      closeDisabled={!!busy}
      onClose={onClose}
    >
      <div className="space-y-3 text-xs tabular-nums">
        <div className="sticky top-0 z-10 bg-surface space-y-2">
          {(busy || (!data && !error)) && (
            <p role="status" className="flex items-center gap-2 p-2 text-brand">
              <Loader2 className="animate-spin" size={15} />
              {busy || "正在加载演示数据…"}
            </p>
          )}
          {error && (
            <div
              role="alert"
              className="rounded-xl bg-red-50 p-3 text-red-800 flex items-center justify-between"
            >
              {error}
              <Button variant="outline" size="xs" onClick={() => void run("正在刷新…")}>
                刷新核对
              </Button>
            </div>
          )}
          {notice && (
            <p role="status" className="text-brand">
              {notice}
            </p>
          )}
          {confirm && (
            <div className="rounded-xl bg-amber-50 p-3 text-amber-900 space-y-2" role="alert">
              <p>{CONFIRM_TEXT[confirm.kind](confirm.name)}</p>
              <div className="flex gap-2">
                <Button size="xs" variant="outline" onClick={() => setConfirm(undefined)}>
                  取消
                </Button>
                <Button size="xs" onClick={() => void confirmAction(confirm)}>
                  {CONFIRM_LABEL[confirm.kind]}
                </Button>
              </div>
            </div>
          )}
        </div>
        {data && (
          <fieldset
            disabled={!!busy || !!error || !!confirm}
            className="space-y-3 min-w-0 disabled:opacity-75"
          >
            <div className="bg-brand-soft/60 p-3 rounded-xl flex items-center gap-3 flex-wrap">
              <Switch
                checked={data.globalAutoRotateEnabled}
                label="模拟贴片自动轮换总开关"
                onCheckedChange={(v) =>
                  void run("正在更新总开关…", () => updateDemoLifecycleSettingsApi(v))
                }
              />
              <span>
                {enabled ? "已开启" : "已关闭"} ·{" "}
                {next ? "最早预计换片 " + formatFullDateTime(next) : "暂无自动换片计划"}
              </span>
              <Button
                size="xs"
                variant="outline"
                className="ml-auto"
                onClick={() => setConfirm({ kind: "reset", id: null, name: "全部模拟患者" })}
              >
                <RotateCcw size={13} />
                恢复全部默认演示场景
              </Button>
            </div>
            {(telemetry || typeof interval === "number" || monitor || canInit) && (
              <div className="bg-brand-soft/60 p-3 rounded-xl flex items-center gap-3 flex-wrap">
                {telemetry && (
                  <Switch
                    checked={data.globalAutoTelemetryEnabled === true}
                    label="模拟遥测自动维持"
                    onCheckedChange={(v) =>
                      void run("正在更新遥测维持设置…", () =>
                        updateDemoLifecycleSettingsApi({ globalAutoTelemetryEnabled: v }),
                      )
                    }
                  />
                )}
                {typeof interval === "number" && (
                  <label className="flex items-center gap-1">
                    后台采样间隔
                    <select
                      className="rounded-lg bg-surface border border-hairline p-1"
                      value={interval}
                      onChange={(e) =>
                        void run("正在更新采样间隔…", () =>
                          updateDemoLifecycleSettingsApi({
                            telemetryIntervalMinutes: Number(e.target.value),
                          }),
                        )
                      }
                    >
                      {intervalOptions.map((m) => (
                        <option key={m} value={m}>
                          {m} 分钟
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {monitor && (
                  <span className={data.monitorLastError ? "text-red-700" : "text-ink-secondary"}>
                    后台任务{data.monitorRunning ? "运行中" : "未运行"}
                    {data.monitorLastError ? ` · 异常：${data.monitorLastError}` : ""}
                  </span>
                )}
                {canInit && (
                  <Button
                    size="xs"
                    variant="outline"
                    className="ml-auto"
                    onClick={() =>
                      setConfirm({ kind: "init-all", id: null, name: "全部模拟患者" })
                    }
                  >
                    一键初始化全部演示场景
                  </Button>
                )}
              </div>
            )}
            {!data.items.length && <p>当前暂无可管理的模拟患者。</p>}
            <div className="grid sm:grid-cols-2 gap-3">
              {data.items.map((i) => {
                const sampling = typeof i.autoTelemetryEnabled === "boolean";
                const timing = i.lastSampledAt !== undefined || i.nextSampleAt !== undefined;
                return (
                  <article
                    key={i.woundId}
                    className="border border-hairline rounded-xl space-y-2.5 p-3 min-w-0"
                  >
                    <header className="flex items-center gap-2 flex-wrap">
                      <strong className="text-sm">{i.patientName}</strong>
                      <span className="rounded-full bg-brand-soft text-brand px-2 py-1">
                        {WOUND_TYPE_LABELS[i.woundType] ?? "其他创面"}
                      </span>
                      {i.demoScenarioMode && (
                        <span className="rounded-full bg-subtle px-2 py-1">
                          {i.demoScenarioMode === "STANDARD" ? "标准演示" : "数据不足场景"}
                        </span>
                      )}
                      <Switch
                        className="ml-auto"
                        label="自动换片"
                        checked={i.autoRotateEnabled}
                        onCheckedChange={(v) =>
                          void run("正在更新自动换片设置…", () =>
                            updateDemoPatientSettingsApi(i.woundId, { autoRotateEnabled: v }),
                          )
                        }
                      />
                    </header>
                    <p className="text-ink-secondary break-all">
                      设备 {i.deviceUid} · 贴片 {i.patchSn}
                    </p>
                    <PatchLifecycleBadge snapshot={i} detailed />
                    <div className="flex flex-wrap justify-between gap-1 text-[11px] text-ink-secondary">
                      <span className={i.holdExpired ? "text-red-700" : ""}>
                        {i.holdExpired
                          ? "已暂停轮换 · 停留到期态供演示"
                          : !enabled || !i.autoRotateEnabled
                            ? "自动轮换已关闭"
                            : i.nextAutoRotateAt
                              ? "下次预计 " + formatFullDateTime(i.nextAutoRotateAt)
                              : "暂无预计换片时间"}
                      </span>
                      <span>累计换片 {i.rotationCount} 次</span>
                    </div>
                    {(sampling || timing || i.lastSampleError) && (
                      <div className="space-y-1 text-[11px] text-ink-secondary">
                        <div className="flex items-center gap-2 flex-wrap">
                          {sampling && (
                            <Switch
                              label="自动采样"
                              checked={i.autoTelemetryEnabled === true}
                              disabled={i.highFreqStreaming === true}
                              onCheckedChange={(v) =>
                                void run("正在更新自动采样设置…", () =>
                                  updateDemoPatientSettingsApi(i.woundId, {
                                    autoTelemetryEnabled: v,
                                  }),
                                )
                              }
                            />
                          )}
                          {i.highFreqStreaming === true && (
                            <span className="text-amber-800">高频推送中，低频采样已暂停</span>
                          )}
                        </div>
                        {timing && (
                          <p>
                            {i.lastSampledAt
                              ? "最近采样 " + formatFullDateTime(i.lastSampledAt)
                              : "尚无采样记录"}
                            {i.nextSampleAt
                              ? " · 下次预计 " + formatFullDateTime(i.nextSampleAt)
                              : " · 暂无下次采样计划"}
                          </p>
                        )}
                        {i.lastSampleError && (
                          <p className="text-red-700">采样异常：{i.lastSampleError}</p>
                        )}
                      </div>
                    )}
                    {i.aiReadiness && (
                      <Readiness
                        r={i.aiReadiness}
                        open={expanded.includes(i.woundId)}
                        toggle={() =>
                          setExpanded((prev) =>
                            prev.includes(i.woundId)
                              ? prev.filter((x) => x !== i.woundId)
                              : [...prev, i.woundId],
                          )
                        }
                      />
                    )}
                    <div className="grid grid-cols-3 gap-1.5">
                      {presets.map(([usedHours, title]) => (
                        <Button
                          key={usedHours}
                          size="xs"
                          variant="outline"
                          className="flex-col gap-0.5"
                          onClick={() =>
                            void run("正在设置模拟进度…", () =>
                              setDemoPatchProgressApi(i.woundId, usedHours),
                            )
                          }
                        >
                          <span>{usedHours}h</span>
                          <span className="text-[10px] text-ink-secondary">{title}</span>
                        </Button>
                      ))}
                    </div>
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <Button
                        variant="secondary"
                        size="xs"
                        onClick={() =>
                          void run("正在模拟换片…", () => rotateDemoPatchApi(i.woundId))
                        }
                      >
                        <RefreshCw size={13} />
                        立即模拟换片
                      </Button>
                      <Button
                        size="xs"
                        variant="ghost"
                        onClick={() =>
                          setConfirm({ kind: "reset", id: i.woundId, name: i.patientName })
                        }
                      >
                        重置此患者
                      </Button>
                    </div>
                    {canInit && (
                      <div className="flex items-center gap-2 flex-wrap">
                        <Button
                          size="xs"
                          variant="outline"
                          onClick={() =>
                            setConfirm({
                              kind: "init-standard",
                              id: i.woundId,
                              name: i.patientName,
                            })
                          }
                        >
                          初始化标准演示
                        </Button>
                        <Button
                          size="xs"
                          variant="outline"
                          onClick={() =>
                            setConfirm({
                              kind: "init-insufficient",
                              id: i.woundId,
                              name: i.patientName,
                            })
                          }
                        >
                          设为数据不足场景
                        </Button>
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          </fieldset>
        )}
      </div>
    </Dialog>
  );
}
