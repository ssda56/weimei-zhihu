/**
 * Pure domain types with zero runtime dependencies.
 * Shared across `api/`, `lib/`, `stores/`, `components/`, and `features/`.
 */

export type UserRole = "DOCTOR" | "PATIENT";

export interface AuthUser {
  userId: number;
  username: string;
  fullName: string;
  role: UserRole;
  linkedPatientId: number | null;
}

export type ProvenanceKind =
  | "LIVE_DEVICE"
  | "HISTORICAL"
  | "SIMULATED"
  | "MIXED"
  | "MODEL_INFERENCE"
  | "MANUAL_ENTRY"
  | "QUALITY_SUSPECT"
  | "QUALITY_INVALID"
  | "DEVICE_OFFLINE";
