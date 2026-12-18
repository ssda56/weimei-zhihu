import { useLayoutEffect } from "react";
import { Link, matchPath, useLocation } from "react-router-dom";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";

const details = "/clinician/wounds";

export function buildWoundRoute(path: string, id: number, search = "") {
  const valid = Number.isSafeInteger(id) && id > 0;
  const params = new URLSearchParams(search);
  params.delete("woundId");
  if (matchPath(details + "/*", path)) {
    path = valid ? details + "/" + id : details;
  } else if (valid) {
    params.set("woundId", String(id));
  }
  return path + (params.size ? "?" + params : "");
}

function parseId(raw?: string) {
  return raw && /^[1-9]\d*$/.test(raw) && Number.isSafeInteger(Number(raw)) ? Number(raw) : 0;
}

export function useRouteWoundContext() {
  const { pathname, search } = useLocation();
  const user = useAuthStore((s) => s.user);
  const wounds = useTelemetryStore((s) => s.wounds);
  const patients = useTelemetryStore((s) => s.patients);
  const hydrated = useTelemetryStore((s) => s.hydrated);
  const overview = !!matchPath("/clinician/monitor", pathname);
  const selection = useUiStore((s) => overview ? s.selectedWoundId : 0);
  const ids = new URLSearchParams(search).getAll("woundId");
  const detail = matchPath(details + "/:woundId?", pathname);
  const routeId = detail
    ? parseId(detail.params.woundId)
    : parseId(ids.length === 1 ? ids[0] : undefined);

  // A patient account is scoped by its binding, never by a link supplied by a clinician.
  const own = user?.role === "PATIENT"
    ? wounds.filter((w) => w.patientId === user.linkedPatientId)
    : [];
  const target = user?.role === "DOCTOR"
    ? wounds.find((w) => w.id === (overview ? selection : routeId))
    : own.length === 1 ? own[0] : undefined;
  const patient = patients.find((p) => p.id === target?.patientId);
  const wound = hydrated && patient ? target : undefined;
  const id = wound?.id ?? 0;

  // Mirror only validated routes. Rendering and actions never wait for this effect.
  useLayoutEffect(() => {
    const ui = useUiStore.getState();
    if (hydrated && ui.selectedWoundId !== id) ui.setSelectedWoundId(id);
  }, [id, hydrated]);

  return { wound, patient, overview };
}

export function WoundSelectionPrompt() {
  return (
    <section className="mx-auto max-w-lg p-8 text-center text-ink-primary">
      <h2 className="font-semibold">请选择患者与创面</h2>
      <p role="alert" className="my-4 text-sm">未指定创面，或未找到可查看的创面。请重新选择患者与创面。</p>
      <Link className="text-brand underline" to="/clinician/monitor">返回多患者监测</Link>
    </section>
  );
}
