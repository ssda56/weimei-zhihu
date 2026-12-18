import { create } from "zustand";

export type UserRole = "DOCTOR" | "PATIENT";

export interface AuthUser {
  userId: number;
  username: string;
  fullName: string;
  role: UserRole;
  linkedPatientId: number | null;
}

interface AuthState {
  token: string | null;
  user: AuthUser | null;
  setAuth: (token: string, user: AuthUser) => void;
  logout: () => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  token: null,
  user: null,
  setAuth: (token, user) => set({ token, user }),
  logout: () => set({ token: null, user: null }),
}));
