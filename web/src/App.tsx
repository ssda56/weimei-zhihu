import { useEffect, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { ClinicianLayout } from "@/components/layout/ClinicianLayout";
import { AiAnalysisCenter } from "@/features/ai/AiAnalysisCenter";
import { LiveTriageQueue } from "@/features/alerts/LiveTriageQueue";
import { DigitalTwinPage } from "@/features/digital-twin/DigitalTwinPage";
import { SimulatorStreamSwitch } from "@/features/digital-twin/SimulatorStreamSwitch";
import { MultiPatientMonitor } from "@/features/monitoring/MultiPatientMonitor";
import { WoundDetailView } from "@/features/monitoring/WoundDetailView";
import { PatientMobileView } from "@/features/patients/PatientMobileView";
import { ShowcaseScreen } from "@/features/showcase/ShowcaseScreen";
import { LoginPage } from "@/pages/LoginPage";
import { useAuthStore, type UserRole } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";

function LoginRedirect() {
  const { pathname, search } = useLocation();
  return <Navigate to="/login" replace state={{ from: pathname + search }} />;
}

function RequireAuth({
  allowedRoles,
  children,
}: {
  allowedRoles: UserRole[];
  children: ReactNode;
}) {
  const user = useAuthStore((s) => s.user);
  if (!user) {
    return <LoginRedirect />;
  }
  if (!allowedRoles.includes(user.role)) {
    return (
      <Navigate
        to={user.role === "PATIENT" ? "/patient/overview" : "/clinician/monitor"}
        replace
      />
    );
  }
  return <>{children}</>;
}

function ClinicianShell() {
  return (
    <ClinicianLayout
      renderStatusControl={(woundId) => <SimulatorStreamSwitch woundId={woundId} />}
      renderAlertSheetContent={(onClose) => <LiveTriageQueue onNavigate={onClose} />}
    />
  );
}

function PatientRouteWrapper() {
  const user = useAuthStore((s) => s.user);
  if (!user) return <LoginRedirect />;
  // DOCTOR previews inside ClinicianLayout; PATIENT gets isolated fullscreen mobile shell
  if (user.role === "DOCTOR") {
    return <ClinicianShell />;
  }
  return <PatientMobileView />;
}

export default function App() {
  const user = useAuthStore((s) => s.user);
  const token = useAuthStore((s) => s.token);
  const hydrateFromBackend = useTelemetryStore((s) => s.hydrateFromBackend);
  const hydrated = useTelemetryStore((s) => s.hydrated);
  const connectWebSocket = useTelemetryStore((s) => s.connectWebSocket);
  const disconnectWebSocket = useTelemetryStore((s) => s.disconnectWebSocket);

  useEffect(() => {
    if (token && user) void hydrateFromBackend(token, user.role);
  }, [token, user, hydrateFromBackend]);

  useEffect(() => {
    if (!token || !hydrated) return;
    connectWebSocket(token);
    return disconnectWebSocket;
  }, [token, hydrated, connectWebSocket, disconnectWebSocket]);

  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />

        {/* Pillar 1 & 3: Clinician Workbench & Digital Twin (DOCTOR ONLY) */}
        <Route
          element={
            <RequireAuth allowedRoles={["DOCTOR"]}>
              <ClinicianShell />
            </RequireAuth>
          }
        >
          <Route path="/clinician/monitor" element={<MultiPatientMonitor />} />
          <Route path="/clinician/wounds/:woundId?" element={<WoundDetailView />} />
          <Route path="/clinician/ai" element={<AiAnalysisCenter />} />
          <Route path="/digital-twin" element={<DigitalTwinPage />} />
          <Route path="/digital-twin/*" element={<DigitalTwinPage />} />
        </Route>

        {/* Pillar 2: Patient Mobile (PATIENT full-screen; DOCTOR preview inside 390x844 frame) */}
        <Route path="/patient" element={<PatientRouteWrapper />}>
          <Route index element={<Navigate to="/patient/overview" replace />} />
          <Route path="overview" element={<PatientMobileView />} />
          <Route path="*" element={<PatientMobileView />} />
        </Route>

        {/* Pillar 4: 16:9 Roadshow Big Screen (DOCTOR ONLY) */}
        <Route
          path="/showcase"
          element={
            <RequireAuth allowedRoles={["DOCTOR"]}>
              <ShowcaseScreen />
            </RequireAuth>
          }
        />

        {/* Default fallback based on RBAC role */}
        <Route
          path="*"
          element={
            <Navigate
              to={
                !user
                  ? "/login"
                  : user.role === "PATIENT"
                    ? "/patient/overview"
                    : "/clinician/monitor"
              }
              replace
            />
          }
        />
      </Routes>
    </BrowserRouter>
  );
}
