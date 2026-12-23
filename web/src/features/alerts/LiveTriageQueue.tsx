import { useState } from "react";
import { AlertTriangle, BellRing, CheckCircle2, PhoneCall, ShieldCheck } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/Primitives";
import { formatFullDateTime, formatRelativeMinutes } from "@/lib/formatters";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { cn } from "@/lib/utils";

interface LiveTriageQueueProps {
  compact?: boolean;
  onNavigate?: () => void;
}

export function LiveTriageQueue({ compact = false, onNavigate }: LiveTriageQueueProps) {
  const navigate = useNavigate();
  const [error, setError] = useState("");
  const pending = useTelemetryStore((s) => s.pendingAlerts);
  const alerts = useTelemetryStore((s) => s.alerts);
  const acknowledgeAlert = useTelemetryStore((s) => s.acknowledgeAlert);
  const resolveAlert = useTelemetryStore((s) => s.resolveAlert);

  const openAndAck = alerts.filter((a) => a.status !== "RESOLVED");
  const resolved = alerts.filter((a) => a.status === "RESOLVED").slice(0, 4);

  const handleAction = async (id: number, action: "ack" | "resolve") => {
    if (pending[id]) return;
    setError("");
    try {
      if (action === "ack") await acknowledgeAlert(id);
      else await resolveAlert(id);
    } catch (caught) {
      const serverRejected = caught instanceof Error && /^API \d{3}:/.test(caught.message);
      setError(serverRejected
        ? "告警状态未能确认，可能已发生变化，请刷新列表后重试。"
        : action === "ack"
          ? "告警确认失败，请检查网络连接后重试。"
          : "告警解除失败，请检查网络连接后重试。");
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <BellRing className="w-4 h-4 text-red-600" />
          <h3 className="text-sm font-semibold text-ink-primary">实时分诊与 SOS 队列</h3>
        </div>
        <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold tabular-nums bg-red-50 text-red-700 border border-red-200">
          {openAndAck.length} 待处理
        </span>
      </div>

      {error && (
        <p role="alert" className="rounded-xl bg-red-50 text-red-800 p-3 text-xs">{error}</p>
      )}

      {openAndAck.length === 0 ? (
        <div className="rounded-xl bg-subtle/60 border border-hairline p-5 text-center space-y-1.5">
          <ShieldCheck className="w-7 h-7 text-brand mx-auto" />
          <div className="text-xs font-medium text-ink-primary">当前无未处置高危告警</div>
          <p className="text-[11px] text-ink-secondary">
            所有患者微环境阈值告警与 SOS 求助均已处理闭环
          </p>
        </div>
      ) : (
        <div className="space-y-2.5">
          {openAndAck.map((alert) => {
            const busy = pending[alert.id];
            const isSos = alert.alertType === "SOS";
            const isCritical = alert.severity === "CRITICAL";
            const isAck = alert.status === "ACKNOWLEDGED";

            return (
              <div
                key={alert.id}
                className={cn(
                  "rounded-xl border p-3 transition-colors space-y-2",
                  isSos
                    ? "bg-red-50/70 border-red-300"
                    : isCritical
                      ? "bg-red-50/40 border-red-200"
                      : "bg-amber-50/50 border-amber-200",
                )}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span
                      className={cn(
                        "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold",
                        isSos
                          ? "bg-red-600 text-white"
                          : isCritical
                            ? "bg-red-100 text-red-700"
                            : "bg-amber-100 text-amber-800",
                      )}
                    >
                      {isSos ? (
                        <PhoneCall className="w-2.5 h-2.5" />
                      ) : (
                        <AlertTriangle className="w-2.5 h-2.5" />
                      )}
                      {isSos ? "患者 SOS" : isCritical ? "高危告警" : "预警/质控"}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        navigate(`/clinician/wounds/${alert.woundId}`);
                        onNavigate?.();
                      }}
                      className="text-xs font-semibold text-ink-primary hover:text-brand underline-offset-2 hover:underline"
                    >
                      {alert.patientName} · {alert.woundSite}
                    </button>
                  </div>
                  <span className="text-[10px] text-ink-secondary tabular-nums shrink-0">
                    {formatRelativeMinutes(alert.createdAt)}
                  </span>
                </div>

                <div>
                  <div className="text-xs font-semibold text-ink-primary">{alert.title}</div>
                  <div className="text-[11px] text-ink-secondary mt-0.5 tabular-nums">
                    触发值：<span className="font-semibold text-ink-primary">{alert.metricValue}</span>
                    {" · "}
                    {alert.thresholdDesc}
                  </div>
                  {!compact ? (
                    <p className="text-[11px] text-ink-secondary mt-1 leading-relaxed">
                      {alert.recommendation}
                    </p>
                  ) : null}
                </div>

                {isAck ? (
                  <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-2.5 py-1.5 text-[11px] text-emerald-800 flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1 font-medium">
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />
                      已确认{alert.acknowledgedByName && " · " + alert.acknowledgedByName}
                    </span>
                    <span className="tabular-nums text-[10px] opacity-80">
                      {alert.acknowledgedAt ? formatFullDateTime(alert.acknowledgedAt) : ""}
                    </span>
                  </div>
                ) : null}

                <div className="flex items-center gap-2 pt-0.5">
                  {alert.status === "OPEN" ? (
                    <Button
                      size="xs"
                      variant={isSos ? "danger" : "primary"}
                      disabled={!!busy}
                      onClick={() => void handleAction(alert.id, "ack")}
                      className="flex-1"
                    >
                      {busy === "ACKNOWLEDGED" ? "正在确认…" : "确认接警"}
                    </Button>
                  ) : null}
                  <Button
                    size="xs"
                    variant="outline"
                    disabled={!!busy}
                    onClick={() => void handleAction(alert.id, "resolve")}
                    className="flex-1"
                  >
                    {busy === "RESOLVED" ? "正在解除…" : "解除告警"}
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {resolved.length > 0 ? (
        <div className="pt-2 border-t border-hairline space-y-1.5">
          <div className="text-[11px] font-medium text-ink-secondary">近期已解除记录</div>
          {resolved.map((a) => (
            <div
              key={a.id}
              className="flex items-center justify-between text-[11px] text-ink-secondary bg-subtle/50 rounded-lg px-2.5 py-1.5"
            >
              <span className="truncate">
                {a.patientName} · {a.title}
              </span>
              <span className="shrink-0 ml-2 tabular-nums text-[10px]">
                {a.resolvedAt ? formatFullDateTime(a.resolvedAt) : ""}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
