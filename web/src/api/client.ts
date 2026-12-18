/** Typed HTTP client wrapper for `/api/v1` endpoints. */

import { useAuthStore } from "@/stores/authStore";

const API_BASE = "/api/v1";

export async function apiFetch<T>(
  path: string,
  options: RequestInit & { token?: string | null } = {},
): Promise<T> {
  const account = useAuthStore.getState();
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
  if (options.token && account !== useAuthStore.getState()) {
    throw new Error("登录账号已变更，请重新加载。");
  }
  return result;
}
