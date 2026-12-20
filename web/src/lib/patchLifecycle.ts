import { useEffect, useState } from "react";
import type { PatchLifecycleStatus, PatchSnapshot } from "@/api/types";

const listeners = new Set<(now: number) => void>();
let timer: number | undefined;

export function useClockTick() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    listeners.add(setNow);
    timer ??= window.setInterval(() => {
      const time = Date.now();
      listeners.forEach((notify) => notify(time));
    }, 30_000);
    return () => {
      listeners.delete(setNow);
      if (!listeners.size) {
        window.clearInterval(timer);
        timer = undefined;
      }
    };
  }, []);
  return now;
}

// The API stores offset-free clinical timestamps in UTC+08:00.
export function clinicalTime(value: string) {
  const iso = value.replace(" ", "T");
  return Date.parse(/(Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : iso + "+08:00");
}

export function formatRemaining(seconds: number) {
  if (seconds <= 0) return "0h";
  if (seconds < 3600) return Math.ceil(seconds / 60) + " 分钟";
  const hours = Math.floor(seconds / 3600);
  if (hours >= 6) return hours === 24 && seconds > 86400 ? "24h+" : hours + "h";
  return hours + "h " + (Math.floor(seconds / 60) % 60) + "m";
}

export function patchLifecycle(snapshot: PatchSnapshot, now = Date.now(), shelfLifeHours = 72) {
  const hours = snapshot.shelfLifeHours ?? shelfLifeHours;
  const limit = hours * 3600;
  const elapsed = Math.max(0, Math.floor((now - (snapshot.syncedAtMs ?? now)) / 1000));
  const base = snapshot.serverTime
    ? clinicalTime(snapshot.serverTime)
    : (snapshot.syncedAtMs ?? now);
  const initialUsed =
    snapshot.effectiveUsedSeconds ??
    (snapshot.remainingSeconds != null
      ? limit - snapshot.remainingSeconds
      : Math.floor((base - clinicalTime(snapshot.startedAt)) / 1000));
  const used = Math.max(0, initialUsed + elapsed);
  const remaining =
    snapshot.patchLifecycleStatus === "EXPIRED"
      ? 0
      : Math.max(0, Math.min(limit, (snapshot.remainingSeconds ?? limit - initialUsed) - elapsed));
  if (!Number.isFinite(remaining) || !Number.isFinite(used) || limit <= 0) return null;
  const status: PatchLifecycleStatus =
    remaining === 0
      ? "EXPIRED"
      : remaining < 21600
        ? "CRITICAL"
        : remaining <= 86400
          ? "EXPIRING_SOON"
          : "NORMAL";
  return {
    status,
    remaining,
    hours,
    remainingText: formatRemaining(remaining),
    usedText: Math.floor(used / 3600) + "h " + (Math.floor(used / 60) % 60) + "m",
    percent: 100 * (1 - remaining / limit),
  };
}
