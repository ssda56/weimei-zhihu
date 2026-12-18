import { create } from "zustand";

export type ShowcaseTheme = "light" | "roadshow-dark";

interface UiState {
  selectedWoundId: number;
  sidebarCollapsed: boolean;
  alertSheetOpen: boolean;
  showcaseTheme: ShowcaseTheme;
  setSelectedWoundId: (id: number) => void;
  toggleSidebar: () => void;
  setAlertSheetOpen: (open: boolean) => void;
  setShowcaseTheme: (theme: ShowcaseTheme) => void;
  toggleShowcaseTheme: () => void;
}

export const useUiStore = create<UiState>((set) => ({
  selectedWoundId: 201,
  sidebarCollapsed: false,
  alertSheetOpen: false,
  showcaseTheme: "light",
  setSelectedWoundId: (id) => set({ selectedWoundId: id }),
  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  setAlertSheetOpen: (open) => set({ alertSheetOpen: open }),
  setShowcaseTheme: (theme) => set({ showcaseTheme: theme }),
  toggleShowcaseTheme: () =>
    set((s) => ({
      showcaseTheme: s.showcaseTheme === "light" ? "roadshow-dark" : "light",
    })),
}));
