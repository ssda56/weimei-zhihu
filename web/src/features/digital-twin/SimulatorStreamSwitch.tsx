import { useState } from "react";
import { USE_MOCK_DATA } from "@/api/service";
import { Switch } from "@/components/ui/Primitives";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";

export function SimulatorStreamSwitch() {
  const woundId = useUiStore((s) => s.selectedWoundId);
  const deviceUid = useTelemetryStore((s) => {
    const session = s.sessions.find((item) => item.woundId === woundId && item.status === "ACTIVE");
    return s.devices.find((d) => d.id === session?.deviceId)?.deviceUid;
  });
  const checked = useTelemetryStore((s) =>
    USE_MOCK_DATA ? s.autoStreamEnabled : !!deviceUid && s.streamDevices.includes(deviceUid),
  );
  const busy = useTelemetryStore((s) => s.streamBusy);
  const toggle = useTelemetryStore((s) => s.setAutoStreamEnabled);
  const [failedWound, setFailedWound] = useState<number | null>(null);

  const change = async (enabled: boolean) => {
    setFailedWound(null);
    try {
      await toggle(enabled);
    } catch {
      setFailedWound(woundId);
    }
  };

  return (
    <div className="relative">
      <Switch
        checked={checked}
        onCheckedChange={change}
        disabled={busy || !deviceUid}
        label={busy ? "正在切换…" : "每 3 秒仿真推送"}
      />
      {failedWound === woundId && (
        <p role="alert" className="absolute z-20 right-0 top-full mt-1 w-56 rounded-xl bg-red-50 border border-red-200 p-2 text-xs text-red-800">
          仿真推送切换失败，请检查连接后重试。
        </p>
      )}
    </div>
  );
}
