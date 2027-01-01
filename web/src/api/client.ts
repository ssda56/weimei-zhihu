/** Typed HTTP, upload, and SSE transport layer for `/api/v1` endpoints. */

import { getAuthAdapter } from "@/api/authAdapter";
import type { UserRole } from "@/types";

const API_BASE = "/api/v1";

/**
 * Global toggle: `false` routes all auth, telemetry, RAG & AI traffic to live FastAPI backend.
 */
export const USE_MOCK_DATA = false;

export const AUTH_SESSION_CHANGED_MESSAGE = "登录账号已变更，请重新加载。";

export class AuthSessionChangedError extends Error {
  readonly authSessionChanged = true;
  constructor() {
    super(AUTH_SESSION_CHANGED_MESSAGE);
    this.name = "AuthSessionChangedError";
  }
}

export function isAuthSessionChangedError(error: unknown): boolean {
  return (
    error instanceof AuthSessionChangedError ||
    (error instanceof Error && error.message === AUTH_SESSION_CHANGED_MESSAGE)
  );
}

export function parseApiErrorStatus(error: unknown): string | undefined {
  const message = error instanceof Error ? error.message : String(error);
  return message.match(/^API (\d+):/)?.[1];
}

export function currentToken(): string | null {
  return getAuthAdapter().getToken();
}

export function currentRole(): UserRole | null {
  return getAuthAdapter().getRole();
}

export interface AuthSessionGuard {
  assertActive: () => void;
}

/**
 * Snapshot the active auth session for an authenticated request or stream.
 * `assertActive()` throws `AuthSessionChangedError` if the user has logged out,
 * switched accounts, or re-logged in since the snapshot was captured.
 */
export function captureAuthSession(token: string | null | undefined): AuthSessionGuard {
  const sessionId = getAuthAdapter().getSessionId();
  return {
    assertActive() {
      if (token && !Object.is(sessionId, getAuthAdapter().getSessionId())) {
        throw new AuthSessionChangedError();
      }
    },
  };
}

/** Standard JSON / HTTP transport wrapper for `/api/v1` endpoints. */
export async function apiFetch<T>(
  path: string,
  options: RequestInit & { token?: string | null } = {},
): Promise<T> {
  const session = captureAuthSession(options.token);
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (options.token) {
    headers.set("Authorization", `Bearer ${options.token}`);
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`API ${response.status}: ${detail}`);
  }
  const result = (await response.json()) as T;
  session.assertActive();
  return result;
}

/** Multipart/FormData file upload transport (leaves Content-Type boundary to fetch). */
export async function apiUpload<T>(
  path: string,
  formData: FormData,
  options: {
    method?: "POST" | "PUT";
    token?: string | null;
    signal?: AbortSignal;
    headers?: HeadersInit;
  } = {},
): Promise<T> {
  const token = options.token === undefined ? currentToken() : options.token;
  return apiFetch<T>(path, {
    method: options.method ?? "POST",
    body: formData,
    token,
    signal: options.signal,
    headers: options.headers,
  });
}

export interface SseEventMessage {
  event: string;
  data: Record<string, unknown>;
}

export interface SseStreamOptions {
  body: unknown;
  token?: string | null;
  signal?: AbortSignal;
  interruptedMessage: string;
  onHttpError?: (status: number) => Error;
  onEvent: (message: SseEventMessage) => boolean | void;
  onError?: (error: Error) => void;
}

function parseSseBlock(block: string): SseEventMessage | null {
  let event = "message";
  const dataLines: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith("event:")) {
      event = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trim());
    }
  }
  if (dataLines.length === 0) return null;
  return { event, data: JSON.parse(dataLines.join("\n")) as Record<string, unknown> };
}

/** Server-Sent Events (SSE) transport with auth-session guards and clean reader teardown. */
export async function apiStreamSse(path: string, options: SseStreamOptions): Promise<void> {
  const token = options.token === undefined ? currentToken() : options.token;
  const session = captureAuthSession(token);
  const resp = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(options.body),
    signal: options.signal,
  });
  session.assertActive();
  if (!resp.ok || !resp.body) {
    throw options.onHttpError
      ? options.onHttpError(resp.status)
      : new Error(`SSE 请求失败 (${resp.status})`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let terminal = false;

  const fail = (error: Error) => {
    terminal = true;
    if (!options.onError) throw error;
    options.onError(error);
  };

  const dispatchBlock = (block: string) => {
    session.assertActive();
    if (terminal) return;
    const parsed = parseSseBlock(block);
    if (!parsed) return;
    try {
      if (options.onEvent(parsed) === true) {
        terminal = true;
      }
    } catch (error) {
      terminal = true;
      throw error;
    }
  };

  try {
    while (!terminal) {
      const { value, done } = await reader.read();
      session.assertActive();
      if (done) {
        buffer += decoder.decode();
        if (buffer.trim()) dispatchBlock(buffer);
        if (!terminal) fail(new Error(options.interruptedMessage));
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? "";
      for (const part of parts) {
        if (part.trim()) dispatchBlock(part);
      }
    }
  } catch (error) {
    if (terminal || options.signal?.aborted || isAuthSessionChangedError(error)) throw error;
    fail(new Error(options.interruptedMessage));
  } finally {
    void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
