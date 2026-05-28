import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#1e293b",
        muted: "#64748b",
        line: "#cbd5e1",
        paper: "#ffffff",
        accent: "#13227a",
        amber: "#b26a22",
      },
      boxShadow: {
        soft: "0 12px 32px rgba(31, 35, 40, 0.08)",
      },
    },
  },
  plugins: [],
} satisfies Config;
