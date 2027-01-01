/** Monitoring session synchronization, patch replacement, and history loading slice. */

import {
  createMonitoringSessionApi,
  fetchActivePatchSessionsApi,
  fetchCareEventsApi,
  fetchSessionReadingsApi,
  fetchWoundSessionsApi,
  isMissingSessionsRoute,
  USE_MOCK_DATA,
} from "@/api/service";
import type { MonitoringSession } from "@/api/types";
import { useAuthStore } from "@/stores/authStore";
import {
  liveViewFor,
  mergeActiveSession,
  mergeServerSessions,
  mergeTelemetry,
} from "@/stores/telemetryReducers";
import type {
  TelemetryGet,
  TelemetryRuntimeContext,
  TelemetrySet,
  TelemetryState,
} from "@/stores/telemetryTypes";

type SessionSlice = Pick<
  TelemetryState,
  | "refreshActiveSessions"
  | "refreshWoundSessions"
  | "loadSessionHistory"
  | "replacePatchSession"
  | "refreshPatchEvents"
>;

export function createSessionSlice(
  set: TelemetrySet,
  get: TelemetryGet,
  ctx: TelemetryRuntimeContext,
): SessionSlice {
  return {
    refreshActiveSessions: async () => {
      if (useAuthStore.getState().user?.role !== "DOCTOR") {
        throw new Error("仅医护人员可管理演示");
      }
      const version = ctx.getLoadVersion();
      const before = get().sessions;
      const { sessions, patches } = await fetchActivePatchSessionsApi();
      if (version !== ctx.getLoadVersion()) return;
      const changed = sessions.filter((s) => !before.some((old) => old.id === s.id));
      set((state) => {
        let next = state;
        for (const session of sessions) {
          const patch = patches.find((p) => p.id === session.patchId);
          if (!patch) throw new Error("未取得当前贴片资料");
          next = { ...next, ...mergeActiveSession(next, session, patch) };
        }
        return next;
      });
      await Promise.all(
        changed.map(async (session) => {
          const events = await fetchCareEventsApi(session.woundId);
          if (events.some((e) => e.woundId !== session.woundId)) {
            throw new Error("护理记录归属不一致");
          }
          if (
            version !== ctx.getLoadVersion() ||
            !get().sessions.some((s) => s.id === session.id && s.status === "ACTIVE")
          ) {
            return;
          }
          set((state) => ({
            careEventsByWound: { ...state.careEventsByWound, [session.woundId]: events },
          }));
        }),
      );
      // Sync the full list (with the server's CLOSED record of the replaced patch) for rotated wounds.
      await Promise.all(changed.map((session) => get().refreshWoundSessions(session.woundId)));
    },

    replacePatchSession: async (woundId, patchId, detail) => {
      const { sessions, patches } = get();
      const old = sessions.find((s) => s.woundId === woundId && s.status === "ACTIVE");
      const patch = patches.find((p) => p.id === patchId && p.status === "UNUSED");
      if (USE_MOCK_DATA || !old || !patch || old.patchId === patchId) {
        throw new Error("请核对当前监测会话与贴片库存");
      }

      const session = await createMonitoringSessionApi({
        woundId,
        deviceId: old.deviceId,
        patchId,
        detail,
      });
      if (
        !session.id ||
        session.id === old.id ||
        session.status !== "ACTIVE" ||
        session.woundId !== woundId ||
        session.deviceId !== old.deviceId ||
        session.patchId !== patchId ||
        session.patchSn !== patch.patchSn
      ) {
        throw new Error("返回的监测会话与所选贴片不一致");
      }

      // The POST has committed. A failed timeline refresh must never repeat the replacement.
      set((state) => mergeActiveSession(state, session, patch));
      await get().refreshPatchEvents(woundId, session.id);
    },

    refreshPatchEvents: async (woundId, sessionId) => {
      const events = await fetchCareEventsApi(woundId);
      if (
        events.some((event) => event.woundId !== woundId) ||
        !events.some((event) => event.sessionId === sessionId && event.eventType === "PATCH_CHANGE")
      ) {
        throw new Error("尚未取得本次更换记录");
      }
      if (!get().sessions.some((s) => s.id === sessionId && s.status === "ACTIVE")) return;
      set((state) => ({
        careEventsByWound: { ...state.careEventsByWound, [woundId]: events },
      }));
    },

    refreshWoundSessions: async (woundId) => {
      if (USE_MOCK_DATA) return;
      const version = ctx.getLoadVersion();
      let listed: MonitoringSession[];
      try {
        listed = await fetchWoundSessionsApi(woundId);
      } catch (error) {
        if (!isMissingSessionsRoute(error)) throw error;
        if (version === ctx.getLoadVersion()) set({ sessionHistoryAvailable: false });
        return;
      }
      if (version !== ctx.getLoadVersion()) return;
      if (listed.some((s) => s.woundId !== woundId)) throw new Error("会话与创面归属不一致");
      set((state) => {
        if (!state.wounds.some((w) => w.id === woundId)) return state;
        const sessions = mergeServerSessions(state.sessions, listed);
        return {
          ...state,
          sessions,
          sessionHistoryAvailable: true,
          ...liveViewFor(state, woundId, sessions),
          liveTick: state.liveTick + 1,
        };
      });
    },

    loadSessionHistory: async (woundId, sessionId, force = false) => {
      const version = ctx.getLoadVersion();
      if (!get().sessions.some((s) => s.id === sessionId && s.woundId === woundId)) return;
      if (USE_MOCK_DATA) {
        set((state) => ({
          historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "ready" },
        }));
        return;
      }
      const status = get().historyStatusBySession[sessionId];
      if (!force && (status === "ready" || status === "loading")) return;
      const key = `${version}:${woundId}:${sessionId}`;
      const pending = ctx.historyLoads.get(key);
      if (pending) return pending;

      set((state) => ({
        historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "loading" },
      }));
      const task = (async () => {
        try {
          const { readings, kinetics } = await fetchSessionReadingsApi(woundId, sessionId);
          if (version !== ctx.getLoadVersion()) return;
          set((state) => {
            const nextReadings = mergeTelemetry(
              state.readingsBySession[sessionId] ?? [],
              readings,
              (r) => r.recordedAt,
            );
            const nextKinetics = mergeTelemetry(
              state.kineticsBySession[sessionId] ?? [],
              kinetics,
              (k) => k.assessedAt,
            );
            const isActive = state.sessions.some(
              (s) => s.id === sessionId && s.woundId === woundId && s.status === "ACTIVE",
            );
            return {
              readingsBySession: { ...state.readingsBySession, [sessionId]: nextReadings },
              kineticsBySession: { ...state.kineticsBySession, [sessionId]: nextKinetics },
              ...(isActive
                ? {
                    readingsByWound: { ...state.readingsByWound, [woundId]: nextReadings },
                    kineticsByWound: { ...state.kineticsByWound, [woundId]: nextKinetics },
                  }
                : {}),
              historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "ready" },
            };
          });
        } catch {
          if (version !== ctx.getLoadVersion()) return;
          set((state) => ({
            historyStatusBySession: { ...state.historyStatusBySession, [sessionId]: "error" },
          }));
        } finally {
          ctx.historyLoads.delete(key);
        }
      })();
      ctx.historyLoads.set(key, task);
      return task;
    },
  };
}
