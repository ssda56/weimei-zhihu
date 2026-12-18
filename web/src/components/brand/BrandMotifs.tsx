import { cn } from "@/lib/utils";
import { motion } from "framer-motion";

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

/** 2b. 五层贴片呼吸加载器 (Bottom-to-top gentle isometric breathing loader). */
export function PatchLayerLoader({
  className = "w-10 h-10",
  label,
}: {
  className?: string;
  label?: string;
}) {
  const layers = [
    { dy: 16, stroke: "#047857", delay: 0 },
    { dy: 12, stroke: "#0D9488", delay: 0.1 },
    { dy: 8, stroke: "#10B981", delay: 0.2 },
    { dy: 4, stroke: "#059669", delay: 0.3 },
    { dy: 0, stroke: "#0EA5A4", delay: 0.4 },
  ];
  return (
    <div className="inline-flex items-center gap-2.5">
      <svg viewBox="0 0 36 40" fill="none" className={className} aria-label="加载中">
        {layers.map((layer) => (
          <motion.path
            key={layer.dy}
            d={`M18 ${6 + layer.dy} L31 ${12 + layer.dy} L18 ${18 + layer.dy} L5 ${12 + layer.dy} Z`}
            stroke={layer.stroke}
            strokeWidth="1.5"
            strokeLinejoin="round"
            fill="rgba(16,185,129,0.08)"
            animate={{ y: [0, -2.5, 0], opacity: [0.55, 1, 0.55] }}
            transition={{
              duration: 1.5,
              repeat: Infinity,
              delay: layer.delay,
              ease: "easeInOut",
            }}
          />
        ))}
      </svg>
      {label ? <span className="text-xs text-ink-secondary font-medium">{label}</span> : null}
    </div>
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
