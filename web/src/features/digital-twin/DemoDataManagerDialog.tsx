import { useEffect, useRef, useState } from "react";
import { Loader2, RotateCcw, RefreshCw } from "lucide-react";
import {
  fetchDemoPatchLifecycleApi,
  updateDemoLifecycleSettingsApi,
  updateDemoPatientAutoRotateApi,
  rotateDemoPatchApi,
  setDemoPatchProgressApi,
  resetDemoScenarioApi,
} from "@/api/service";
import { WOUND_TYPE_LABELS, type DemoLifecycleOverview } from "@/api/types";
import { Dialog, Switch, Button } from "@/components/ui/Primitives";
import { PatchLifecycleBadge } from "@/components/shared/PatchLifecycleBadge";
import { formatFullDateTime } from "@/lib/formatters";
import { clinicalTime } from "@/lib/patchLifecycle";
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

export function DemoDataManagerDialog({ onClose }: { onClose: () => void }) {
  const doctor = useAuthStore((s) => s.user?.role === "DOCTOR");
  const [data, setData] = useState<DemoLifecycleOverview>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirm, setConfirm] = useState<{ id: number | null; name: string }>();
  const lock = useRef(false);
  const generation = useRef(0);
  const sessions = useTelemetryStore((s) => s.sessions);
  const refresh = useTelemetryStore((s) => s.refreshActiveSessions);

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
  }, [doctor, sessions]);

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
      const overview = await fetchDemoPatchLifecycleApi();
      setData(overview);
      setNotice(action ? "操作已确认，贴片状态已同步。" : "已同步最新演示数据。");
    } catch {
      setError(
        accepted
          ? "操作已提交，最新状态同步失败。请刷新核对，勿重复换片。"
          : action
            ? "未能确认操作结果，请检查网络与账号权限后刷新核对。"
            : "刷新失败，请检查网络与医护账号权限。",
      );
    } finally {
      lock.current = false;
      setBusy("");
    }
  }
  if (!doctor) return null;
  const enabled = data?.globalAutoRotateEnabled;
  const next = enabled
    ? data?.items
        .filter((i) => i.autoRotateEnabled && !i.holdExpired && i.nextAutoRotateAt)
        .map((i) => i.nextAutoRotateAt!)
        .sort((a, b) => clinicalTime(a) - clinicalTime(b))[0]
    : null;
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
              <p>确认恢复{confirm.name}的默认演示场景？历史记录与医学知识库均会保留。</p>
              <div className="flex gap-2">
                <Button size="xs" variant="outline" onClick={() => setConfirm(undefined)}>
                  取消
                </Button>
                <Button
                  size="xs"
                  onClick={() =>
                    void run("正在恢复默认场景…", () => resetDemoScenarioApi(confirm.id))
                  }
                >
                  确认恢复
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
                onClick={() => setConfirm({ id: null, name: "全部模拟患者" })}
              >
                <RotateCcw size={13} />
                恢复全部默认演示场景
              </Button>
            </div>
            {!data.items.length && <p>当前暂无可管理的模拟患者。</p>}
            <div className="grid sm:grid-cols-2 gap-3">
              {data.items.map((i) => (
                <article
                  key={i.woundId}
                  className="border border-hairline rounded-xl space-y-2.5 p-3 min-w-0"
                >
                  <header className="flex items-center gap-2 flex-wrap">
                    <strong className="text-sm">{i.patientName}</strong>
                    <span className="rounded-full bg-brand-soft text-brand px-2 py-1">
                      {WOUND_TYPE_LABELS[i.woundType] ?? "其他创面"}
                    </span>
                    <Switch
                      className="ml-auto"
                      label="自动换片"
                      checked={i.autoRotateEnabled}
                      onCheckedChange={(v) =>
                        void run("正在更新自动换片设置…", () =>
                          updateDemoPatientAutoRotateApi(i.woundId, v),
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
                  <div className="grid grid-cols-3 gap-1.5">
                    {presets.map(([hours, title]) => (
                      <Button
                        key={hours}
                        size="xs"
                        variant="outline"
                        className="flex-col gap-0.5"
                        onClick={() =>
                          void run("正在设置模拟进度…", () =>
                            setDemoPatchProgressApi(i.woundId, hours),
                          )
                        }
                      >
                        <span>{hours}h</span>
                        <span className="text-[10px] text-ink-secondary">{title}</span>
                      </Button>
                    ))}
                  </div>
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <Button
                      variant="secondary"
                      size="xs"
                      onClick={() => void run("正在模拟换片…", () => rotateDemoPatchApi(i.woundId))}
                    >
                      <RefreshCw size={13} />
                      立即模拟换片
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={() => setConfirm({ id: i.woundId, name: i.patientName })}
                    >
                      重置此患者
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          </fieldset>
        )}
      </div>
    </Dialog>
  );
}
