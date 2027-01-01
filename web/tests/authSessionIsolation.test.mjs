import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import path from "node:path";
import { afterEach, beforeEach, test } from "node:test";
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

const { configureAuthAdapter, resetAuthAdapter } = await import("../src/api/authAdapter.ts");
const {
  AUTH_SESSION_CHANGED_MESSAGE,
  apiFetch,
  isAuthSessionChangedError,
} = await import("../src/api/client.ts");
const {
  AiSessionMismatchError,
  fetchDemoPatchLifecycleApi,
  streamAiAnalysis,
  subscribeToRagImports,
  uploadBatchChunkApi,
  uploadBatchFiles,
  uploadKnowledgeDocApi,
} = await import("../src/api/service.ts");
const { useAuthStore } = await import("../src/stores/authStore.ts");
const { useTelemetryStore } = await import("../src/stores/telemetryStore.ts");

const DOCTOR_USER = {
  userId: 1,
  username: "dr.lin",
  fullName: "林舒言 副主任医师",
  role: "DOCTOR",
  linkedPatientId: null,
};

const PATIENT_USER = {
  userId: 2,
  username: "patient.li",
  fullName: "李婉清",
  role: "PATIENT",
  linkedPatientId: 4,
};

function createDeferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makePatientRow(patientId, name, woundId, sessionId) {
  return {
    id: patientId,
    patient_code: `P-00${patientId}`,
    name,
    age: 56,
    sex: "F",
    primary_diagnosis: "糖尿病足溃疡",
    risk_level: "HIGH",
    wounds: [
      {
        id: woundId,
        patient_id: patientId,
        wound_code: `W-00${woundId}`,
        wound_type: "DIABETIC_FOOT",
        wound_site: "左足底",
        baseline_area_cm2: 10.5,
        current_stage: "INFLAMMATORY",
        status: "ACTIVE",
        active_session: {
          id: sessionId,
          wound_id: woundId,
          device_id: 100 + woundId,
          patch_id: 200 + woundId,
          status: "ACTIVE",
          started_at: "2026-12-20T08:00:00Z",
          ended_at: null,
          end_reason: null,
          patch_sn: `SN-${sessionId}`,
          is_simulated: false,
          server_time: "2026-12-20T09:00:00Z",
        },
      },
    ],
  };
}

function makeReadingPayload(id, woundId, sessionId, phValue) {
  return {
    id,
    wound_id: woundId,
    session_id: sessionId,
    seq_no: id,
    recorded_at: "2026-12-20T09:05:00Z",
    quality_status: "VALID",
    is_simulated: false,
    ph_value: phValue,
    ros_umol: 22.4,
    glucose_mmol: 7.2,
    temp_c: 36.8,
    humidity_pct: 61.0,
    conductivity_ms: 4.5,
    raw_hex_frame: "AA550102",
  };
}

function makeAlertPayload(id, woundId, sessionId, title) {
  return {
    id,
    wound_id: woundId,
    session_id: sessionId,
    patient_id: woundId,
    severity: "HIGH",
    status: "OPEN",
    alert_type: "SOS",
    title,
    message: title,
    created_at: "2026-12-20T09:10:00Z",
  };
}

class FakeWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.OPEN;
    this.closed = false;
    this.sent = [];
    this.onopen = null;
    this.onclose = null;
    this.onerror = null;
    this.onmessage = null;
    FakeWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(data);
  }

  close() {
    this.closed = true;
    this.readyState = FakeWebSocket.CLOSED;
  }

  triggerOpen() {
    this.onopen?.();
  }

  triggerMessage(payload) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

const originalFetch = globalThis.fetch;
const originalWebSocket = globalThis.WebSocket;
const originalWindow = globalThis.window;

function wireStoreAuthAdapter() {
  configureAuthAdapter({
    getToken: () => useAuthStore.getState().token,
    getRole: () => useAuthStore.getState().user?.role ?? null,
    getSessionId: () => useAuthStore.getState(),
  });
}

beforeEach(() => {
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  globalThis.window = {
    location: { protocol: "http:", host: "localhost:5173" },
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  };
  useAuthStore.getState().logout();
  useTelemetryStore.getState().resetClinicalData();
  wireStoreAuthAdapter();
});

afterEach(() => {
  useTelemetryStore.getState().disconnectWebSocket();
  useAuthStore.getState().logout();
  resetAuthAdapter();
  globalThis.fetch = originalFetch;
  globalThis.WebSocket = originalWebSocket;
  globalThis.window = originalWindow;
});

test("static guard: api/client.ts and api/service.ts have no runtime Zustand store import", () => {
  const clientSrc = fs.readFileSync(path.join(srcRoot, "api/client.ts"), "utf8");
  const serviceSrc = fs.readFileSync(path.join(srcRoot, "api/service.ts"), "utf8");
  assert.doesNotMatch(clientSrc, /useAuthStore|stores\/authStore/);
  assert.doesNotMatch(serviceSrc, /\buseAuthStore\b/);
});

test("apiFetch rejects stale responses after logout, account switch, and same-account re-login", async () => {
  const scenarios = [
    {
      name: "logout",
      transition: () => useAuthStore.getState().logout(),
    },
    {
      name: "switch account",
      transition: () => useAuthStore.getState().setAuth("tok-patient-1", PATIENT_USER),
    },
    {
      name: "same-account re-login via logout",
      transition: () => {
        useAuthStore.getState().logout();
        useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
      },
    },
    {
      name: "same-account re-login in place with identical token",
      transition: () => {
        useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
      },
    },
  ];

  for (const scenario of scenarios) {
    useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
    const deferred = createDeferred();
    globalThis.fetch = () => deferred.promise;

    const inFlight = apiFetch("/patients", { token: "tok-doctor-1" });
    scenario.transition();
    deferred.resolve(jsonResponse([{ id: 99 }]));

    await assert.rejects(
      inFlight,
      (error) => isAuthSessionChangedError(error) && error.message === AUTH_SESSION_CHANGED_MESSAGE,
      `expected stale response to reject on ${scenario.name}`,
    );
  }
});

test("demoRequest reads role and token from the read-only auth adapter", async () => {
  let fetchCalled = false;
  globalThis.fetch = async () => {
    fetchCalled = true;
    return jsonResponse({});
  };

  useAuthStore.getState().setAuth("tok-patient", PATIENT_USER);
  await assert.rejects(() => fetchDemoPatchLifecycleApi(), /仅医护账号可管理演示数据/);
  assert.equal(fetchCalled, false);

  let seenAuthHeader = null;
  globalThis.fetch = async (_url, init) => {
    seenAuthHeader = new Headers(init?.headers).get("Authorization");
    return jsonResponse({
      global_auto_rotate_enabled: true,
      server_time: "2026-12-20T09:00:00Z",
      items: [],
    });
  };

  useAuthStore.getState().setAuth("tok-doctor", DOCTOR_USER);
  const overview = await fetchDemoPatchLifecycleApi();
  assert.equal(seenAuthHeader, "Bearer tok-doctor");
  assert.equal(overview.globalAutoRotateEnabled, true);
});

test("SSE streamAiAnalysis stops emitting callbacks after logout, switch account, or same-account re-login", async () => {
  const transitions = [
    ["logout", () => useAuthStore.getState().logout()],
    ["switch account", () => useAuthStore.getState().setAuth("tok-patient-2", PATIENT_USER)],
    [
      "same-account re-login",
      () => {
        useAuthStore.getState().logout();
        useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
      },
    ],
  ];

  for (const [label, transition] of transitions) {
    useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
    const encoder = new TextEncoder();
    const secondChunkGate = createDeferred();
    let cancelled = false;

    const stream = new ReadableStream({
      async start(controller) {
        controller.enqueue(
          encoder.encode(
            `event: verified_chunk\ndata: ${JSON.stringify({ accumulated: "首段输出" })}\n\n`,
          ),
        );
        await secondChunkGate.promise;
        controller.enqueue(
          encoder.encode(
            `event: verified_chunk\ndata: ${JSON.stringify({ accumulated: "首段输出+过期内容" })}\n\n`,
          ),
        );
        controller.enqueue(
          encoder.encode(`event: done\ndata: ${JSON.stringify({ total_duration_ms: 12 })}\n\n`),
        );
        controller.close();
      },
      cancel() {
        cancelled = true;
      },
    });

    globalThis.fetch = async () =>
      new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });

    const chunks = [];
    let doneCount = 0;
    let errorCallbackCount = 0;

    const firstChunkReceived = createDeferred();
    const streamPromise = streamAiAnalysis(
      {
        question: "评估当前趋势",
        wound: { id: 10 },
        latestReading: undefined,
        latestKinetics: undefined,
      },
      {
        onStage: () => {},
        onVerification: () => {},
        onChunk: (text) => {
          chunks.push(text);
          firstChunkReceived.resolve();
        },
        onCharts: () => {},
        onCitations: () => {},
        onDone: () => {
          doneCount += 1;
        },
        onError: () => {
          errorCallbackCount += 1;
        },
      },
    );

    await firstChunkReceived.promise;
    transition();
    secondChunkGate.resolve();

    await assert.rejects(
      streamPromise,
      (error) => isAuthSessionChangedError(error),
      `expected SSE stream to reject on ${label}`,
    );
    assert.deepEqual(chunks, ["首段输出"], `late SSE chunk must not be emitted on ${label}`);
    assert.equal(doneCount, 0, `onDone must not fire after ${label}`);
    assert.equal(errorCallbackCount, 0, `onError must not mask session change on ${label}`);
    assert.equal(cancelled, true, `stream reader should be cancelled on ${label}`);
  }
});

test("uploadKnowledgeDocApi does not emit import event or return data if session changes mid-upload", async () => {
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  const deferred = createDeferred();
  globalThis.fetch = () => deferred.promise;

  let importEvents = 0;
  const unsubscribe = subscribeToRagImports(() => {
    importEvents += 1;
  });

  try {
    const uploadPromise = uploadKnowledgeDocApi("consensus.md", "CONSENSUS", "LEVEL_1");
    useAuthStore.getState().setAuth("tok-patient-1", PATIENT_USER);
    deferred.resolve(
      jsonResponse({
        doc_id: 77,
        title: "consensus",
        deduplicated: false,
        in_trash: false,
        parent_chunks: 2,
        child_chunks: 4,
      }),
    );

    await assert.rejects(uploadPromise, (error) => isAuthSessionChangedError(error));
    assert.equal(importEvents, 0);
  } finally {
    unsubscribe();
  }
});

test("uploadBatchChunkApi and uploadBatchFiles stop immediately without retrying or finalizing on session change", async () => {
  // 1) Session change while chunk SHA-256 is computing -> aborts before PUT
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  let putCalls = 0;
  globalThis.fetch = () => {
    putCalls += 1;
    return Promise.resolve(jsonResponse({ ok: true }));
  };
  const preHashPromise = uploadBatchChunkApi(
    "sess-0",
    0,
    0,
    new Blob(["hello-pre-hash"]),
    new AbortController().signal,
  );
  useAuthStore.getState().logout();
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  await assert.rejects(preHashPromise, (error) => isAuthSessionChangedError(error));
  assert.equal(putCalls, 0, "chunk upload must not issue PUT if session changed during hashing");

  // 2) Session change while PUT is in flight -> rejects and does not retry
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  putCalls = 0;
  const putStarted = createDeferred();
  const chunkDeferred = createDeferred();
  globalThis.fetch = (_url, init) => {
    if (init?.method === "PUT") {
      putCalls += 1;
      putStarted.resolve();
      return chunkDeferred.promise;
    }
    throw new Error(`unexpected request: ${init?.method}`);
  };

  const controller = new AbortController();
  const chunkPromise = uploadBatchChunkApi(
    "sess-1",
    0,
    0,
    new Blob(["hello-chunk"]),
    controller.signal,
  );
  await putStarted.promise;
  // Same-account re-login mid-upload
  useAuthStore.getState().logout();
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  chunkDeferred.resolve(jsonResponse({ ok: true }));

  await assert.rejects(chunkPromise, (error) => isAuthSessionChangedError(error));
  assert.equal(putCalls, 1, "chunk upload must not retry after auth session change");

  // Multi-chunk batch upload: switch account between chunk 0 and chunk 1
  useAuthStore.getState().setAuth("tok-doctor-2", DOCTOR_USER);
  const requestedPaths = [];
  globalThis.fetch = async (url) => {
    requestedPaths.push(String(url));
    if (String(url).endsWith("/chunks/0")) {
      useAuthStore.getState().setAuth("tok-patient-2", PATIENT_USER);
      return jsonResponse({ ok: true });
    }
    return jsonResponse({ ok: true });
  };

  const file = new File([new Uint8Array(10)], "paper.pdf", { type: "application/pdf" });
  const batchSession = {
    sessionUid: "sess-2",
    chunkSize: 5,
    files: [
      {
        fileIndex: 0,
        filename: "paper.pdf",
        sizeBytes: 10,
        totalChunks: 2,
        receivedChunks: [],
      },
    ],
  };

  await assert.rejects(
    uploadBatchFiles(batchSession, [file], new AbortController().signal, () => {}),
    (error) => isAuthSessionChangedError(error),
  );
  assert.equal(
    requestedPaths.some((p) => p.includes("/chunks/1") || p.includes("/finalize")),
    false,
    "must not upload remaining chunks or finalize after account switch",
  );
});

test("stale hydrateFromBackend responses never write back after logout, switch account, or same-account re-login", async () => {
  function installBootstrapMock(routes) {
    globalThis.fetch = async (url) => {
      const pathStr = String(url);
      const handler = routes[pathStr];
      if (!handler) throw new Error(`Unexpected fetch URL: ${pathStr}`);
      return handler();
    };
  }

  // Case 1: Logout while hydrateFromBackend is in flight
  useAuthStore.getState().setAuth("tok-doctor-a", DOCTOR_USER);
  const patientsDeferred = createDeferred();
  installBootstrapMock({
    "/api/v1/patients": () => patientsDeferred.promise,
    "/api/v1/alerts": async () => jsonResponse([]),
    "/api/v1/devices": async () => jsonResponse([]),
    "/api/v1/patches": async () => jsonResponse([]),
  });

  const hydrateA = useTelemetryStore.getState().hydrateFromBackend("tok-doctor-a", "DOCTOR");
  useAuthStore.getState().logout();
  patientsDeferred.resolve(jsonResponse([makePatientRow(1, "旧医生患者", 11, 101)]));
  await hydrateA;

  assert.equal(useTelemetryStore.getState().hydrated, false);
  assert.equal(useTelemetryStore.getState().patients.length, 0);
  assert.equal(useTelemetryStore.getState().hydrateError, null);

  // Case 2: Switch account while Account A's hydrate is in flight
  useAuthStore.getState().setAuth("tok-doctor-a", DOCTOR_USER);
  const doctorPatientsDeferred = createDeferred();
  globalThis.fetch = async (url, init) => {
    const authHeader = new Headers(init?.headers).get("Authorization");
    const pathStr = String(url);
    if (authHeader === "Bearer tok-doctor-a") {
      if (pathStr === "/api/v1/patients") return doctorPatientsDeferred.promise;
      return jsonResponse([]);
    }
    if (authHeader === "Bearer tok-patient-b") {
      if (pathStr === "/api/v1/patients") {
        return jsonResponse([makePatientRow(4, "李婉清", 40, 401)]);
      }
      return jsonResponse([]);
    }
    throw new Error(`Unexpected auth header: ${authHeader}`);
  };

  const oldHydrate = useTelemetryStore.getState().hydrateFromBackend("tok-doctor-a", "DOCTOR");
  useAuthStore.getState().setAuth("tok-patient-b", PATIENT_USER);
  await useTelemetryStore.getState().hydrateFromBackend("tok-patient-b", "PATIENT");
  doctorPatientsDeferred.resolve(jsonResponse([makePatientRow(1, "旧医生患者", 11, 101)]));
  await oldHydrate;

  assert.equal(useTelemetryStore.getState().hydrated, true);
  assert.deepEqual(
    useTelemetryStore.getState().patients.map((p) => p.name),
    ["李婉清"],
  );

  // Case 3: Same-account re-login while first session's hydrate is in flight
  useAuthStore.getState().setAuth("tok-doctor-same", DOCTOR_USER);
  let doctorCalls = 0;
  const firstLoginDeferred = createDeferred();
  globalThis.fetch = async (url) => {
    const pathStr = String(url);
    if (pathStr === "/api/v1/patients") {
      doctorCalls += 1;
      if (doctorCalls === 1) return firstLoginDeferred.promise;
      return jsonResponse([makePatientRow(2, "新会话患者", 22, 202)]);
    }
    return jsonResponse([]);
  };

  const firstHydrate = useTelemetryStore.getState().hydrateFromBackend("tok-doctor-same", "DOCTOR");
  useAuthStore.getState().logout();
  useAuthStore.getState().setAuth("tok-doctor-same", DOCTOR_USER);
  await useTelemetryStore.getState().hydrateFromBackend("tok-doctor-same", "DOCTOR");
  firstLoginDeferred.resolve(jsonResponse([makePatientRow(1, "旧会话患者", 11, 101)]));
  await firstHydrate;

  assert.deepEqual(
    useTelemetryStore.getState().patients.map((p) => p.name),
    ["新会话患者"],
  );
});

test("stale WebSocket connections cannot write telemetry or alerts after logout, switch account, or same-account re-login", async () => {
  async function hydrateSimple(token, role, patientId, name, woundId, sessionId) {
    globalThis.fetch = async (url) => {
      if (String(url) === "/api/v1/patients") {
        return jsonResponse([makePatientRow(patientId, name, woundId, sessionId)]);
      }
      return jsonResponse([]);
    };
    await useTelemetryStore.getState().hydrateFromBackend(token, role);
  }

  // Case 1: Logout closes old WS and ignores late frames from old WS
  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);
  await hydrateSimple("tok-doctor-1", "DOCTOR", 1, "医生患者A", 11, 101);
  useTelemetryStore.getState().connectWebSocket("tok-doctor-1");
  const ws1 = FakeWebSocket.instances.at(-1);
  ws1.triggerOpen();
  assert.equal(useTelemetryStore.getState().wsConnected, true);

  useAuthStore.getState().logout();
  assert.equal(ws1.closed, true);
  assert.equal(useTelemetryStore.getState().wsConnected, false);

  ws1.triggerMessage({
    event: "telemetry",
    wound_id: 11,
    data: { reading: makeReadingPayload(501, 11, 101, 7.45), device_uid: "DEV-1" },
  });
  ws1.triggerMessage({
    event: "alert",
    wound_id: 11,
    patient_id: 1,
    data: makeAlertPayload(601, 11, 101, "旧连接迟到告警"),
  });
  assert.equal((useTelemetryStore.getState().readingsByWound[11] ?? []).length, 0);
  assert.equal(useTelemetryStore.getState().alerts.length, 0);

  // Case 2: Switch account -> old WS late frames ignored, new WS frames accepted
  useAuthStore.getState().setAuth("tok-doctor-2", DOCTOR_USER);
  await hydrateSimple("tok-doctor-2", "DOCTOR", 1, "医生患者A", 11, 101);
  useTelemetryStore.getState().connectWebSocket("tok-doctor-2");
  const wsDoctor = FakeWebSocket.instances.at(-1);
  wsDoctor.triggerOpen();

  useAuthStore.getState().setAuth("tok-patient-2", PATIENT_USER);
  assert.equal(wsDoctor.closed, true);
  await hydrateSimple("tok-patient-2", "PATIENT", 4, "李婉清", 40, 401);
  useTelemetryStore.getState().connectWebSocket("tok-patient-2");
  const wsPatient = FakeWebSocket.instances.at(-1);
  wsPatient.triggerOpen();

  // Late message from old doctor WS
  wsDoctor.triggerMessage({
    event: "alert",
    wound_id: 11,
    patient_id: 1,
    data: makeAlertPayload(701, 11, 101, "串号旧告警"),
  });
  assert.equal(useTelemetryStore.getState().alerts.length, 0);

  // Valid message from active patient WS
  wsPatient.triggerMessage({
    event: "alert",
    wound_id: 40,
    patient_id: 4,
    data: makeAlertPayload(702, 40, 401, "新账号有效告警"),
  });
  assert.deepEqual(
    useTelemetryStore.getState().alerts.map((a) => a.title),
    ["新账号有效告警"],
  );

  // Case 3: Same-account re-login -> old WS late frames ignored, new WS frames accepted
  useAuthStore.getState().logout();
  assert.equal(wsPatient.closed, true);
  useAuthStore.getState().setAuth("tok-patient-2", PATIENT_USER);
  await hydrateSimple("tok-patient-2", "PATIENT", 4, "李婉清", 40, 401);
  useTelemetryStore.getState().connectWebSocket("tok-patient-2");
  const wsPatientRelogin = FakeWebSocket.instances.at(-1);
  wsPatientRelogin.triggerOpen();

  wsPatient.triggerMessage({
    event: "telemetry",
    wound_id: 40,
    data: { reading: makeReadingPayload(801, 40, 401, 8.1), device_uid: "DEV-OLD" },
  });
  assert.equal((useTelemetryStore.getState().readingsByWound[40] ?? []).length, 0);

  wsPatientRelogin.triggerMessage({
    event: "telemetry",
    wound_id: 40,
    data: { reading: makeReadingPayload(802, 40, 401, 6.9), device_uid: "DEV-NEW" },
  });
  assert.deepEqual(
    (useTelemetryStore.getState().readingsByWound[40] ?? []).map((r) => r.id),
    [802],
  );
});

test("SSE error events preserve AiSessionMismatchError and server error message when onError is omitted", async () => {
  const encoder = new TextEncoder();
  const makeSseResponse = (eventPayload) =>
    new Response(
      new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(`event: error\ndata: ${JSON.stringify(eventPayload)}\n\n`));
          controller.close();
        },
      }),
      { status: 200, headers: { "Content-Type": "text/event-stream" } },
    );

  const baseCallbacks = {
    onStage: () => {},
    onVerification: () => {},
    onChunk: () => {},
    onCharts: () => {},
    onCitations: () => {},
    onDone: () => {},
  };

  useAuthStore.getState().setAuth("tok-doctor-1", DOCTOR_USER);

  // 1) session_mismatch -> throws AiSessionMismatchError (not generic interrupted error)
  globalThis.fetch = async () =>
    makeSseResponse({ code: "session_mismatch", message: "会话不属于当前创面" });
  await assert.rejects(
    streamAiAnalysis(
      { question: "趋势评估", wound: { id: 10 }, latestReading: undefined, latestKinetics: undefined },
      baseCallbacks,
    ),
    (err) => err instanceof AiSessionMismatchError,
  );

  // 2) server persistence error -> preserves original message
  globalThis.fetch = async () =>
    makeSseResponse({ code: "persistence_error", message: "消息落库失败，请稍后重试" });
  await assert.rejects(
    streamAiAnalysis(
      { question: "趋势评估", wound: { id: 10 }, latestReading: undefined, latestKinetics: undefined },
      baseCallbacks,
    ),
    (err) => err instanceof Error && err.message === "消息落库失败，请稍后重试",
  );
});
