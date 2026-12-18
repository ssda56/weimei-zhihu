/**
 * Minimal 12h SVG Sparkline with explicit gap breaks (never bridges null/INVALID points).
 */
export function SparklineSvg({
  values,
  color,
  width = 120,
  height = 28,
}: {
  values: (number | null)[];
  color: string;
  width?: number;
  height?: number;
}) {
  const numeric = values.filter((v): v is number => v !== null && !Number.isNaN(v));
  if (numeric.length < 2) {
    return (
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
        <line
          x1={2}
          y1={height / 2}
          x2={width - 2}
          y2={height / 2}
          stroke="#CBD5E1"
          strokeDasharray="3 3"
          strokeWidth={1.2}
        />
      </svg>
    );
  }

  const min = Math.min(...numeric);
  const max = Math.max(...numeric);
  const span = max - min || 1;
  const padY = 3;

  const segments: string[] = [];
  let current: string[] = [];

  values.forEach((v, idx) => {
    if (v === null || Number.isNaN(v)) {
      if (current.length > 0) {
        segments.push(current.join(" "));
        current = [];
      }
      return;
    }
    const x = 2 + (idx / Math.max(1, values.length - 1)) * (width - 4);
    const y = padY + (1 - (v - min) / span) * (height - padY * 2);
    current.push(`${current.length === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`);
  });
  if (current.length > 0) {
    segments.push(current.join(" "));
  }

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="overflow-visible"
      aria-label="12小时趋势迷你图"
    >
      {segments.map((d, i) => (
        <path
          key={i}
          d={d}
          fill="none"
          stroke={color}
          strokeWidth={1.75}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      ))}
    </svg>
  );
}
