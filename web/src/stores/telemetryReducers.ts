/**
 * Pure state-transition functions for telemetry deduplication, session merging,
 * provenance-aware live projection, countdown preservation, and alert reconciliation.
 */

import type {
  AlertRecord,
  CareEvent,
  HexFrameLogEntry,
  KineticsAssessment,
  MonitoringSession,
  PatchRecord,
  SensorReading,
} from "@/api/types";
import { filterReadingsBySessionAndProvenance } from "@/lib/telemetrySelectors";
import type { TelemetryDataState } from "@/stores/telemetryTypes";

export function isValidAlertRecord(alert: AlertRecord): boolean {
  return (
    Number.isSafeInteger(alert.id) &&
    alert.id > 0 &&
    Number.isSafeInteger(alert.woundId) &&
    alert.woundId > 0 &&
    Number.isSafeInteger(alert.sessionId) &&
    alert.sessionId > 0
  );
}

/** Pure countdown remaining-seconds calculation for a session snapshot at `nowMs`. */
export function computeRemainingCountdownSeconds(
  session: Pick<
    MonitoringSession,
    "remainingSeconds" | "effectiveUsedSeconds" | "shelfLifeHours" | "syncedAtMs" | "patchLifecycleStatus"
  >,
  nowMs: number,
  defaultShelfLifeHours = 72,
): number | null {
  const limit = (session.shelfLifeHours ?? defaultShelfLifeHours) * 3600;
  if (!Number.isFinite(limit) || limit <= 0) return null;
  if (session.patchLifecycleStatus === "EXPIRED") return 0;
  const elapsed = Math.max(0, Math.floor((nowMs - (session.syncedAtMs ?? nowMs)) / 1000));
  const baseRemaining =
    session.remainingSeconds ??
    (session.effectiveUsedSeconds != null ? limit - session.effectiveUsedSeconds : null);
  if (baseRemaining === null || !Number.isFinite(baseRemaining)) return null;
  return Math.max(0, Math.min(limit, baseRemaining - elapsed));
}

function buildHexFrameLogEntry(
  wid: number,
  reading: SensorReading,
  deviceUid: string,
): HexFrameLogEntry | null {
  if (!reading.rawHexFrame) return null;
  return {
    id: `hex-${reading.id}`,
    woundId: wid,
    timestamp: reading.recordedAt,
    deviceUid,
    seqNo: reading.seqNo,
    hexFrame: reading.rawHexFrame,
    crcValid: true,
    dedupStatus: "ACCEPTED",
    qualityStatus: reading.qualityStatus,
    summary: `pH ${reading.phValue?.toFixed(2) ?? "--"} | ROS ${reading.rosUmol?.toFixed(1) ?? "--"}`,
  };
}

// HTTP and WebSocket may deliver the same persisted observation in either order.
export function appendReading(
  state: TelemetryDataState,
  wid: number,
  mapped: { reading: SensorReading; kinetics?: KineticsAssessment },
  deviceUid: string,
): Partial<TelemetryDataState> {
  const { reading, kinetics } = mapped;
  if (!state.wounds.some((w) => w.id === wid) || !reading.id || !reading.sessionId) return state;
  const sid = reading.sessionId;
  // The frame's session must belong to the announced wound; anything else is not trusted.
  if (!state.sessions.some((s) => s.id === sid && s.woundId === wid)) return state;
  const prevList = state.readingsBySession[sid] ?? [];
  if (prevList.some((r) => r.id === reading.id)) return state;

  const nextList = [...prevList.slice(-119), reading];
  const prevKin = state.kineticsBySession[sid] ?? [];
  const nextKinList = kinetics ? [...prevKin.slice(-119), kinetics] : prevKin;

  // A frame is live only for the wound's current patch; a late frame of a closed session
  // stays in that session's own cache and never touches the live view.
  const isActive = state.sessions.some(
    (s) => s.id === sid && s.woundId === wid && s.status === "ACTIVE",
  );
  const authoritativeReading =
    reading.qualityStatus !== "INVALID" &&
    filterReadingsBySessionAndProvenance(nextList, sid).some((r) => r.id === reading.id);
  const hexEntry = isActive ? buildHexFrameLogEntry(wid, reading, deviceUid) : null;

  return {
    readingsBySession: { ...state.readingsBySession, [sid]: nextList },
    kineticsBySession: { ...state.kineticsBySession, [sid]: nextKinList },
    readingsByWound: isActive
      ? { ...state.readingsByWound, [wid]: nextList }
      : state.readingsByWound,
    kineticsByWound: isActive
      ? { ...state.kineticsByWound, [wid]: nextKinList }
      : state.kineticsByWound,
    // The wound stage follows only kinetics that the live view actually shows.
    wounds:
      isActive && kinetics && authoritativeReading
        ? state.wounds.map((w) => (w.id === wid ? { ...w, currentStage: kinetics.woundStage } : w))
        : state.wounds,
    hexLogs: hexEntry ? [hexEntry, ...state.hexLogs].slice(0, 40) : state.hexLogs,
    liveTick: state.liveTick + 1,
  };
}

// The live view of a wound is exactly its ACTIVE session's cache (empty for a new patch).
export function liveViewFor(
  state: Pick<TelemetryDataState, "readingsByWound" | "kineticsByWound" | "readingsBySession" | "kineticsBySession">,
  woundId: number,
  sessions: MonitoringSession[],
) {
  const active = sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
  return {
    readingsByWound: {
      ...state.readingsByWound,
      [woundId]: active ? (state.readingsBySession[active.id] ?? []) : [],
    },
    kineticsByWound: {
      ...state.kineticsByWound,
      [woundId]: active ? (state.kineticsBySession[active.id] ?? []) : [],
    },
  };
}

function isValidActiveSessionUpdate(
  state: TelemetryDataState,
  session: MonitoringSession,
  patch: PatchRecord,
): boolean {
  if (
    !session.id ||
    !session.deviceId ||
    !session.patchId ||
    session.status !== "ACTIVE" ||
    patch.id !== session.patchId ||
    !state.wounds.some((w) => w.id === session.woundId)
  ) {
    return false;
  }
  // A session the server already closed never reopens (stale frame or replayed response).
  return !state.sessions.some((s) => s.id === session.id && s.status === "CLOSED");
}

function isStaleActiveSnapshot(
  current: MonitoringSession | undefined,
  incoming: MonitoringSession,
): boolean {
  if (!current) return false;
  if (incoming.id < current.id) return true;
  if (incoming.id === current.id && current.serverTime && incoming.serverTime) {
    return Date.parse(incoming.serverTime) < Date.parse(current.serverTime);
  }
  return false;
}

function preserveDuplicateCountdown(
  current: MonitoringSession | undefined,
  incoming: MonitoringSession,
): MonitoringSession {
  // A duplicate delivery must not restart the elapsed interval of the same snapshot.
  const sameSnapshot =
    current?.id === incoming.id &&
    Boolean(current.serverTime) &&
    current.serverTime === incoming.serverTime &&
    current.remainingSeconds === incoming.remainingSeconds &&
    current.effectiveUsedSeconds === incoming.effectiveUsedSeconds;
  return sameSnapshot ? { ...incoming, syncedAtMs: current.syncedAtMs } : incoming;
}

export function mergeActiveSession(
  state: TelemetryDataState,
  incomingSession: MonitoringSession,
  patch: PatchRecord,
  event?: CareEvent,
): Partial<TelemetryDataState> {
  if (!isValidActiveSessionUpdate(state, incomingSession, patch)) return {};
  const { woundId, id, patchId } = incomingSession;
  const old = state.sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
  if (isStaleActiveSnapshot(old, incomingSession)) return {};

  const session = preserveDuplicateCountdown(old, incomingSession);
  const careEventsByWound =
    event?.id && event.woundId === woundId
      ? {
          ...state.careEventsByWound,
          [woundId]: [
            event,
            ...(state.careEventsByWound[woundId] ?? []).filter((e) => e.id !== event.id),
          ],
        }
      : state.careEventsByWound;

  const sessions = [
    ...state.sessions
      .filter((s) => s.id !== id)
      .map((s) =>
        s.id === old?.id
          ? {
              ...s,
              status: "CLOSED" as const,
              endedAt: session.startedAt,
              endReason: "PATCH_CHANGE" as const,
            }
          : s,
      ),
    session,
  ];

  return {
    sessions,
    patches: [
      ...state.patches
        .filter((p) => p.id !== patchId)
        .map((p) => (p.id === old?.patchId ? { ...p, status: "REPLACED" as const } : p)),
      { ...patch, status: "IN_USE" },
    ],
    careEventsByWound,
    // A new patch starts from its own (empty) cache and never inherits the old patch's readings.
    ...(old?.id !== id ? liveViewFor(state, woundId, sessions) : {}),
    liveTick: state.liveTick + 1,
  };
}

function shouldSkipIncomingSession(
  prev: MonitoringSession | undefined,
  next: MonitoringSession,
): boolean {
  if (prev?.status === "CLOSED" && next.status === "ACTIVE") return true;
  // An older snapshot (out-of-order response) must not roll back countdown or cumulative release.
  if (
    prev?.status === "ACTIVE" &&
    next.status === "ACTIVE" &&
    prev.serverTime &&
    next.serverTime &&
    Date.parse(next.serverTime) < Date.parse(prev.serverTime)
  ) {
    return true;
  }
  return false;
}

// Merge a server session list without ever reviving a closed session or leaving two ACTIVE ones.
export function mergeServerSessions(
  current: MonitoringSession[],
  incoming: MonitoringSession[],
): MonitoringSession[] {
  const byId = new Map(current.map((s) => [s.id, s]));
  for (const next of incoming) {
    const prev = byId.get(next.id);
    if (shouldSkipIncomingSession(prev, next)) continue;
    const normalized = preserveDuplicateCountdown(prev, next);
    byId.set(
      next.id,
      prev
        ? {
            ...prev,
            ...normalized,
            patchSn: normalized.patchSn ?? prev.patchSn,
            deviceUid: normalized.deviceUid ?? prev.deviceUid,
          }
        : normalized,
    );
  }
  const merged = [...byId.values()];
  const newestActive = new Map<number, MonitoringSession>();
  for (const s of merged) {
    const top = newestActive.get(s.woundId);
    if (s.status === "ACTIVE" && (!top || s.id > top.id)) newestActive.set(s.woundId, s);
  }
  return merged.map((s) => {
    const top = newestActive.get(s.woundId);
    if (s.status !== "ACTIVE" || !top || top.id === s.id) return s;
    return {
      ...s,
      status: "CLOSED" as const,
      endedAt: top.startedAt,
      endReason: "PATCH_CHANGE" as const,
    };
  });
}

// Merge by id and restore chronological order, so a late REST response never drops newer WS frames.
export function mergeTelemetry<T extends { id: number }>(
  existing: T[],
  incoming: T[],
  timeOf: (item: T) => string,
): T[] {
  const byId = new Map<number, T>();
  for (const item of existing) byId.set(item.id, item);
  for (const item of incoming) byId.set(item.id, item);
  const time = (item: T) => {
    const parsed = Date.parse(timeOf(item));
    return Number.isFinite(parsed) ? parsed : 0;
  };
  return [...byId.values()].sort((a, b) => time(a) - time(b) || a.id - b.id);
}

const ALERT_STATUS_RANK: Record<AlertRecord["status"], number> = {
  OPEN: 0,
  ACKNOWLEDGED: 1,
  RESOLVED: 2,
};

export function upsertAlert(alerts: AlertRecord[], alert: AlertRecord): AlertRecord[] {
  const existing = alerts.find((a) => a.id === alert.id);
  if (existing) {
    if (existing.status === "RESOLVED") return alerts;
    if (ALERT_STATUS_RANK[alert.status] < ALERT_STATUS_RANK[existing.status]) {
      return alerts;
    }
  }
  return [alert, ...alerts.filter((a) => a.id !== alert.id)];
}

export function updateAlertInList(alerts: AlertRecord[], updated: AlertRecord): AlertRecord[] {
  return alerts.map((a) =>
    a.id === updated.id && a.woundId === updated.woundId && a.status !== "RESOLVED" ? updated : a,
  );
}
