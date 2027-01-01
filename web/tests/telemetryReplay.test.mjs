import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcRoot = path.resolve(__dirname, "../src");

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      const target = path.join(srcRoot, specifier.slice(2));
      for (const candidate of [target, `${target}.ts`, `${target}.tsx`, path.join(target, "index.ts")]) {
        if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
          return { shortCircuit: true, url: pathToFileURL(candidate).href };
        }
      }
    }
    if (
      (specifier.startsWith("./") || specifier.startsWith("../")) &&
      context.parentURL?.startsWith("file:")
    ) {
      const parentDir = path.dirname(fileURLToPath(context.parentURL));
      const target = path.resolve(parentDir, specifier);
      if (!fs.existsSync(target) || fs.statSync(target).isDirectory()) {
        for (const candidate of [`${target}.ts`, `${target}.tsx`, path.join(target, "index.ts")]) {
          if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
            return { shortCircuit: true, url: pathToFileURL(candidate).href };
          }
        }
      }
    }
    return nextResolve(specifier, context);
  },
});

const {
  appendReading,
  computeRemainingCountdownSeconds,
  mergeActiveSession,
  mergeServerSessions,
  mergeTelemetry,
  updateAlertInList,
  upsertAlert,
} = await import("../src/stores/telemetryReducers.ts");
const { decodeTelemetryWsMessage } = await import("../src/stores/telemetryWs.ts");

function makeBaseState() {
  return {
    wsConnected: true,
    hydrated: true,
    hydrating: false,
    hydrateError: null,
    autoStreamEnabled: false,
    streamDevices: [],
    streamBusy: false,
    pendingAlerts: {},
    patients: [{ id: 1, name: "张明", patientCode: "P001" }],
    wounds: [{ id: 10, patientId: 1, woundCode: "W010", woundSite: "左足底", currentStage: "INFLAMMATION" }],
    devices: [{ id: 100, deviceUid: "DEV-100", isOnline: true }],
    patches: [{ id: 200, patchSn: "SN-200", status: "IN_USE", shelfLifeHours: 72 }],
    sessions: [
      {
        id: 1000,
        woundId: 10,
        deviceId: 100,
        patchId: 200,
        patchSn: "SN-200",
        status: "ACTIVE",
        startedAt: "2026-12-20T08:00:00Z",
        endedAt: null,
        endReason: null,
        serverTime: "2026-12-20T09:00:00Z",
        remainingSeconds: 255600,
        effectiveUsedSeconds: 3600,
        syncedAtMs: 1_700_000_000_000,
        shelfLifeHours: 72,
      },
    ],
    readingsByWound: { 10: [] },
    kineticsByWound: { 10: [] },
    readingsBySession: { 1000: [] },
    kineticsBySession: { 1000: [] },
    historyStatusBySession: {},
    sessionHistoryAvailable: true,
    measurementsByWound: {},
    careEventsByWound: {},
    aiReportsByWound: {},
    alerts: [],
    hexLogs: [],
    liveTick: 0,
  };
}

function makeReading(id, sessionId, recordedAt, overrides = {}) {
  return {
    id,
    sessionId,
    seqNo: id,
    recordedAt,
    phValue: 7.1,
    rosUmol: 45,
    glucoseMmol: 6.5,
    tempC: 36.8,
    humidityPct: 60,
    conductivityMs: 4.5,
    rawHexFrame: `AA55${id}`,
    dataSource: "HARDWARE_WIFI",
    qualityStatus: "VALID",
    metricQuality: {
      ph: "VALID",
      ros: "VALID",
      glucose: "VALID",
      temp: "VALID",
      humidity: "VALID",
      conductivity: "VALID",
    },
    qualityFlags: [],
    ...overrides,
  };
}

function makeKinetics(id, readingId, sessionId, woundStage, assessedAt) {
  return {
    id,
    readingId,
    sessionId,
    woundStage,
    riskScore: 42,
    lacsReleaseRatePct: 35,
    zfmsPodActivity: 50,
    zfmsSodActivity: 50,
    modelVersion: "v2.4",
    assessedAt,
  };
}

test("mergeTelemetry produces identical deduplicated chronological list regardless of HTTP/WS arrival order", () => {
  const r1 = makeReading(1, 1000, "2026-12-20T09:00:00Z");
  const r2 = makeReading(2, 1000, "2026-12-20T09:05:00Z");
  const r3 = makeReading(3, 1000, "2026-12-20T09:10:00Z");

  // Order A: HTTP snapshot [r1, r2] then WS [r2, r3]
  const orderA = mergeTelemetry(mergeTelemetry([], [r1, r2], (r) => r.recordedAt), [r2, r3], (r) => r.recordedAt);
  // Order B: WS [r3] first, then delayed HTTP snapshot [r2, r1], then duplicate [r3]
  const orderB = mergeTelemetry(
    mergeTelemetry([r3], [r2, r1], (r) => r.recordedAt),
    [r3],
    (r) => r.recordedAt,
  );

  assert.deepEqual(
    orderA.map((r) => r.id),
    [1, 2, 3],
  );
  assert.deepEqual(orderA, orderB);
});

test("appendReading deduplicates frames, isolates late closed-session frames from live view, and enforces provenance for woundStage", () => {
  let state = makeBaseState();
  const r1 = makeReading(1, 1000, "2026-12-20T09:01:00Z", { dataSource: "HARDWARE_WIFI" });
  const k1 = makeKinetics(11, 1, 1000, "PROLIFERATION", "2026-12-20T09:01:00Z");
  state = { ...state, ...appendReading(state, 10, { reading: r1, kinetics: k1 }, "DEV-100") };

  // Duplicate delivery must be a no-op
  const tickBeforeDup = state.liveTick;
  state = { ...state, ...appendReading(state, 10, { reading: r1, kinetics: k1 }, "DEV-100") };
  assert.equal(state.liveTick, tickBeforeDup);
  assert.equal(state.readingsByWound[10].length, 1);
  assert.equal(state.wounds[0].currentStage, "PROLIFERATION");

  // Simulated frame arriving after real hardware reading must NOT overwrite authoritative woundStage
  const simR = makeReading(2, 1000, "2026-12-20T09:02:00Z", { dataSource: "SIMULATOR" });
  const simK = makeKinetics(12, 2, 1000, "INFECTION", "2026-12-20T09:02:00Z");
  state = { ...state, ...appendReading(state, 10, { reading: simR, kinetics: simK }, "DEV-100") };
  assert.equal(state.wounds[0].currentStage, "PROLIFERATION");

  // Rotate to new patch session 1001
  const newSession = {
    ...state.sessions[0],
    id: 1001,
    patchId: 201,
    patchSn: "SN-201",
    startedAt: "2026-12-20T09:10:00Z",
    serverTime: "2026-12-20T09:10:00Z",
  };
  const newPatch = { id: 201, patchSn: "SN-201", status: "IN_USE", shelfLifeHours: 72 };
  state = { ...state, ...mergeActiveSession(state, newSession, newPatch) };
  assert.deepEqual(state.readingsByWound[10], [], "new patch starts with empty live view");

  // Late frame from closed session 1000 must stay in session 1000 cache and NEVER pollute live view
  const lateR = makeReading(3, 1000, "2026-12-20T09:09:00Z");
  const lateK = makeKinetics(13, 3, 1000, "INFECTION", "2026-12-20T09:09:00Z");
  state = { ...state, ...appendReading(state, 10, { reading: lateR, kinetics: lateK }, "DEV-100") };
  assert.deepEqual(state.readingsByWound[10], []);
  assert.equal(state.readingsBySession[1000].some((r) => r.id === 3), true);
  assert.equal(state.wounds[0].currentStage, "PROLIFERATION");
});

test("mergeActiveSession & mergeServerSessions prevent countdown rollback, duplicate timer reset, and closed-session revival", () => {
  let state = makeBaseState();
  const initialSyncedAt = state.sessions[0].syncedAtMs;

  // Duplicate delivery with newer syncedAtMs but identical snapshot must preserve original syncedAtMs
  const duplicateSnapshot = { ...state.sessions[0], syncedAtMs: initialSyncedAt + 60_000 };
  state = { ...state, ...mergeActiveSession(state, duplicateSnapshot, state.patches[0]) };
  assert.equal(state.sessions[0].syncedAtMs, initialSyncedAt);
  assert.equal(
    computeRemainingCountdownSeconds(state.sessions[0], initialSyncedAt + 60_000),
    255600 - 60,
  );

  // Out-of-order older serverTime must be ignored (no countdown rollback)
  const olderSnapshot = {
    ...state.sessions[0],
    serverTime: "2026-12-20T08:30:00Z",
    remainingSeconds: 257400,
  };
  const beforeOlder = state.sessions[0];
  state = { ...state, ...mergeActiveSession(state, olderSnapshot, state.patches[0]) };
  assert.equal(state.sessions[0].remainingSeconds, beforeOlder.remainingSeconds);

  // Rotate to session 1001, then replay session 1000 via both mergeActiveSession and mergeServerSessions
  const rotated = {
    ...state.sessions[0],
    id: 1001,
    patchId: 201,
    patchSn: "SN-201",
    startedAt: "2026-12-20T10:00:00Z",
    serverTime: "2026-12-20T10:00:00Z",
    remainingSeconds: 259200,
  };
  state = {
    ...state,
    ...mergeActiveSession(state, rotated, { id: 201, patchSn: "SN-201", status: "IN_USE", shelfLifeHours: 72 }),
  };

  // Replaying closed session 1000 cannot reopen it
  const staleActive1000 = { ...olderSnapshot, id: 1000, status: "ACTIVE" };
  const mergedSessions = mergeServerSessions(state.sessions, [staleActive1000]);
  const s1000 = mergedSessions.find((s) => s.id === 1000);
  const s1001 = mergedSessions.find((s) => s.id === 1001);
  assert.equal(s1000.status, "CLOSED");
  assert.equal(s1001.status, "ACTIVE");
});

test("SOS duplicate delivery deduplicates and RESOLVED alerts are never reopened", () => {
  const openSos = { id: 50, woundId: 10, sessionId: 1000, status: "OPEN", title: "SOS" };
  let alerts = upsertAlert([], openSos);
  alerts = upsertAlert(alerts, openSos);
  assert.equal(alerts.length, 1);

  // Acknowledged alert must not regress to OPEN when a delayed raw SOS arrives
  alerts = updateAlertInList(alerts, { ...openSos, status: "ACKNOWLEDGED" });
  alerts = upsertAlert(alerts, openSos);
  assert.equal(alerts[0].status, "ACKNOWLEDGED");

  const resolvedSos = { ...openSos, status: "RESOLVED" };
  alerts = updateAlertInList(alerts, resolvedSos);
  assert.equal(alerts[0].status, "RESOLVED");

  // Delayed ACKNOWLEDGED update or delayed raw OPEN SOS must never reopen a RESOLVED alert
  alerts = updateAlertInList(alerts, { ...openSos, status: "ACKNOWLEDGED" });
  assert.equal(alerts[0].status, "RESOLVED");
  alerts = upsertAlert(alerts, openSos);
  assert.equal(alerts[0].status, "RESOLVED");
  assert.equal(alerts.length, 1);
});

test("decodeTelemetryWsMessage safely rejects malformed frames and parses valid envelopes", () => {
  assert.equal(decodeTelemetryWsMessage("not-json"), null);
  assert.equal(decodeTelemetryWsMessage(JSON.stringify({ event: "telemetry" })), null);
  assert.equal(decodeTelemetryWsMessage(JSON.stringify({ data: {} })), null);

  const decoded = decodeTelemetryWsMessage(
    JSON.stringify({ event: "telemetry", wound_id: 10, patient_id: 1, data: { id: 99 } }),
  );
  assert.deepEqual(decoded, {
    event: "telemetry",
    woundId: 10,
    patientId: 1,
    data: { id: 99 },
  });
});
