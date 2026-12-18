import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  Activity,
  ArrowRight,
  Cpu,
  Lock,
  ShieldCheck,
  Smartphone,
  Stethoscope,
  User,
} from "lucide-react";
import { DEMO_ACCOUNTS, loginApi, registerApi, USE_MOCK_DATA } from "@/api/service";
import {
  BiosignalWave,
  NanozymeLatticeBg,
  PatchLogoMark,
} from "@/components/brand/BrandMotifs";
import { DataProvenanceBadge } from "@/components/shared/DataProvenanceBadge";
import { Button } from "@/components/ui/Primitives";
import { useAuthStore, type UserRole } from "@/stores/authStore";

export function LoginPage() {
  const navigate = useNavigate();
  const from = useLocation().state?.from;
  const clinicianTarget = typeof from === "string" &&
    /^\/(clinician|digital-twin|patient|showcase)(?:[/?]|$)/.test(from)
    ? from : "/clinician/monitor";
  const setAuth = useAuthStore((s) => s.setAuth);

  const [mode, setMode] = useState<"login" | "register">("login");
  const [username, setUsername] = useState(DEMO_ACCOUNTS.DOCTOR.username);
  const [password, setPassword] = useState(DEMO_ACCOUNTS.DOCTOR.password);
  const [fullName, setFullName] = useState("");
  const [registerRole, setRegisterRole] = useState<UserRole>("DOCTOR");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const performLogin = async (u: string, p: string) => {
    setError(null);
    setLoading(true);
    try {
      const res = await loginApi(u, p);
      setAuth(res.token, res.user);
      navigate(
        res.user.role === "PATIENT" ? "/patient/overview" : clinicianTarget,
        { replace: true },
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败，请检查账号密码");
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (mode === "register") {
      setError(null);
      setLoading(true);
      try {
        if (!USE_MOCK_DATA) {
          const res = await registerApi({
            username: username.trim(),
            password,
            fullName: fullName.trim() || username.trim(),
            role: registerRole,
          });
          setAuth(res.token, res.user);
          navigate(
            res.user.role === "PATIENT" ? "/patient/overview" : "/clinician/monitor",
            { replace: true },
          );
          return;
        }
        const demo = DEMO_ACCOUNTS[registerRole];
        setAuth(`mock-jwt-reg-${Date.now()}`, {
          ...demo.user,
          username: username.trim() || demo.username,
          fullName: fullName.trim() || demo.user.fullName,
          role: registerRole,
        });
        navigate(
          registerRole === "PATIENT" ? "/patient/overview" : "/clinician/monitor",
          { replace: true },
        );
      } catch (err) {
        setError(err instanceof Error ? err.message : "注册失败，请检查输入信息");
      } finally {
        setLoading(false);
      }
      return;
    }
    await performLogin(username, password);
  };

  const handleDemoQuickLogin = async (role: UserRole) => {
    const account = DEMO_ACCOUNTS[role];
    setMode("login");
    setUsername(account.username);
    setPassword(account.password);
    await performLogin(account.username, account.password);
  };

  return (
    <div className="min-h-screen bg-canvas text-ink-primary grid grid-cols-1 lg:grid-cols-12">
      {/* Left Medora OS Medical-Tech Cover */}
      <section className="lg:col-span-7 relative overflow-hidden bg-gradient-to-br from-[#ECF8F3] via-[#F4F9F7] to-[#E3F5EE] border-b lg:border-b-0 lg:border-r border-hairline p-8 sm:p-12 flex flex-col justify-between">
        {/* Soft emerald aurora glow + ZFMs Nanozyme lattice texture (<=10% opacity) */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-24 -left-24 w-96 h-96 rounded-full bg-emerald-300/20 blur-3xl"
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute bottom-0 right-0 w-[420px] h-[420px] rounded-full bg-teal-300/15 blur-3xl"
        />
        <NanozymeLatticeBg className="absolute right-4 top-6 w-80 h-80" />
        <NanozymeLatticeBg className="absolute left-6 bottom-6 w-64 h-64" />

        <div className="relative z-10 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-11 h-11 rounded-2xl bg-surface border border-hairline shadow-clinical flex items-center justify-center">
              <PatchLogoMark className="w-7 h-7" />
            </div>
            <div>
              <div className="text-base font-bold tracking-tight text-ink-primary">
                微酶智护 · Weimei Zhihu
              </div>
              <div className="text-xs text-ink-secondary">
                2026 国创赛高教主赛道 · 新医科
              </div>
            </div>
          </div>
          <div className="hidden sm:flex items-center gap-1.5">
            <DataProvenanceBadge kind="LIVE_DEVICE" />
            <DataProvenanceBadge kind="MODEL_INFERENCE" detail="lacs-zfms-v1.0" />
          </div>
        </div>

        <div className="relative z-10 my-10 space-y-6 max-w-xl">
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35 }}
            className="space-y-3"
          >
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-surface/90 border border-hairline text-xs font-medium text-brand shadow-sm">
              <ShieldCheck className="w-3.5 h-3.5" />
              生理微环境响应给药 × 五维可视化监测 × 可验证临床 AI
            </span>
            <h1 className="text-2xl sm:text-4xl font-bold tracking-tight text-ink-primary leading-tight">
              让慢性难愈合创面的每一次
              <span className="text-brand"> 微环境波动</span>
              ，都可测、可溯、可响应
            </h1>
            <p className="text-sm text-ink-secondary leading-relaxed">
              集成 ESP32-S3 + AD5940 五维电化学传感、4% LACS 动态共价水凝胶三响应可控释药、ZFMs 双酶纳米催化界面以及五层防幻觉临床 AI 决策引擎。
            </p>
          </motion.div>

          <BiosignalWave className="w-full h-7" />

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="rounded-2xl bg-surface/90 border border-hairline p-4 shadow-clinical">
              <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                <Activity className="w-3.5 h-3.5 text-teal-clinical" />
                <span>五维微环境传感</span>
              </div>
              <div className="text-lg font-bold text-ink-primary mt-1 tabular-nums">
                pH · ROS · 糖 · 温 · 湿/导
              </div>
              <p className="text-[11px] text-ink-secondary mt-1">
                20B CRC-16 硬件帧 + Kalman 滤波
              </p>
            </div>

            <div className="rounded-2xl bg-surface/90 border border-hairline p-4 shadow-clinical">
              <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                <Cpu className="w-3.5 h-3.5 text-brand" />
                <span>ZFMs 纳米酶保持窗</span>
              </div>
              <div className="text-lg font-bold text-ink-primary mt-1 tabular-nums">
                72h / 4320×
              </div>
              <p className="text-[11px] text-ink-secondary mt-1">
                相对 1min 体系（POD 抗菌 / SOD 促愈）
              </p>
            </div>

            <div className="rounded-2xl bg-surface/90 border border-hairline p-4 shadow-clinical">
              <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                <ShieldCheck className="w-3.5 h-3.5 text-indigo-600" />
                <span>4% LACS 响应释药</span>
              </div>
              <div className="text-lg font-bold text-ink-primary mt-1 tabular-nums">
                26% → 86.3%
              </div>
              <p className="text-[11px] text-ink-secondary mt-1">
                pH / ROS / 高糖三因子按需释药
              </p>
            </div>
          </div>
        </div>

        <div className="relative z-10 text-xs text-ink-secondary flex flex-wrap items-center justify-between gap-2">
          <span>医护 / 患者双端权限隔离 · 临床数据加密传输</span>
          <span className="text-[11px]">智愈生物科技 · 智能创面监测平台</span>
        </div>
      </section>

      {/* Right Auth Card */}
      <section className="lg:col-span-5 flex items-center justify-center p-6 sm:p-12">
        <div className="w-full max-w-md rounded-2xl bg-surface border border-hairline shadow-clinical p-6 sm:p-8 space-y-6">
          <div className="space-y-1">
            <div className="flex items-center justify-between">
              <h2 className="text-xl font-bold text-ink-primary">
                {mode === "login" ? "登录临床监测平台" : "注册演示账号"}
              </h2>
              <button
                type="button"
                onClick={() => setMode(mode === "login" ? "register" : "login")}
                className="text-xs font-medium text-brand hover:underline"
              >
                {mode === "login" ? "切换注册" : "返回登录"}
              </button>
            </div>
            <p className="text-xs text-ink-secondary">
              不同角色登录后自动进入对应权限空间（患者端仅可访问本人 `/patient/*` 数据）
            </p>
          </div>

          <form onSubmit={handleSubmit} className="space-y-4">
            {mode === "register" ? (
              <>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-ink-primary">姓名</label>
                  <input
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="如：王明华 医师 / 张阿姨"
                    className="w-full px-3.5 py-2.5 rounded-xl bg-subtle/60 border border-hairline text-sm text-ink-primary focus:outline-none focus:border-brand"
                  />
                </div>
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-ink-primary">角色权限</label>
                  <div className="grid grid-cols-2 gap-2">
                    {(["DOCTOR", "PATIENT"] as const).map((r) => (
                      <button
                        key={r}
                        type="button"
                        onClick={() => setRegisterRole(r)}
                        className={`px-3 py-2 rounded-xl text-xs font-medium border transition-colors ${
                          registerRole === r
                            ? "bg-brand-soft text-brand border-brand/30"
                            : "bg-subtle/50 text-ink-secondary border-hairline"
                        }`}
                      >
                        {r === "DOCTOR" ? "医护端 (DOCTOR)" : "患者端 (PATIENT)"}
                      </button>
                    ))}
                  </div>
                </div>
              </>
            ) : null}

            <div className="space-y-1.5">
              <label className="text-xs font-medium text-ink-primary">账号</label>
              <div className="relative">
                <User className="w-4 h-4 text-ink-secondary absolute left-3.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  required
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="dr.lin 或 patient.li"
                  className="w-full pl-10 pr-3.5 py-2.5 rounded-xl bg-subtle/60 border border-hairline text-sm text-ink-primary focus:outline-none focus:border-brand"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-medium text-ink-primary">密码</label>
              <div className="relative">
                <Lock className="w-4 h-4 text-ink-secondary absolute left-3.5 top-1/2 -translate-y-1/2" />
                <input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  className="w-full pl-10 pr-3.5 py-2.5 rounded-xl bg-subtle/60 border border-hairline text-sm text-ink-primary focus:outline-none focus:border-brand"
                />
              </div>
            </div>

            {error ? (
              <div className="rounded-xl bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700">
                {error}
              </div>
            ) : null}

            <Button type="submit" disabled={loading} size="lg" className="w-full">
              <span>{loading ? "正在验证身份..." : mode === "login" ? "进入平台" : "完成注册并登录"}</span>
              <ArrowRight className="w-4 h-4" />
            </Button>
          </form>

          {/* One-click Demo Account Login */}
          <div className="pt-4 border-t border-hairline space-y-2.5">
            <div className="text-xs font-medium text-ink-secondary flex items-center justify-between">
              <span>答辩体验快捷入口（一键登录）</span>
              <span className="text-[10px]">双端角色体验</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <button
                type="button"
                disabled={loading}
                onClick={() => void handleDemoQuickLogin("DOCTOR")}
                className="group rounded-xl border border-brand/30 bg-brand-soft/60 hover:bg-brand-soft p-3 text-left transition-colors"
              >
                <div className="flex items-center gap-2 text-xs font-semibold text-brand">
                  <Stethoscope className="w-4 h-4" />
                  <span>医护演示账号</span>
                </div>
                <div className="text-[11px] text-ink-secondary mt-1">
                  医护工作台 · 数字孪生 · 路演大屏
                </div>
              </button>

              <button
                type="button"
                disabled={loading}
                onClick={() => void handleDemoQuickLogin("PATIENT")}
                className="group rounded-xl border border-hairline bg-subtle/60 hover:border-teal-400 hover:bg-teal-50/60 p-3 text-left transition-colors"
              >
                <div className="flex items-center gap-2 text-xs font-semibold text-ink-primary group-hover:text-teal-700">
                  <Smartphone className="w-4 h-4 text-teal-clinical" />
                  <span>患者演示账号</span>
                </div>
                <div className="text-[11px] text-ink-secondary mt-1">
                  居家监测 · 护理记录 · 一键求助
                </div>
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
