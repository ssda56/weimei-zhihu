/**
 * WebSocket connection manager, frame decoder, and store event dispatcher.
 * Keeps stale/closed sockets from ever mutating state of a new session or account.
 */

import { mapAlert, mapCareEvent, mapPatch, mapReading, mapSession } from "@/api/mappers";
import type { CareEvent, MonitoringSession, PatchRecord } from "@/api/types";
import {
  appendReading,
  isValidAlertRecord,
  mergeActiveSession,
  updateAlertInList,
  upsertAlert,
} from "@/stores/telemetryReducers";
import type { TelemetryGet, TelemetrySet } from "@/stores/telemetryTypes";

export interface RawWsEnvelope {
  event: string;
  woundId?: number;
  patientId?: number;
  data: Record<string, unknown>;
}

/** Decode a raw WebSocket payload into a typed envelope, or `null` for malformed frames. */
export function decodeTelemetryWsMessage(raw: unknown): RawWsEnvelope | null {
  try {
    const msg = JSON.parse(String(raw)) as {
      event?: unknown;
      wound_id?: unknown;
      patient_id?: unknown;
      data?: unknown;
    };
    if (typeof msg.event !== "string" || !msg.event || !msg.data || typeof msg.data !== "object") {
      return null;
    }
    return {
      event: msg.event,
      woundId: typeof msg.wound_id === "number" ? msg.wound_id : undefined,
      patientId: typeof msg.patient_id === "number" ? msg.patient_id : undefined,
      data: msg.data as Record<string, unknown>,
    };
  } catch {
    return null;
  }
}

function resolveIncomingPatch(
  rawPatch: Record<string, unknown>,
  session: MonitoringSession,
  knownPatches: PatchRecord[],
): PatchRecord | null {
  if (rawPatch.id !== session.patchId || typeof rawPatch.patch_sn !== "string" || !rawPatch.patch_sn) {
    return null;
  }
  if (rawPatch.batch_no) return mapPatch(rawPatch);
  const known = knownPatches.find((p) => p.id === session.patchId);
  return {
    ...known,
    id: session.patchId,
    patchSn: rawPatch.patch_sn,
    status: "IN_USE",
    shelfLifeHours: session.shelfLifeHours ?? known?.shelfLifeHours ?? 72,
    expiresAt: known?.expiresAt ?? null,
  };
}

function applySessionUpdatedEvent(
  envelope: RawWsEnvelope,
  get: TelemetryGet,
  set: TelemetrySet,
): void {
  if (!envelope.woundId) return;
  const wound = get().wounds.find((w) => w.id === envelope.woundId);
  if (!wound || (envelope.patientId != null && wound.patientId !== envelope.patientId)) return;

  const session = mapSession(envelope.data.session as Record<string, unknown>);
  if (session.woundId !== wound.id) return;
  const patch = resolveIncomingPatch(
    envelope.data.patch as Record<string, unknown>,
    session,
    get().patches,
  );
  if (!patch) return;

  const event: CareEvent | undefined = envelope.data.care_event
    ? mapCareEvent({
        wound_id: wound.id,
        session_id: session.id,
        operator_name: session.isSimulated ? "演示系统" : "医护人员",
        ...(envelope.data.care_event as Record<string, unknown>),
      })
    : undefined;

  set((state) => mergeActiveSession(state, session, patch, event));
  // The frame carries only the new session; pull the list so the closed one gets its server record.
  void get().refreshWoundSessions(wound.id).catch(() => undefined);
}

function applyTelemetryEvent(envelope: RawWsEnvelope, set: TelemetrySet): void {
  if (!envelope.woundId) return;
  const wid = Number(envelope.woundId);
  const rawReading = (envelope.data.reading as Record<string, unknown> | undefined) ?? envelope.data;
  const mapped = mapReading({
    ...rawReading,
    kinetics: envelope.data.kinetics ?? rawReading.kinetics,
  });
  const deviceUid = String(envelope.data.device_uid ?? "设备编号未提供");
  set((state) => appendReading(state, wid, mapped, deviceUid));
}

function applyAlertEvent(envelope: RawWsEnvelope, get: TelemetryGet, set: TelemetrySet): void {
  const alert = mapAlert({
    ...envelope.data,
    wound_id: envelope.data.wound_id ?? envelope.woundId,
    patient_id: envelope.data.patient_id ?? envelope.patientId,
  });
  // Never insert a phantom id=0 alert that cannot be acknowledged.
  if (!isValidAlertRecord(alert) || (envelope.woundId != null && alert.woundId !== envelope.woundId)) {
    return;
  }
  const knownWound = get().wounds.find((wound) => wound.id === alert.woundId);
  if (envelope.patientId != null && knownWound && knownWound.patientId !== envelope.patientId) {
    return;
  }
  const knownPatient = knownWound
    ? get().patients.find((patient) => patient.id === knownWound.patientId)
    : undefined;
  if (knownWound && knownPatient) {
    alert.patientName ||= knownPatient.name;
    alert.patientCode ||= knownPatient.patientCode;
    alert.woundSite ||= knownWound.woundSite;
  }
  set((state) => ({
    alerts: upsertAlert(state.alerts, alert),
    liveTick: state.liveTick + 1,
  }));
}

function applyAlertUpdatedEvent(
  envelope: RawWsEnvelope,
  get: TelemetryGet,
  set: TelemetrySet,
): void {
  const updated = mapAlert(envelope.data);
  if (!isValidAlertRecord(updated)) return;
  // The broker can echo our own update before the PATCH response arrives.
  if (get().pendingAlerts[updated.id] === updated.status) return;
  set((state) => ({
    alerts: updateAlertInList(state.alerts, updated),
    liveTick: state.liveTick + 1,
  }));
}

export function applyDecodedWsEvent(
  envelope: RawWsEnvelope,
  get: TelemetryGet,
  set: TelemetrySet,
): void {
  if (envelope.event === "session_updated") {
    applySessionUpdatedEvent(envelope, get, set);
  } else if (envelope.event === "telemetry") {
    applyTelemetryEvent(envelope, set);
  } else if (envelope.event === "alert" || envelope.event === "sos") {
    applyAlertEvent(envelope, get, set);
  } else if (envelope.event === "alert_updated") {
    applyAlertUpdatedEvent(envelope, get, set);
  }
}

export interface TelemetryWsController {
  connect: (token: string, get: TelemetryGet, set: TelemetrySet) => void;
  disconnect: (set: TelemetrySet) => void;
}

export function createTelemetryWsController(): TelemetryWsController {
  let activeWs: WebSocket | null = null;
  let wsPingTimer: number | null = null;

  const clearPingTimer = () => {
    if (wsPingTimer !== null) {
      window.clearInterval(wsPingTimer);
      wsPingTimer = null;
    }
  };

  const disconnect = (set: TelemetrySet) => {
    clearPingTimer();
    if (activeWs) {
      activeWs.close();
      activeWs = null;
    }
    set({ wsConnected: false });
  };

  const connect = (token: string, get: TelemetryGet, set: TelemetrySet) => {
    disconnect(set);
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/api/v1/ws/telemetry?token=${encodeURIComponent(token)}`;
    try {
      const ws = new WebSocket(url);
      activeWs = ws;
      ws.onopen = () => {
        if (activeWs !== ws) return;
        set({ wsConnected: true });
        wsPingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send("ping");
        }, 25000);
      };
      ws.onclose = () => {
        if (activeWs !== ws) return;
        set({ wsConnected: false });
        clearPingTimer();
      };
      ws.onerror = () => {
        if (activeWs === ws) set({ wsConnected: false });
      };
      ws.onmessage = (evt) => {
        if (activeWs !== ws || !get().hydrated) return;
        const envelope = decodeTelemetryWsMessage(evt.data);
        if (!envelope) return;
        try {
          applyDecodedWsEvent(envelope, get, set);
        } catch {
          // ignore malformed frames
        }
      };
    } catch {
      set({ wsConnected: false });
    }
  };

  return { connect, disconnect };
}
