import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { configureAuthAdapter } from "@/api/authAdapter";
import { useAuthStore } from "@/stores/authStore";
import App from "./App";
import "./styles/tokens.css";

configureAuthAdapter({
  getToken: () => useAuthStore.getState().token,
  getRole: () => useAuthStore.getState().user?.role ?? null,
  getSessionId: () => useAuthStore.getState(),
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
