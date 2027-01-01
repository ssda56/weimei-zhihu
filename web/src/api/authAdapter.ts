/**
 * Read-only authentication adapter for the API layer.
 *
 * Configured once at the application entry point (`main.tsx`) so `api/`
 * reads token, role, and session identity without importing Zustand stores.
 */

import type { UserRole } from "@/types";

export type AuthRole = UserRole;

export interface ReadOnlyAuthAdapter {
  /** Current bearer token, or `null` when signed out. */
  getToken: () => string | null;
  /** Current signed-in user role, or `null` when signed out. */
  getRole: () => AuthRole | null;
  /**
   * Opaque session identifier for the active auth state.
   * Must change on every logout, account switch, or same-account re-login.
   */
  getSessionId: () => unknown;
}

const DEFAULT_AUTH_ADAPTER: ReadOnlyAuthAdapter = {
  getToken: () => null,
  getRole: () => null,
  getSessionId: () => null,
};

let activeAuthAdapter: ReadOnlyAuthAdapter = DEFAULT_AUTH_ADAPTER;

export function configureAuthAdapter(adapter: ReadOnlyAuthAdapter): void {
  activeAuthAdapter = adapter;
}

export function resetAuthAdapter(): void {
  activeAuthAdapter = DEFAULT_AUTH_ADAPTER;
}

export function getAuthAdapter(): ReadOnlyAuthAdapter {
  return activeAuthAdapter;
}
