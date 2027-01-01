/** Authentication API endpoints (login, registration, demo account presets). */

import { apiFetch, USE_MOCK_DATA } from "@/api/client";
import { mapAuthUser } from "@/api/mappers";
import type { AuthUser, UserRole } from "@/types";

export const DEMO_ACCOUNTS: Record<
  UserRole,
  { username: string; password: string; user: AuthUser }
> = {
  DOCTOR: {
    username: "dr.lin",
    password: "WeimeiDoctor#2026",
    user: {
      userId: 1,
      username: "dr.lin",
      fullName: "林舒言 副主任医师",
      role: "DOCTOR",
      linkedPatientId: null,
    },
  },
  PATIENT: {
    username: "patient.li",
    password: "WeimeiPatient#2026",
    user: {
      userId: 2,
      username: "patient.li",
      fullName: "李婉清",
      role: "PATIENT",
      linkedPatientId: 4,
    },
  },
};

export async function loginApi(
  username: string,
  password: string,
): Promise<{ token: string; user: AuthUser }> {
  if (!USE_MOCK_DATA) {
    const raw = await apiFetch<{
      token: string;
      access_token?: string;
      user: Record<string, unknown>;
    }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username: username.trim(), password }),
    });
    return {
      token: raw.token || raw.access_token || "",
      user: mapAuthUser(raw.user),
    };
  }
  await new Promise((r) => setTimeout(r, 320));
  if (username.trim().toLowerCase().includes("patient") || username === "李婉清") {
    return { token: "mock-jwt-patient-weimei-2026", user: DEMO_ACCOUNTS.PATIENT.user };
  }
  return { token: "mock-jwt-doctor-weimei-2026", user: DEMO_ACCOUNTS.DOCTOR.user };
}

export async function registerApi(payload: {
  username: string;
  password: string;
  fullName: string;
  role: UserRole;
}): Promise<{ token: string; user: AuthUser }> {
  const raw = await apiFetch<{
    token: string;
    access_token?: string;
    user: Record<string, unknown>;
  }>("/auth/register", {
    method: "POST",
    body: JSON.stringify({
      username: payload.username.trim(),
      password: payload.password,
      full_name: payload.fullName.trim(),
      role: payload.role,
    }),
  });
  return {
    token: raw.token || raw.access_token || "",
    user: mapAuthUser(raw.user),
  };
}
