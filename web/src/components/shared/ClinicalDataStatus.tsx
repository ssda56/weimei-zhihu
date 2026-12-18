import { Button } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";

export function ClinicalDataStatus() {
  const { token, user, logout } = useAuthStore();
  const hydrated = useTelemetryStore((s) => s.hydrated);
  const hydrating = useTelemetryStore((s) => s.hydrating);
  const error = useTelemetryStore((s) => s.hydrateError);
  const reload = useTelemetryStore((s) => s.hydrateFromBackend);

  return (
    <main className="min-h-screen grid place-items-center bg-canvas p-6">
      <div className="rounded-2xl border border-hairline bg-surface p-6 shadow-clinical text-sm">
        {hydrating || (!hydrated && !error) ? (
          <p role="status">正在加载临床监测数据…</p>
        ) : (
          <>
            <p role={error ? "alert" : "status"} className={error ? "text-red-700" : "text-ink-secondary"}>
              {error ?? "暂无可查看的患者或创面记录。"}
            </p>
            <div className="mt-4 flex gap-2">
              <Button onClick={() => token && user && void reload(token, user.role)}>重新加载</Button>
              <Button variant="outline" onClick={logout}>退出登录</Button>
            </div>
          </>
        )}
      </div>
    </main>
  );
}
