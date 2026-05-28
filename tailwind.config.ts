import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#1f2328",
        muted: "#626b74",
        line: "#d8ddd9",
        paper: "#fbfbf8",
        accent: "#1f6f68",
        amber: "#b26a22",
      },
      boxShadow: {
        soft: "0 12px 32px rgba(31, 35, 40, 0.08)",
      },
    },
  },
  plugins: [],
} satisfies Config;
