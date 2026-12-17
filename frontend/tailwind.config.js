/** @type {import('tailwindcss').Config} */
// MI-RA CaptureX theme: deep blue-grey surfaces, brand blue/orange from the hummingbird logo.
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        surface: { 0: "#0c0e12", 1: "#13161c", 2: "#1a1e26", 3: "#242a34" },
        line: { DEFAULT: "#232833", strong: "#363d4a" },
        ink: { DEFAULT: "#e7e9ee", muted: "#a0a7b5", faint: "#6c7483" },
        // Status colours are reserved for state and always shown with an icon and a label.
        good: "#0aac23",
        warning: "#fbb315",
        serious: "#f18a59",
        critical: "#dc3c3d",
        accent: "#4f8ff7",
        brand: { blue: "#2f6fe4", sky: "#4f8ff7", orange: "#f26a2e" },
      },
      fontFamily: {
        sans: ["Inter", "Segoe UI Variable", "Segoe UI", "system-ui", "-apple-system", "Roboto", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
      },
      boxShadow: {
        card: "0 1px 0 0 rgba(255,255,255,0.03) inset, 0 1px 2px rgba(0,0,0,0.35)",
        glow: "0 0 0 1px rgba(79,143,247,0.35), 0 8px 30px -8px rgba(47,111,228,0.45)",
      },
    },
  },
  plugins: [],
};
