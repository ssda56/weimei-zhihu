import { buildWoundRoute, useRouteWoundContext } from "@/components/shared/WoundRoute";
import { ClinicalDataStatus } from "@/components/shared/ClinicalDataStatus";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  Activity,
  Bell,
  ChevronDown,
  Cpu,
  LayoutDashboard,
  LogOut,
  MonitorPlay,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Smartphone,
  Sparkles,
  Stethoscope,
} from "lucide-react";
import { USE_MOCK_DATA } from "@/api/service";
import { PatchLogoMark } from "@/components/brand/BrandMotifs";
import { Sheet } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useUiStore } from "@/stores/uiStore";
import { cn } from "@/lib/utils";

export interface ClinicianLayoutProps {
  /** Optional status-bar slot for stream controls, given the active wound id. */
  renderStatusControl?: (woundId: number) => ReactNode;
  /** Optional slide-out alert sheet content, given a close callback. */
  renderAlertSheetContent?: (onClose: () => void) => ReactNode;
}

export function ClinicianLayout({
  renderStatusControl,
  renderAlertSheetContent,
}: ClinicianLayoutProps = {}) {
  const location = useLocation();
  const navigate = useNavigate();
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);

  const hydrated = useTelemetryStore((s) => s.hydrated);
  const patients = useTelemetryStore((s) => s.patients);
  const wounds = useTelemetryStore((s) => s.wounds);
  const alerts = useTelemetryStore((s) => s.alerts);
  const wsConnected = useTelemetryStore((s) => s.wsConnected);
  const autoStreamEnabled = useTelemetryStore((s) => s.autoStreamEnabled);
  const tickLiveTelemetry = useTelemetryStore((s) => s.tickLiveTelemetry);

  const { wound: currentWound, patient: currentPatient, overview } = useRouteWoundContext();
  const selectedWoundId = currentWound?.id ?? 0;
  const setSelectedWoundId = useUiStore((s) => s.setSelectedWoundId);
  const sidebarCollapsed = useUiStore((s) => s.sidebarCollapsed);
  const toggleSidebar = useUiStore((s) => s.toggleSidebar);
  const alertSheetOpen = useUiStore((s) => s.alertSheetOpen);
  const setAlertSheetOpen = useUiStore((s) => s.setAlertSheetOpen);

  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const switcherRef = useRef<HTMLDivElement>(null);

  // Local 3-second fallback ticker only in standalone mock mode; live mode uses backend WS stream
  useEffect(() => {
    if (!USE_MOCK_DATA || !autoStreamEnabled) return;
    const id = window.setInterval(() => {
      tickLiveTelemetry();
    }, 3000);
    return () => window.clearInterval(id);
  }, [autoStreamEnabled, tickLiveTelemetry]);

  useEffect(() => {
    const onOutside = (e: MouseEvent) => {
      if (switcherRef.current && !switcherRef.current.contains(e.target as Node)) {
        setSwitcherOpen(false);
      }
    };
    window.addEventListener("mousedown", onOutside);
    return () => window.removeEventListener("mousedown", onOutside);
  }, []);

  const openAlertsCount = useMemo(
    () => alerts.filter((a) => a.status === "OPEN").length,
    [alerts],
  );

  const switcherItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return wounds
      .map((w) => {
        const p = patients.find((item) => item.id === w.patientId);
        return { wound: w, patient: p };
      })
      .filter(({ wound, patient }) => {
        if (!q) return true;
        return (
          wound.woundCode.toLowerCase().includes(q) ||
          wound.woundSite.toLowerCase().includes(q) ||
          (patient?.name.toLowerCase().includes(q) ?? false) ||
          (patient?.bedNo.toLowerCase().includes(q) ?? false)
        );
      });
  }, [wounds, patients, searchQuery]);

  if (!hydrated || !patients.length || !wounds.length) return <ClinicalDataStatus />;

  const navItems = [
    {
      label: "多患者监测",
      to: "/clinician/monitor",
      icon: LayoutDashboard,
      matchPrefix: "/clinician/monitor",
    },
    {
      label: "创面详情",
      to: buildWoundRoute("/clinician/wounds", selectedWoundId),
      icon: Stethoscope,
      matchPrefix: "/clinician/wounds",
    },
    {
      label: "AI 分析中心",
      to: buildWoundRoute("/clinician/ai", selectedWoundId),
      icon: Sparkles,
      matchPrefix: "/clinician/ai",
    },
    {
      label: "智能贴片数字孪生",
      to: buildWoundRoute("/digital-twin", selectedWoundId),
      icon: Cpu,
      matchPrefix: "/digital-twin",
    },
    {
      label: "患者移动端预览",
      to: buildWoundRoute("/patient/overview", selectedWoundId),
      icon: Smartphone,
      matchPrefix: "/patient",
    },
    {
      label: "可视化大屏",
      to: buildWoundRoute("/showcase", selectedWoundId),
      icon: MonitorPlay,
      matchPrefix: "/showcase",
      highlight: true,
    },
  ];

  return (
    <div className="min-h-screen bg-canvas text-ink-primary flex">
      {/* Left collapsible Medora OS sidebar */}
      <aside
        className={cn(
          "shrink-0 bg-surface border-r border-hairline flex flex-col transition-all duration-200 sticky top-0 h-screen z-30",
          sidebarCollapsed ? "w-[68px]" : "w-[220px]",
        )}
      >
        <div className="h-14 px-3.5 border-b border-hairline flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <PatchLogoMark className="w-7 h-7 shrink-0" />
            {!sidebarCollapsed ? (
              <div className="min-w-0">
                <div className="text-sm font-bold tracking-tight text-ink-primary truncate">
                  微酶智护
                </div>
                <div className="text-[10px] text-ink-secondary truncate">
                  智能创面监测平台
                </div>
              </div>
            ) : null}
          </div>
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label="折叠侧边栏"
            className="p-1.5 rounded-lg text-ink-secondary hover:text-ink-primary hover:bg-subtle shrink-0"
          >
            {sidebarCollapsed ? (
              <PanelLeftOpen className="w-4 h-4" />
            ) : (
              <PanelLeftClose className="w-4 h-4" />
            )}
          </button>
        </div>

        <nav className="flex-1 p-2.5 space-y-1 overflow-y-auto">
          {navItems.map((item) => {
            const active = location.pathname.startsWith(item.matchPrefix);
            const Icon = item.icon;
            return (
              <NavLink
                key={item.matchPrefix}
                to={item.to}
                title={sidebarCollapsed ? item.label : undefined}
                className={cn(
                  "relative flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-xs font-medium transition-colors",
                  active
                    ? "text-brand"
                    : item.highlight
                      ? "text-ink-primary hover:bg-brand-soft/60"
                      : "text-ink-secondary hover:text-ink-primary hover:bg-subtle",
                )}
              >
                {active ? (
                  <motion.span
                    layoutId="clinician-nav-active"
                    transition={{ type: "spring", stiffness: 420, damping: 34 }}
                    className="absolute inset-0 rounded-xl bg-brand-soft border border-brand/20 -z-0"
                  />
                ) : null}
                <Icon className="w-4 h-4 shrink-0 relative z-10" />
                {!sidebarCollapsed ? (
                  <span className="truncate relative z-10">{item.label}</span>
                ) : null}
                {!sidebarCollapsed && item.highlight ? (
                  <span className="ml-auto relative z-10 px-1.5 py-0.5 rounded-md text-[9px] font-semibold bg-brand text-white">
                    16:9
                  </span>
                ) : null}
              </NavLink>
            );
          })}
        </nav>

        <div className="p-2.5 border-t border-hairline">
          <div
            className={cn(
              "rounded-xl bg-subtle/70 border border-hairline p-2 flex items-center gap-2",
              sidebarCollapsed && "justify-center",
            )}
          >
            <div className="w-7 h-7 rounded-full bg-brand text-white text-xs font-semibold flex items-center justify-center shrink-0">
              {user?.fullName.slice(0, 1) ?? "林"}
            </div>
            {!sidebarCollapsed ? (
              <div className="min-w-0 flex-1">
                <div className="text-xs font-semibold text-ink-primary truncate">
                  {user?.fullName ?? "林舒言"}
                </div>
                <div className="text-[10px] text-ink-secondary truncate">
                  医护人员 · 临床权限
                </div>
              </div>
            ) : null}
            {!sidebarCollapsed ? (
              <button
                type="button"
                onClick={() => {
                  logout();
                  navigate("/login");
                }}
                title="退出登录"
                className="p-1.5 rounded-lg text-ink-secondary hover:text-red-600 hover:bg-red-50 transition-colors"
              >
                <LogOut className="w-3.5 h-3.5" />
              </button>
            ) : null}
          </div>
        </div>
      </aside>

      {/* Main Content Shell */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* 56px Unified Top Status Bar */}
        <header className="h-14 bg-surface/95 backdrop-blur border-b border-hairline px-4 sm:px-6 flex items-center justify-between gap-3 sticky top-0 z-20">
          {/* Patient -> Wound Command Switcher */}
          <div className="relative" ref={switcherRef}>
            <button
              type="button"
              onClick={() => setSwitcherOpen((o) => !o)}
              className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-subtle/80 border border-hairline hover:border-brand/40 transition-colors text-left"
            >
              <Activity className="w-3.5 h-3.5 text-brand shrink-0" />
              <div className="text-xs">
                <span className="font-semibold text-ink-primary">
                  {currentPatient?.name ?? "请选择患者 / 创面"}
                </span>
                <span className="text-ink-secondary mx-1.5">→</span>
                <span className="text-ink-secondary">
                  {currentWound && `${currentWound.woundCode} · ${currentWound.woundSite}`}
                </span>
              </div>
              <ChevronDown className="w-3.5 h-3.5 text-ink-secondary ml-1" />
            </button>

            {switcherOpen ? (
              <div className="absolute left-0 top-full mt-1.5 w-80 rounded-2xl bg-surface border border-hairline shadow-xl p-2.5 z-40">
                <div className="flex items-center gap-2 px-2.5 py-1.5 rounded-xl bg-subtle border border-hairline mb-2">
                  <Search className="w-3.5 h-3.5 text-ink-secondary" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="搜索患者姓名、床位或创面编号..."
                    className="w-full bg-transparent text-xs text-ink-primary placeholder:text-ink-secondary focus:outline-none"
                  />
                </div>
                <div className="max-h-64 overflow-y-auto space-y-1">
                  {switcherItems.map(({ wound, patient }) => {
                    const isSelected = wound.id === selectedWoundId;
                    return (
                      <button
                        key={wound.id}
                        type="button"
                        onClick={() => {
                          setSwitcherOpen(false);
                          if (overview) setSelectedWoundId(wound.id);
                          else navigate(buildWoundRoute(location.pathname, wound.id, location.search));
                        }}
                        className={cn(
                          "w-full text-left px-2.5 py-2 rounded-xl text-xs transition-colors flex items-center justify-between gap-2",
                          isSelected
                            ? "bg-brand-soft text-brand font-semibold"
                            : "hover:bg-subtle text-ink-primary",
                        )}
                      >
                        <div className="min-w-0">
                          <div className="truncate">
                            {patient?.name} · {patient?.bedNo}
                          </div>
                          <div className="text-[11px] text-ink-secondary truncate">
                            {wound.woundCode} · {wound.woundSite}
                          </div>
                        </div>
                        <span className="text-[10px] font-mono text-ink-secondary shrink-0">
                          {isSelected ? "当前创面" : ""}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}
          </div>

          {/* Right status controls: WS breathing light, 3s live toggle, Alert Bell */}
          <div className="flex items-center gap-3">
            <div className="hidden md:flex items-center gap-2 px-2.5 py-1 rounded-full bg-subtle border border-hairline text-[11px] text-ink-secondary">
              <span
                className={cn(
                  "w-2 h-2 rounded-full",
                  wsConnected ? "bg-emerald-500 animate-pulse" : "bg-slate-400",
                )}
              />
              <span>{wsConnected ? "遥测在线" : "遥测已断开"}</span>
              {renderStatusControl ? (
                <>
                  <span className="text-hairline">|</span>
                  {renderStatusControl(selectedWoundId)}
                </>
              ) : null}
            </div>

            <button
              type="button"
              onClick={() => setAlertSheetOpen(true)}
              aria-label="打开高危告警处理抽屉"
              className="relative p-2 rounded-xl bg-subtle/80 border border-hairline hover:border-brand/40 text-ink-primary transition-colors"
            >
              <Bell className="w-4 h-4" />
              {openAlertsCount > 0 ? (
                <span className="absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 rounded-full bg-red-600 text-white text-[10px] font-bold flex items-center justify-center tabular-nums">
                  {openAlertsCount}
                </span>
              ) : null}
            </button>
          </div>
        </header>

        <main className="flex-1 p-4 sm:p-6 max-w-[1600px] w-full mx-auto">
          <Outlet />
        </main>
      </div>

      {/* Global Slide-out Alert Sheet */}
      <Sheet
        open={alertSheetOpen}
        onClose={() => setAlertSheetOpen(false)}
        title="临床高危告警与患者 SOS 处置中心"
        description="确认患者紧急求助后将实时同步至患者移动端"
      >
        {renderAlertSheetContent?.(() => setAlertSheetOpen(false))}
      </Sheet>
    </div>
  );
}
