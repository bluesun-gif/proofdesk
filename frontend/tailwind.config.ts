import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["var(--font-sans)", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      colors: {
        canvas: "var(--pd-canvas)",
        surface: "var(--pd-surface)",
        well: "var(--pd-well)",
        ink: "var(--pd-ink)",
        muted: "var(--pd-muted)",
        border: "var(--pd-border)",
        cobalt: "var(--pd-cobalt)",
      },
    },
  },
  plugins: [],
};

export default config;
