import { cn } from "@/lib/utils";

/** 1. 微酶结构纹理 (ZFMs porous Fe-MOF lattice background, <=10% opacity). */
export function NanozymeLatticeBg({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={cn("pointer-events-none select-none opacity-[0.08]", className)}
      viewBox="0 0 240 240"
      fill="none"
    >
      <defs>
        <pattern id="zfms-hex" width="48" height="42" patternUnits="userSpaceOnUse">
          <path
            d="M12 0L36 0L48 21L36 42L12 42L0 21Z"
            stroke="#059669"
            strokeWidth="1"
          />
          <circle cx="12" cy="0" r="2" fill="#10B981" />
          <circle cx="36" cy="42" r="2" fill="#0EA5A4" />
        </pattern>
      </defs>
      <rect width="240" height="240" fill="url(#zfms-hex)" />
    </svg>
  );
}

/** 2. 五层贴片轮廓 (Isometric 5-layer smart patch emblem for Logo & Digital Twin). */
export function PatchLogoMark({ className = "w-7 h-7" }: { className?: string }) {
  const offsets = [0, 4, 8, 12, 16];
  const strokes = ["#0EA5A4", "#059669", "#10B981", "#0D9488", "#047857"];
  return (
    <svg viewBox="0 0 36 36" fill="none" className={className} aria-label="微酶智护五层贴片标志">
      {offsets.map((dy, idx) => (
        <path
          key={dy}
          d={`M18 ${4 + dy} L31 ${10 + dy} L18 ${16 + dy} L5 ${10 + dy} Z`}
          stroke={strokes[idx]}
          strokeWidth="1.5"
          strokeLinejoin="round"
          fill={idx === 0 ? "rgba(14,165,164,0.12)" : "none"}
        />
      ))}
    </svg>
  );
}

/** 3. 生物信号曲线 (AD5940 DPV/Kalman emerald-to-teal waveform divider). */
export function BiosignalWave({ className = "w-full h-6" }: { className?: string }) {
  return (
    <svg viewBox="0 0 320 24" fill="none" className={className} preserveAspectRatio="none">
      <defs>
        <linearGradient id="biosignal-grad" x1="0" y1="0" x2="320" y2="0" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#059669" stopOpacity="0.2" />
          <stop offset="50%" stopColor="#0EA5A4" stopOpacity="0.85" />
          <stop offset="100%" stopColor="#10B981" stopOpacity="0.2" />
        </linearGradient>
      </defs>
      <path
        d="M0 14 H76 L88 14 L96 5 L104 20 L112 10 L120 14 H185 L195 14 L203 7 L211 18 L218 14 H320"
        stroke="url(#biosignal-grad)"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
