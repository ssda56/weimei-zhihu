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
  buildMeasurementChartOption,
  buildPrimaryChartOption,
  canShowAreaForecast,
  formatPatchLabel,
  resolveViewedSession,
  sliceReadingsByWindow,
  sortWoundSessions,
  toggleActiveMetrics,
} = await import("../src/features/monitoring/woundDetailData.ts");

function makeSession(id, woundId, status, patchSn = null) {
  return {
    id,
    woundId,
    deviceId: 10,
    patchId: 20 + id,
    patchSn,
    status,
    startedAt: "2026-12-20T08:00:00Z",
    endedAt: status === "CLOSED" ? "2026-12-20T10:00:00Z" : null,
    cumulativeLacsReleasePct: 31.5,
  };
}

function makeReading(id, overrides = {}) {
  return {
    id,
    woundId: 1,
    sessionId: 100,
    seqNo: id,
    recordedAt: `2026-12-20T09:${String(id % 60).padStart(2, "0")}:00Z`,
    qualityStatus: "VALID",
    qualityFlags: [],
    dataSource: "HARDWARE_WIFI",
    phValue: 7.1,
    rosUmol: 24.5,
    glucoseMmol: 6.8,
    tempC: 36.7,
    humidityPct: 62,
    conductivityMs: 4.2,
    metricQuality: {
      ph: "VALID",
      ros: "VALID",
      glucose: "VALID",
      temp: "VALID",
      humidity: "VALID",
      conductivity: "VALID",
    },
    ...overrides,
  };
}

test("sortWoundSessions orders ACTIVE first then newest CLOSED sessions, isolated by woundId", () => {
  const sessions = [
    makeSession(1, 1, "CLOSED"),
    makeSession(5, 2, "ACTIVE"),
    makeSession(3, 1, "CLOSED"),
    makeSession(2, 1, "ACTIVE"),
  ];
  const sorted = sortWoundSessions(sessions, 1);
  assert.deepEqual(
    sorted.map((s) => s.id),
    [2, 3, 1],
  );
});

test("resolveViewedSession keeps activeSession separate from read-only closed session and handles no-active fallback", () => {
  const withActive = sortWoundSessions(
    [makeSession(1, 1, "CLOSED"), makeSession(2, 1, "ACTIVE")],
    1,
  );
  const viewingClosed = resolveViewedSession(withActive, 1);
  assert.equal(viewingClosed.activeSession?.id, 2);
  assert.equal(viewingClosed.viewedSession?.id, 1);
  assert.equal(viewingClosed.isHistoricalSession, true);

  const withoutActive = sortWoundSessions(
    [makeSession(1, 1, "CLOSED"), makeSession(3, 1, "CLOSED")],
    1,
  );
  const fallback = resolveViewedSession(withoutActive, 999);
  assert.equal(fallback.activeSession, undefined);
  assert.equal(fallback.viewedSession?.id, 3);
  assert.equal(fallback.isHistoricalSession, true);
});

test("formatPatchLabel prefers session patchSn, falls back to patch registry, then placeholder", () => {
  const patches = [{ id: 21, patchSn: "SN-REG-21" }];
  assert.equal(formatPatchLabel(makeSession(1, 1, "ACTIVE", "SN-INLINE"), patches), "SN-INLINE");
  assert.equal(formatPatchLabel(makeSession(1, 1, "ACTIVE", null), patches), "SN-REG-21");
  assert.equal(formatPatchLabel(makeSession(2, 1, "ACTIVE", null), patches), "贴片编号未登记");
});

test("toggleActiveMetrics keeps at least 1 metric and caps at 2 Y-axes", () => {
  assert.deepEqual(toggleActiveMetrics(["ros"], "ros"), ["ros"]);
  assert.deepEqual(toggleActiveMetrics(["ros"], "ph"), ["ros", "ph"]);
  assert.deepEqual(toggleActiveMetrics(["ros", "ph"], "temp"), ["ph", "temp"]);
  assert.deepEqual(toggleActiveMetrics(["ros", "ph"], "ros"), ["ph"]);
});

test("sliceReadingsByWindow respects 6h/24h/72h/all and empty readings", () => {
  const fifty = Array.from({ length: 50 }, (_, idx) => makeReading(idx + 1));
  assert.equal(sliceReadingsByWindow(fifty, "6h").length, 14);
  assert.equal(sliceReadingsByWindow(fifty, "24h").length, 32);
  assert.equal(sliceReadingsByWindow(fifty, "72h").length, 48);
  assert.equal(sliceReadingsByWindow(fifty, "all").length, 50);
  assert.equal(sliceReadingsByWindow([], "24h").length, 0);
});

test("buildPrimaryChartOption enforces connectNulls=false, INVALID->null, single-metric area gradient, and dual Y-axes", () => {
  const readings = [
    makeReading(1, { rosUmol: 20, phValue: 7.0 }),
    makeReading(2, { rosUmol: 99, phValue: 9.0, qualityStatus: "INVALID" }),
    makeReading(3, { rosUmol: 25, phValue: 7.2 }),
  ];

  const dual = buildPrimaryChartOption({
    readings,
    activeMetrics: ["ros", "ph"],
    smoothCurve: false,
  });
  assert.equal(dual.yAxis.length, 2);
  assert.equal(dual.yAxis[0].position, "left");
  assert.equal(dual.yAxis[1].position, "right");
  assert.equal(dual.series[0].connectNulls, false);
  assert.equal(dual.series[0].smooth, false);
  assert.deepEqual(dual.series[0].data, [20, null, 25]);
  assert.deepEqual(dual.series[1].data, [7.0, null, 7.2]);
  assert.equal(dual.series[0].areaStyle, undefined);
  assert.ok(dual.series[0].markLine, "primary metric should render threshold markLines");
  assert.equal(dual.series[1].markLine, undefined, "secondary metric should not duplicate markLines");

  const single = buildPrimaryChartOption({
    readings: [],
    activeMetrics: ["humidity"],
    smoothCurve: true,
  });
  assert.equal(single.yAxis.length, 1);
  assert.equal(single.series[0].smooth, true);
  assert.ok(single.series[0].areaStyle, "single metric should enable subtle area gradient");
  assert.deepEqual(single.series[0].data, []);
});

test("canShowAreaForecast and buildMeasurementChartOption guard against zero-area or insufficient measurements", () => {
  const m1 = { id: 1, measuredAt: "2026-12-10T08:00:00Z", areaCm2: 10.0, granulationPct: 20 };
  const m2 = { id: 2, measuredAt: "2026-12-17T08:00:00Z", areaCm2: 8.0, granulationPct: 45 };
  const mZero = { id: 3, measuredAt: "2026-12-20T08:00:00Z", areaCm2: 0, granulationPct: 100 };

  assert.equal(canShowAreaForecast(true, [m1]), false);
  assert.equal(canShowAreaForecast(false, [m1, m2]), false);
  assert.equal(canShowAreaForecast(true, [m1, mZero]), false);
  assert.equal(canShowAreaForecast(true, [m1, m2]), true);

  const withoutForecast = buildMeasurementChartOption({
    measurements: [m1, mZero],
    hasForecast: false,
    initialAreaCm2: 10.0,
    modelVersion: "v2.4",
  });
  assert.equal(withoutForecast.series.length, 2);
  assert.deepEqual(withoutForecast.xAxis.data, ["2026-12-10", "2026-12-20"]);

  const withForecast = buildMeasurementChartOption({
    measurements: [m1, m2],
    hasForecast: true,
    initialAreaCm2: 10.0,
    modelVersion: "v2.4",
  });
  assert.equal(withForecast.series.length, 3);
  assert.deepEqual(withForecast.xAxis.data, ["2026-12-10", "2026-12-17", "推演 +7d", "推演 +14d"]);
  assert.equal(withForecast.series[2].lineStyle.type, "dashed");
  assert.deepEqual(withForecast.series[2].data, [null, 8.0, 6.08, 4.32]);
});
