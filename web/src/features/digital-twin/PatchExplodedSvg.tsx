import { motion } from "framer-motion";
import type { KineticsAssessment, SensorReading } from "@/api/types";
import { formatMetricValue } from "@/config/metrics";

export type PatchLayerId = 1 | 2 | 3 | 4 | 5;

export interface TwinOverlays {
  labels: boolean;
  signalPath: boolean;
  chipDesignators: boolean;
  rawSignals: boolean;
}

interface PatchExplodedSvgProps {
  explodePct: number; // 0 to 100
  selectedLayer: PatchLayerId | null;
  onSelectLayer?: (layer: PatchLayerId) => void;
  overlays: TwinOverlays;
  latestReading?: SensorReading;
  latestKinetics?: KineticsAssessment;
  theme?: "light" | "roadshow-dark";
  className?: string;
}

/**
 * Scientific-illustration-grade (Nature Biomedical Engineering style)
 * 5-layer 2.5D isometric SVG with distinct physical material rendering per layer:
 * L1 Parylene waterproof specular film
 * L2 PCB deep-emerald solder mask + ENIG gold traces + real IC footprints
 * L3 MXene flexible sheet + IDE interdigitated electrodes + 3-electrode carbon rings
 * L4 LACS translucent cyan hydrogel + dynamic disulfide bond network
 * L5 ZFMs porous nanozyme bed + zoomed circular magnifier inset (POD vs SOD)
 */
export function PatchExplodedSvg({
  explodePct,
  selectedLayer,
  onSelectLayer,
  overlays,
  latestReading,
  latestKinetics,
  theme = "light",
  className = "w-full h-full",
}: PatchExplodedSvgProps) {
  const isDark = theme === "roadshow-dark";
  const spread = 14 + (explodePct / 100) * 52; // Vertical spacing per layer
  const baseCenterY = 235;
  const offsets: Record<PatchLayerId, number> = {
    1: baseCenterY - spread * 2,
    2: baseCenterY - spread * 1,
    3: baseCenterY,
    4: baseCenterY + spread * 1,
    5: baseCenterY + spread * 2,
  };

  // Without a kinetics assessment (e.g. a freshly replaced patch) nothing is claimed:
  // no enzyme dominance, a dim glow and "--" in the label.
  const podDominant = latestKinetics
    ? latestKinetics.zfmsPodActivity >= latestKinetics.zfmsSodActivity
    : false;
  const lacsRate = latestKinetics?.lacsReleaseRatePct;
  const lacsGlowOpacity =
    lacsRate === undefined ? 0.22 : Math.min(0.85, Math.max(0.22, lacsRate / 100));

  const labelInk = isDark ? "#ECFDF5" : "#0F2922";
  const subInk = isDark ? "#9CC7B8" : "#4A655D";
  const leaderStroke = isDark ? "rgba(52,211,153,0.45)" : "rgba(5,150,105,0.42)";

  // Labels live in a fixed right-hand column so they never inherit the compact layer spacing
  // of the assembled patch. 64px row pitch keeps two-line labels clear at every explode value.
  const labelAnchorY: Record<PatchLayerId, number> = { 1: 107, 2: 171, 3: 235, 4: 299, 5: 363 };
  const layerLabels: Array<{
    id: PatchLayerId;
    title: string;
    subtitle: string;
    color: string;
  }> = [
    {
      id: 1,
      title: "L1 Parylene 封装层",
      subtitle: "医用级 IP67 隔菌透湿防水膜",
      color: "#0EA5A4",
    },
    {
      id: 2,
      title: "L2 PCB 主控电路层",
      subtitle: "ESP32-S3 · AD5940 · 双 TMUX1108",
      color: "#059669",
    },
    {
      id: 3,
      title: "L3 MXene 柔性传感层",
      subtitle: "IDE 叉指 + 三电极电化学阵列",
      color: "#14B8A6",
    },
    {
      id: 4,
      title: "L4 4% LACS 水凝胶层",
      subtitle: `三响应推演释药率 ${lacsRate === undefined ? "--" : `${lacsRate.toFixed(1)}%`}`,
      color: "#06B6D4",
    },
    {
      id: 5,
      title: "L5 ZFMs 纳米酶界面层",
      subtitle: `POD ${latestKinetics?.zfmsPodActivity.toFixed(0) ?? "--"}% · SOD ${latestKinetics?.zfmsSodActivity.toFixed(0) ?? "--"}%`,
      color: podDominant ? "#D97706" : "#059669",
    },
  ];

  // Isometric diamond slab path around center (cx=280, cy=0), rx=138, ry=64
  const diamond = "M 280 -64 L 418 0 L 280 64 L 142 0 Z";
  const leftSide = (thickness: number) =>
    `M 142 0 L 280 64 L 280 ${64 + thickness} L 142 ${thickness} Z`;
  const rightSide = (thickness: number) =>
    `M 280 64 L 418 0 L 418 ${thickness} L 280 ${64 + thickness} Z`;

  const layerDimmed = (id: PatchLayerId) =>
    selectedLayer !== null && selectedLayer !== id;

  return (
    <svg
      viewBox="0 0 640 480"
      className={className}
      role="img"
      aria-label="五层微酶智护智能贴片 2.5D 数字孪生"
    >
      <defs>
        {/* L1 Parylene specular film gradient */}
        <linearGradient id="parylene-top" x1="142" y1="-64" x2="418" y2="64" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.72" />
          <stop offset="35%" stopColor="#CCFBF1" stopOpacity="0.34" />
          <stop offset="65%" stopColor="#99F6E4" stopOpacity="0.22" />
          <stop offset="100%" stopColor="#FFFFFF" stopOpacity="0.62" />
        </linearGradient>
        <linearGradient id="parylene-glint" x1="180" y1="-50" x2="360" y2="40" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0" />
          <stop offset="48%" stopColor="#FFFFFF" stopOpacity="0.65" />
          <stop offset="56%" stopColor="#FFFFFF" stopOpacity="0.08" />
          <stop offset="100%" stopColor="#FFFFFF" stopOpacity="0" />
        </linearGradient>

        {/* L2 PCB deep emerald solder mask */}
        <linearGradient id="pcb-mask" x1="142" y1="-64" x2="418" y2="64" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#065F46" />
          <stop offset="50%" stopColor="#044E3A" />
          <stop offset="100%" stopColor="#023A2B" />
        </linearGradient>
        <linearGradient id="rf-shield" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#E2E8F0" />
          <stop offset="50%" stopColor="#CBD5E1" />
          <stop offset="100%" stopColor="#94A3B8" />
        </linearGradient>

        {/* L3 MXene flexible substrate */}
        <linearGradient id="mxene-sheet" x1="142" y1="-64" x2="418" y2="64" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#1E293B" stopOpacity="0.92" />
          <stop offset="55%" stopColor="#0F172A" stopOpacity="0.95" />
          <stop offset="100%" stopColor="#134E4A" stopOpacity="0.92" />
        </linearGradient>

        {/* L4 LACS translucent cyan hydrogel */}
        <linearGradient id="lacs-gel" x1="142" y1="-64" x2="418" y2="64" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#22D3EE" stopOpacity="0.55" />
          <stop offset="50%" stopColor="#06B6D4" stopOpacity="0.46" />
          <stop offset="100%" stopColor="#0EA5A4" stopOpacity="0.58" />
        </linearGradient>

        {/* L5 ZFMs porous nanozyme bed */}
        <linearGradient id="zfms-bed" x1="142" y1="-64" x2="418" y2="64" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor={podDominant ? "#D97706" : "#059669"} stopOpacity="0.88" />
          <stop offset="55%" stopColor={podDominant ? "#B45309" : "#047857"} stopOpacity="0.92" />
          <stop offset="100%" stopColor={podDominant ? "#78350F" : "#064E3B"} stopOpacity="0.95" />
        </linearGradient>

        {/* Soft bio halo glow */}
        <radialGradient id="bio-halo" cx="50%" cy="50%" r="50%">
          <stop
            offset="0%"
            stopColor={podDominant ? "#F59E0B" : "#10B981"}
            stopOpacity="0.32"
          />
          <stop offset="100%" stopColor="#10B981" stopOpacity="0" />
        </radialGradient>

        {/* Signal flow dash animation */}
        <linearGradient id="signal-beam" x1="0" y1="1" x2="0" y2="0">
          <stop offset="0%" stopColor="#2DD4BF" />
          <stop offset="50%" stopColor="#34D399" />
          <stop offset="100%" stopColor="#FACC15" />
        </linearGradient>
      </defs>

      {/* Subtle ambient wound bio-halo beneath L5 */}
      <ellipse cx="280" cy={offsets[5] + 24} rx="170" ry="58" fill="url(#bio-halo)" />

      {/* Vertical Z-axis signal path guide beams when enabled */}
      {overlays.signalPath ? (
        <g opacity={0.85}>
          {[220, 280, 340].map((x, idx) => (
            <motion.line
              key={x}
              x1={x}
              y1={offsets[5] - 4}
              x2={x}
              y2={offsets[2] + 4}
              stroke="url(#signal-beam)"
              strokeWidth="1.8"
              strokeDasharray="5 5"
              animate={{ strokeDashoffset: [20, 0] }}
              transition={{
                duration: 1.4,
                repeat: Infinity,
                ease: "linear",
                delay: idx * 0.2,
              }}
            />
          ))}
        </g>
      ) : null}

      {/* ===================== LAYER 5: ZFMs 纳米酶界面层 ===================== */}
      <motion.g
        animate={{
          y: offsets[5],
          opacity: layerDimmed(5) ? 0.35 : 1,
        }}
        transition={{ type: "spring", stiffness: 260, damping: 28 }}
        onClick={() => onSelectLayer?.(5)}
        className="cursor-pointer"
      >
        <path d={leftSide(11)} fill={podDominant ? "#92400E" : "#065F46"} />
        <path d={rightSide(11)} fill={podDominant ? "#78350F" : "#064E3B"} />
        <path
          d={diamond}
          fill="url(#zfms-bed)"
          stroke={selectedLayer === 5 ? "#FACC15" : podDominant ? "#FBBF24" : "#34D399"}
          strokeWidth={selectedLayer === 5 ? 2.4 : 1.2}
        />
        {/* Porous MOF nanoparticle crystals */}
        {[
          [240, -18], [268, -28], [302, -16], [336, -4], [218, 4],
          [256, 8], [288, 12], [320, 16], [274, 34], [244, 24],
          [310, -32], [192, -4], [362, 2], [282, -4],
        ].map(([cx, cy], idx) => (
          <g key={idx}>
            <polygon
              points={`${cx},${cy - 5} ${cx + 5},${cy} ${cx},${cy + 5} ${cx - 5},${cy}`}
              fill={podDominant ? "#FDE68A" : "#A7F3D0"}
              fillOpacity={0.78}
              stroke={podDominant ? "#F59E0B" : "#10B981"}
              strokeWidth="0.7"
            />
            <circle cx={cx} cy={cy} r="1.3" fill="#FFFFFF" opacity={0.85} />
          </g>
        ))}
        {/* Catalytic pulse halo */}
        <motion.ellipse
          cx="280"
          cy="0"
          rx="95"
          ry="40"
          fill="none"
          stroke={podDominant ? "#FDE047" : "#6EE7B7"}
          strokeWidth="1.4"
          strokeDasharray="4 4"
          animate={{ opacity: [0.35, 0.9, 0.35] }}
          transition={{ duration: 2.2, repeat: Infinity }}
        />

        {/* Zoomed Scientific Magnifier Inset (SEM/MOF Nanoparticle View) */}
        <g transform="translate(68, -12)">
          <line x1="36" y1="6" x2="112" y2="12" stroke={podDominant ? "#F59E0B" : "#10B981"} strokeWidth="1.2" strokeDasharray="3 2" />
          <circle
            cx="0"
            cy="0"
            r="36"
            fill={isDark ? "#0A221C" : "#FFFFFF"}
            stroke={podDominant ? "#F59E0B" : "#059669"}
            strokeWidth="2"
          />
          {/* Octahedral Zn-Fe-MOF crystal lattice inside magnifier */}
          <path
            d="M-18 -8 L0 -20 L18 -8 L18 10 L0 22 L-18 10 Z M0 -20 L0 22 M-18 -8 L18 10 M18 -8 L-18 10"
            stroke={podDominant ? "#D97706" : "#059669"}
            strokeWidth="1.2"
            fill={podDominant ? "rgba(251,191,36,0.18)" : "rgba(16,185,129,0.16)"}
          />
          <circle cx="0" cy="1" r="3.5" fill={podDominant ? "#F59E0B" : "#10B981"} />
          <circle cx="-18" cy="-8" r="2.2" fill="#0EA5A4" />
          <circle cx="18" cy="10" r="2.2" fill="#0EA5A4" />
          <text
            x="0"
            y="49"
            textAnchor="middle"
            fontSize="9.5"
            fontWeight="600"
            fill={podDominant ? "#D97706" : "#059669"}
          >
            {latestKinetics
              ? podDominant
                ? "POD ·OH 抗菌主导"
                : "SOD 清除 ROS 促愈"
              : "暂无动力学评估"}
          </text>
        </g>

      </motion.g>

      {/* ===================== LAYER 4: 4% LACS 水凝胶层 ===================== */}
      <motion.g
        animate={{
          y: offsets[4],
          opacity: layerDimmed(4) ? 0.35 : 1,
        }}
        transition={{ type: "spring", stiffness: 260, damping: 28 }}
        onClick={() => onSelectLayer?.(4)}
        className="cursor-pointer"
      >
        <path d={leftSide(13)} fill="rgba(8, 145, 178, 0.52)" />
        <path d={rightSide(13)} fill="rgba(14, 116, 144, 0.62)" />
        <path
          d={diamond}
          fill="url(#lacs-gel)"
          stroke={selectedLayer === 4 ? "#FACC15" : "#67E8F9"}
          strokeWidth={selectedLayer === 4 ? 2.4 : 1.3}
        />
        {/* Dynamic covalent disulfide (-S-S-) hydrogel network mesh */}
        <g stroke="#CFFAFE" strokeWidth="1" opacity="0.78">
          <path d="M210 -8 Q245 -24 280 -10 T350 -6" fill="none" />
          <path d="M195 6 Q240 -6 280 12 T365 8" fill="none" />
          <path d="M235 28 Q280 14 325 28" fill="none" />
          <path d="M240 -26 L260 12 L295 -18 L322 14" fill="none" strokeDasharray="3 2" />
        </g>
        {/* Drug release spheres pulsing proportionally to LACS release rate */}
        {[
          [242, -12], [280, 0], [318, -8], [262, 18], [302, 20],
        ].map(([cx, cy], idx) => (
          <motion.circle
            key={idx}
            cx={cx}
            cy={cy}
            r="4.5"
            fill="#A5F3FC"
            animate={{ opacity: [lacsGlowOpacity * 0.5, lacsGlowOpacity, lacsGlowOpacity * 0.5], r: [3.6, 5.2, 3.6] }}
            transition={{ duration: 1.8, repeat: Infinity, delay: idx * 0.25 }}
          />
        ))}
      </motion.g>

      {/* ===================== LAYER 3: MXene 柔性传感层 ===================== */}
      <motion.g
        animate={{
          y: offsets[3],
          opacity: layerDimmed(3) ? 0.35 : 1,
        }}
        transition={{ type: "spring", stiffness: 260, damping: 28 }}
        onClick={() => onSelectLayer?.(3)}
        className="cursor-pointer"
      >
        <path d={leftSide(6)} fill="#0F172A" />
        <path d={rightSide(6)} fill="#1E293B" />
        <path
          d={diamond}
          fill="url(#mxene-sheet)"
          stroke={selectedLayer === 3 ? "#FACC15" : "#2DD4BF"}
          strokeWidth={selectedLayer === 3 ? 2.4 : 1.1}
        />
        {/* Interdigitated Electrode (IDE) comb fingers on left quadrant */}
        <g stroke="#2DD4BF" strokeWidth="1.5" strokeLinecap="round" opacity="0.9">
          <path d="M188 -4 L232 -24 M196 0 L240 -20 M204 4 L248 -16 M212 8 L256 -12 M220 12 L264 -8" />
        </g>
        {/* 3-Electrode working carbon rings (Glucose, ROS, pH) */}
        <ellipse cx="292" cy="-22" rx="18" ry="9" fill="none" stroke="#3B82F6" strokeWidth="1.8" />
        <ellipse cx="332" cy="-2" rx="18" ry="9" fill="none" stroke="#818CF8" strokeWidth="1.8" />
        <ellipse cx="288" cy="22" rx="18" ry="9" fill="none" stroke="#14B8A6" strokeWidth="1.8" />
        {/* Reference electrode shared ring */}
        <ellipse cx="246" cy="26" rx="12" ry="6" fill="rgba(234,179,8,0.22)" stroke="#EAB308" strokeWidth="1.4" />
        {/* Live sampling pulse points */}
        {[
          [292, -22, "#60A5FA"],
          [332, -2, "#A5B4FC"],
          [288, 22, "#2DD4BF"],
        ].map(([cx, cy, color], idx) => (
          <motion.circle
            key={idx}
            cx={cx as number}
            cy={cy as number}
            r="3"
            fill={color as string}
            animate={{ opacity: [0.3, 1, 0.3] }}
            transition={{ duration: 1.5, repeat: Infinity, delay: idx * 0.35 }}
          />
        ))}
        {overlays.rawSignals && latestReading ? (
          <g fontSize="8.5" fontFamily="JetBrains Mono, monospace" fill="#5EEAD4">
            <text x="164" y="28">IDE {latestReading.rawIdeImpedanceOhm}Ω</text>
            <text x="314" y="-26">G {latestReading.rawGlucoseNa}nA</text>
            <text x="348" y="14">ROS {latestReading.rawRosDpvNa}nA</text>
            <text x="278" y="42">pH {latestReading.rawPhOcpMv}mV</text>
          </g>
        ) : null}
      </motion.g>

      {/* ===================== LAYER 2: PCB 主控层 ===================== */}
      <motion.g
        animate={{
          y: offsets[2],
          opacity: layerDimmed(2) ? 0.35 : 1,
        }}
        transition={{ type: "spring", stiffness: 260, damping: 28 }}
        onClick={() => onSelectLayer?.(2)}
        className="cursor-pointer"
      >
        <path d={leftSide(9)} fill="#022C22" />
        <path d={rightSide(9)} fill="#064E3B" />
        <path
          d={diamond}
          fill="url(#pcb-mask)"
          stroke={selectedLayer === 2 ? "#FACC15" : "#10B981"}
          strokeWidth={selectedLayer === 2 ? 2.4 : 1.3}
        />
        {/* ENIG Immersion Gold PCB traces */}
        <g stroke="#EAB308" strokeWidth="1.15" fill="none" opacity="0.82">
          <path d="M235 -18 L272 -18 L295 -6 L332 -6" />
          <path d="M210 4 L250 18 L296 18 L345 -2" />
          <path d="M268 -38 L290 -24 L318 -24" />
          <path d="M225 -6 L252 6 L282 6" />
        </g>
        {/* U1: ESP32-S3 Brushed-metal RF Shield Can */}
        <polygon
          points="252,-30 296,-10 264,6 220,-14"
          fill="url(#rf-shield)"
          stroke="#475569"
          strokeWidth="1"
        />
        {/* U2: AD5940 QFN Analog Front-End */}
        <polygon
          points="304,-14 332,-1 312,9 284,-4"
          fill="#1E293B"
          stroke="#EAB308"
          strokeWidth="0.9"
        />
        {/* U8/U9: Dual TMUX1108 Multiplexers */}
        <polygon points="274,10 294,19 282,25 262,16" fill="#0F172A" stroke="#CBD5E1" strokeWidth="0.7" />
        <polygon points="300,18 320,27 308,33 288,24" fill="#0F172A" stroke="#CBD5E1" strokeWidth="0.7" />
        {/* U10: OPA377 pH Buffer & U7: MAX17048 */}
        <polygon points="236,12 250,19 240,24 226,17" fill="#0F172A" stroke="#EAB308" strokeWidth="0.7" />
        <polygon points="282,-42 298,-35 288,-30 272,-37" fill="#0F172A" stroke="#EAB308" strokeWidth="0.7" />
        {/* J1 Type-C & J3 10-pin Header */}
        <polygon points="168,-8 190,-18 202,-12 180,-2" fill="#CBD5E1" stroke="#64748B" strokeWidth="0.9" />
        <polygon points="348,-10 388,8 378,13 338,-5" fill="#1E293B" stroke="#FACC15" strokeWidth="1" />

        {overlays.chipDesignators ? (
          <g fontSize="8" fontFamily="JetBrains Mono, monospace" fontWeight="700" fill="#FEF08A">
            <text x="234" y="-12">U1 ESP32-S3</text>
            <text x="294" y="-2">U2 AD5940</text>
            <text x="266" y="34">U8/U9 TMUX1108</text>
            <text x="210" y="29">U10 OPA377</text>
            <text x="278" y="-44">U7 MAX17048</text>
            <text x="352" y="18">J3 10-Pin</text>
            <text x="155" y="-14">J1 USB-C</text>
          </g>
        ) : null}

      </motion.g>

      {/* ===================== LAYER 1: Parylene 封装层 ===================== */}
      <motion.g
        animate={{
          y: offsets[1],
          opacity: layerDimmed(1) ? 0.35 : 1,
        }}
        transition={{ type: "spring", stiffness: 260, damping: 28 }}
        onClick={() => onSelectLayer?.(1)}
        className="cursor-pointer"
      >
        <path d={leftSide(4)} fill="rgba(204, 251, 241, 0.45)" />
        <path d={rightSide(4)} fill="rgba(153, 246, 228, 0.35)" />
        <path
          d={diamond}
          fill="url(#parylene-top)"
          stroke={selectedLayer === 1 ? "#FACC15" : "#5EEAD4"}
          strokeWidth={selectedLayer === 1 ? 2.4 : 1.4}
        />
        {/* Specular diagonal reflection glint */}
        <path d={diamond} fill="url(#parylene-glint)" />
        {/* Breathable micro-vapor dots */}
        <g fill="#0D9488" opacity="0.28">
          {[230, 260, 290, 320, 245, 275, 305].map((cx, i) => (
            <circle key={i} cx={cx} cy={i % 2 === 0 ? -12 : 12} r="1.4" />
          ))}
        </g>
      </motion.g>

      {/* Fixed callout column: stable vertical pitch prevents overlap in the assembled view. */}
      {overlays.labels ? (
        <g aria-label="贴片五层结构标注">
          {layerLabels.map((label) => {
            const anchorY = labelAnchorY[label.id];
            const startY = offsets[label.id];
            return (
              <g
                key={label.id}
                data-layer-label={label.id}
                opacity={layerDimmed(label.id) ? 0.35 : 1}
                onClick={() => onSelectLayer?.(label.id)}
                className="cursor-pointer"
              >
                <path
                  d={`M 418 ${startY} C 438 ${startY}, 442 ${anchorY}, 462 ${anchorY}`}
                  fill="none"
                  stroke={leaderStroke}
                  strokeWidth="1.2"
                  strokeLinecap="round"
                />
                <circle cx="462" cy={anchorY} r="2.5" fill={label.color} />
                <text
                  x="470"
                  y={anchorY - 2}
                  fontSize="11.5"
                  fontWeight="700"
                  fill={labelInk}
                >
                  {label.title}
                </text>
                <text x="470" y={anchorY + 12} fontSize="9.5" fill={subInk}>
                  {label.subtitle}
                </text>
              </g>
            );
          })}
        </g>
      ) : null}

      {/* Bottom live status strip inside SVG when rawSignals is toggled */}
      {overlays.rawSignals && latestReading ? (
        <g transform="translate(20, 448)">
          <rect
            x="0"
            y="0"
            width="600"
            height="24"
            rx="12"
            fill={isDark ? "rgba(13,40,34,0.85)" : "rgba(236,244,241,0.92)"}
            stroke={isDark ? "rgba(52,211,153,0.3)" : "#D5E6DF"}
          />
          <text
            x="14"
            y="15.5"
            fontSize="9.5"
            fontFamily="JetBrains Mono, monospace"
            fill={labelInk}
          >
            LIVE 20B FRAME #{latestReading.seqNo}: pH {formatMetricValue("ph", latestReading.phValue)} | ROS{" "}
            {formatMetricValue("ros", latestReading.rosUmol)} μmol/L | Glu{" "}
            {formatMetricValue("glucose", latestReading.glucoseMmol)} mmol/L | T{" "}
            {formatMetricValue("temp", latestReading.tempC)}°C | CRC16 OK
          </text>
        </g>
      ) : null}
    </svg>
  );
}
