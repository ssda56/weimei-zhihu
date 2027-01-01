/** Demo patch lifecycle and scenario management APIs (clinician only). */

import { apiFetch, currentRole, currentToken } from "@/api/client";
import { mapPatchSnapshot } from "@/api/mappers";
import type {
  DemoAiReadiness,
  DemoLifecycleOverview,
  DemoPatchLifecycleItem,
  DemoScenarioMode,
} from "@/api/types";

const demoPath = "/demo/patch-lifecycle";

/** Present-only keys: a field the caller leaves out is never sent. */
const defined = (o: Record<string, unknown>) =>
  Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined));
const optBool = (v: unknown) => (typeof v === "boolean" ? v : undefined);
const optNum = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : undefined);
/** Absent -> undefined, explicit null -> null, string -> string. */
const optText = (v: unknown) => (typeof v === "string" ? v : v === null ? null : undefined);

function asFiniteNumber(x: unknown): number {
  return typeof x === "number" && Number.isFinite(x) ? x : NaN;
}

function asStringList(x: unknown): string[] | null {
  return Array.isArray(x) && x.every((s) => typeof s === "string") ? (x as string[]) : null;
}

function mapDemoAiReadiness(v: unknown): DemoAiReadiness | undefined {
  if (!v || typeof v !== "object") return undefined;
  const r = v as Record<string, unknown>;
  const status = r.status;
  // An unknown status is never shown as a readiness state.
  if (status !== "READY" && status !== "PARTIAL" && status !== "INSUFFICIENT") return undefined;
  // Every displayed number, flag and list must come from the backend: an incomplete payload is
  // omitted instead of being shown as real zeros, "none" or "unavailable".
  const recent = asFiniteNumber(r.recent_24h_valid_count);
  const requiredRecent = asFiniteNumber(r.required_24h_valid_count);
  const measurements = asFiniteNumber(r.measurement_count);
  const requiredMeasurements = asFiniteNumber(r.required_measurement_count);
  const span = asFiniteNumber(r.measurement_span_hours);
  const requiredSpan = asFiniteNumber(r.required_measurement_span_hours);
  const missingItems = asStringList(r.missing_items);
  const supportedTasks = asStringList(r.supported_tasks);
  const limitedTasks = asStringList(r.limited_tasks);
  const numbersValid = ![
    recent,
    requiredRecent,
    measurements,
    requiredMeasurements,
    span,
    requiredSpan,
  ].some((n) => Number.isNaN(n));
  const scalarsValid =
    typeof r.label === "string" &&
    typeof r.kinetics_available === "boolean" &&
    typeof r.forecast_eligible === "boolean" &&
    typeof r.forecast_status === "string";
  if (!scalarsValid || !numbersValid || !missingItems || !supportedTasks || !limitedTasks) {
    return undefined;
  }
  return {
    status,
    label: r.label as string,
    recent24hValidCount: recent,
    required24hValidCount: requiredRecent,
    latestValidReadingAt: optText(r.latest_valid_reading_at),
    measurementCount: measurements,
    requiredMeasurementCount: requiredMeasurements,
    measurementSpanHours: span,
    requiredMeasurementSpanHours: requiredSpan,
    kineticsAvailable: r.kinetics_available as boolean,
    forecastEligible: r.forecast_eligible as boolean,
    forecastStatus: r.forecast_status as string,
    missingItems,
    supportedTasks,
    limitedTasks,
  };
}

function mapDemoPatchLifecycleItem(
  item: Record<string, unknown>,
  serverTime: string,
): DemoPatchLifecycleItem {
  if (
    !Number.isInteger(item.wound_id) ||
    item.is_simulated === false ||
    typeof item.auto_rotate_enabled !== "boolean" ||
    !Number.isFinite(item.remaining_seconds)
  ) {
    throw new Error("模拟贴片资料不完整。");
  }
  const demoScenarioMode =
    item.demo_scenario_mode === "STANDARD" || item.demo_scenario_mode === "INSUFFICIENT_DEMO"
      ? item.demo_scenario_mode
      : undefined;
  return {
    ...mapPatchSnapshot({
      ...item,
      server_time: serverTime,
      is_simulated: true,
      patch_lifecycle_status: item.lifecycle_status ?? item.patch_lifecycle_status,
    }),
    patientId: Number(item.patient_id),
    patientCode: String(item.patient_code ?? ""),
    patientName: String(item.patient_name ?? "姓名未登记"),
    woundId: Number(item.wound_id),
    woundCode: String(item.wound_code ?? ""),
    woundType: item.wound_type as DemoPatchLifecycleItem["woundType"],
    sessionId: Number(item.session_id),
    patchId: Number(item.patch_id),
    deviceId: Number(item.device_id),
    deviceUid: String(item.device_uid ?? "未登记"),
    autoRotateEnabled: item.auto_rotate_enabled,
    holdExpired: item.hold_expired === true,
    nextAutoRotateAt: item.next_auto_rotate_at ? String(item.next_auto_rotate_at) : null,
    rotationCount: Number(item.rotation_count),
    lastRotatedAt: item.last_rotated_at ? String(item.last_rotated_at) : null,
    defaultUsedHours: Number(item.default_used_hours),
    defaultScenario: String(item.default_scenario ?? ""),
    autoTelemetryEnabled: optBool(item.auto_telemetry_enabled),
    highFreqStreaming: optBool(item.high_freq_streaming),
    lastSampledAt: optText(item.last_sampled_at),
    nextSampleAt: optText(item.next_sample_at),
    lastSampleError: optText(item.last_sample_error),
    demoScenarioMode,
    aiReadiness: mapDemoAiReadiness(item.ai_readiness),
  };
}

async function demoRequest(
  path: string,
  method = "GET",
  payload?: object,
): Promise<DemoLifecycleOverview> {
  if (currentRole() !== "DOCTOR") {
    throw new Error("仅医护账号可管理演示数据。");
  }
  const raw = await apiFetch<
    Record<string, unknown> & {
      global_auto_rotate_enabled: boolean;
      server_time: string;
      items: Record<string, unknown>[];
    }
  >(demoPath + path, {
    token: currentToken(),
    method,
    body: payload && JSON.stringify(payload),
    signal: AbortSignal.timeout(30000),
  });
  return mapDemoOverview(raw);
}

/** Validate and map the demo overview; Phase 21 fields stay undefined when absent. */
export function mapDemoOverview(raw: Record<string, unknown>): DemoLifecycleOverview {
  if (
    typeof raw.global_auto_rotate_enabled !== "boolean" ||
    typeof raw.server_time !== "string" ||
    !raw.server_time ||
    !Array.isArray(raw.items)
  ) {
    throw new Error("演示数据不完整。");
  }
  const serverTime = raw.server_time;
  return {
    globalAutoRotateEnabled: raw.global_auto_rotate_enabled,
    serverTime,
    globalAutoTelemetryEnabled: optBool(raw.global_auto_telemetry_enabled),
    telemetryIntervalMinutes: optNum(raw.telemetry_interval_minutes),
    monitorRunning: optBool(raw.monitor_running),
    monitorLastError: optText(raw.monitor_last_error),
    items: raw.items.map((item) => mapDemoPatchLifecycleItem(item, serverTime)),
  };
}

export const fetchDemoPatchLifecycleApi = () => demoRequest("");

/** A plain boolean keeps the original single-switch behaviour. */
export const updateDemoLifecycleSettingsApi = (
  settings:
    | boolean
    | {
        globalAutoRotateEnabled?: boolean;
        globalAutoTelemetryEnabled?: boolean;
        telemetryIntervalMinutes?: number;
      },
) =>
  demoRequest(
    "/settings",
    "PATCH",
    typeof settings === "boolean"
      ? { global_auto_rotate_enabled: settings }
      : defined({
          global_auto_rotate_enabled: settings.globalAutoRotateEnabled,
          global_auto_telemetry_enabled: settings.globalAutoTelemetryEnabled,
          telemetry_interval_minutes: settings.telemetryIntervalMinutes,
        }),
  );

export const updateDemoPatientSettingsApi = (
  id: number,
  settings: { autoRotateEnabled?: boolean; autoTelemetryEnabled?: boolean },
) =>
  demoRequest(
    "/patients/" + id,
    "PATCH",
    defined({
      auto_rotate_enabled: settings.autoRotateEnabled,
      auto_telemetry_enabled: settings.autoTelemetryEnabled,
    }),
  );

export const updateDemoPatientAutoRotateApi = (id: number, enabled: boolean) =>
  updateDemoPatientSettingsApi(id, { autoRotateEnabled: enabled });

/** Initialise one simulated patient (or all of them with null) into a demo scenario. */
export const initializeDemoScenarioApi = (woundId: number | null, mode?: DemoScenarioMode) =>
  demoRequest("/initialize-demo", "POST", defined({ wound_id: woundId, mode }));

export const rotateDemoPatchApi = (id: number) =>
  demoRequest("/patients/" + id + "/rotate", "POST");

export const setDemoPatchProgressApi = (
  id: number,
  usedHours: number,
  holdExpired = usedHours === 72,
) =>
  demoRequest("/patients/" + id + "/progress", "POST", {
    used_hours: usedHours,
    hold_expired: holdExpired,
  });

export const resetDemoScenarioApi = (id: number | null = null) =>
  demoRequest("/reset", "POST", { wound_id: id });
