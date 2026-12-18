import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "var(--bg-canvas)",
        surface: "var(--bg-surface)",
        subtle: "var(--bg-subtle)",
        hairline: "var(--border-hairline)",
        ink: {
          primary: "var(--ink-primary)",
          secondary: "var(--ink-secondary)",
        },
        brand: {
          DEFAULT: "var(--brand-emerald)",
          bright: "var(--brand-emerald-bright)",
          soft: "var(--brand-emerald-soft)",
        },
        teal: {
          clinical: "var(--accent-teal)",
        },
      },
      fontFamily: {
        sans: ["Inter", '"Noto Sans SC"', '"PingFang SC"', '"Microsoft YaHei"', "sans-serif"],
        mono: ['"JetBrains Mono"', '"Fira Code"', "monospace"],
      },
      boxShadow: {
        clinical: "0 4px 20px rgba(15, 41, 34, 0.045)",
      },
    },
  },
  plugins: [],
};

export default config;
