/**
 * Session-scoped telemetry selectors shared by every surface (clinician, patient,
 * digital twin, roadshow screen, AI workspace).
 *
 * The provenance rule mirrors the backend `app/services/data_provenance.py`
 * (`resolve_telemetry_context`): once a session holds any real clinical telemetry
 * source, only real readings are authoritative and simulated readings are hidden;
 * simulated readings survive only while the whole session is simulated.
 *
 * Nothing here ever falls back to another session: a freshly replaced patch with no
 * reading yet yields empty lists and `undefined` latest values.
 */

import type {
  DeviceRecord,
  KineticsAssessment,
  MonitoringSession,
  SensorReading,
} from "@/api/types";
import type { ProvenanceKind } from "@/components/shared/DataProvenanceBadge";
import { resolveSourceProvenance } from "@/lib/formatters";

/** Same set as backend REAL_TELEMETRY_SOURCES. */
const REAL_TELEMETRY_SOURCES = new Set(["HARDWARE_WIFI", "HARDWARE_BLE", "MANUAL"]);
const SIMULATOR_SOURCE = "SIMULATOR";

const normalizeSource = (source: string) => String(source).toUpperCase();

const isRealSource = (source: string) => REAL_TELEMETRY_SOURCES.has(normalizeSource(source));

/** Keep only this session's authoritative readings (never another session's). */
export function filterReadingsBySessionAndProvenance(
  readings: SensorReading[],
  sessionId: number | undefined | null,
): SensorReading[] {
  if (!sessionId) return [];
  const inSession = readings.filter((r) => r.sessionId === sessionId);
  if (inSession.some((r) => isRealSource(r.dataSource))) {
    return inSession.filter((r) => isRealSource(r.dataSource));
  }
  return inSession.filter((r) => normalizeSource(r.dataSource) === SIMULATOR_SOURCE);
}

/** Keep only kinetics of this session whose reading is an authoritative reading. */
export function filterKineticsBySessionAndProvenance(
  kinetics: KineticsAssessment[],
  filteredReadings: SensorReading[],
  sessionId: number | undefined | null,
): KineticsAssessment[] {
  if (!sessionId) return [];
  const authoritative = new Set(filteredReadings.map((r) => r.id));
  return kinetics.filter((k) => k.sessionId === sessionId && authoritative.has(k.readingId));
}

// Newest by timestamp; equal or unparsable timestamps keep array order (arrays are ascending).
function pickLatest<T>(items: T[], timeOf: (item: T) => string): T | undefined {
  let best: T | undefined;
  let bestTime = Number.NEGATIVE_INFINITY;
  for (const item of items) {
    const time = Date.parse(timeOf(item));
    if (!best || !Number.isFinite(time) || !Number.isFinite(bestTime) || time >= bestTime) {
      best = item;
      bestTime = time;
    }
  }
  return best;
}

/** Latest non-INVALID reading of the given session; undefined while it has none. */
export function getLatestValidReading(filteredReadings: SensorReading[]): SensorReading | undefined {
  return pickLatest(
    filteredReadings.filter((r) => r.qualityStatus !== "INVALID"),
    (r) => r.recordedAt,
  );
}

/** Latest kinetics of the given session; undefined while it has none. */
export function getLatestKinetics(
  filteredKinetics: KineticsAssessment[],
): KineticsAssessment | undefined {
  return pickLatest(filteredKinetics, (k) => k.assessedAt);
}

export interface SessionTelemetry {
  readings: SensorReading[];
  kinetics: KineticsAssessment[];
  latestReading: SensorReading | undefined;
  latestKinetics: KineticsAssessment | undefined;
}

/** Single entry point used by all surfaces so every view shows the same values. */
export function selectSessionTelemetry(
  readings: SensorReading[],
  kinetics: KineticsAssessment[],
  sessionId: number | undefined | null,
): SessionTelemetry {
  const sessionReadings = filterReadingsBySessionAndProvenance(readings, sessionId);
  // Kinetics of INVALID readings never count as current (the backend creates none; stay safe).
  const sessionKinetics = filterKineticsBySessionAndProvenance(
    kinetics,
    sessionReadings.filter((r) => r.qualityStatus !== "INVALID"),
    sessionId,
  );
  return {
    readings: sessionReadings,
    kinetics: sessionKinetics,
    latestReading: getLatestValidReading(sessionReadings),
    latestKinetics: getLatestKinetics(sessionKinetics),
  };
}

export const AWAITING_FIRST_READING = "等待新贴片首帧读数";
export const NO_VALID_READING = "暂无有效读数";
export const NO_ACTIVE_SESSION = "暂无监测会话";

/**
 * Source badge for a session-bound reading. `null` means "no reading yet": callers must
 * show an honest waiting hint instead of claiming live collection for an empty patch.
 */
export function resolveSessionProvenance(
  reading: SensorReading | undefined,
  device: DeviceRecord | undefined,
): ProvenanceKind | null {
  if (device && !device.isOnline) return "DEVICE_OFFLINE";
  return reading ? resolveSourceProvenance(reading.dataSource, device) : null;
}

/** Honest empty-state hint for a session without a valid reading (null once data exists). */
export function sessionReadingHint(
  session: MonitoringSession | undefined,
  filteredReadings: SensorReading[],
): string | null {
  if (getLatestValidReading(filteredReadings)) return null;
  if (filteredReadings.length > 0) return NO_VALID_READING;
  return session ? AWAITING_FIRST_READING : NO_ACTIVE_SESSION;
}
