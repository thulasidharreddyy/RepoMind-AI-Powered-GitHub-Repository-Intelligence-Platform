/** @type {import('tailwindcss').Config} */
module.exports = {
  // Tell Tailwind which files contain class names.
  // It scans these files at build time and removes unused CSS.
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  // Dark mode via a class on <html> element (toggled by our theme context)
  darkMode: "class",
  theme: {
    extend: {
      // RepoMind design system — consistent colors throughout the app
      colors: {
        // Primary brand color
        brand: {
          50:  "#eff6ff",
          100: "#dbeafe",
          200: "#bfdbfe",
          300: "#c3fa86",
          400: "#b5fa65",
          500: "#3b82f6",
          600: "#367718",
          700: "#275c13",
          800: "#1e40af",
          900: "#1e3a8a",
          950: "#172554",
        },
        // Neutral surface colors
        surface: {
          50:  "#f8fafc",
          100: "#f1f5f9",
          200: "#e2e8f0",
          300: "#cbd5e1",
          400: "#94a3b8",
          500: "#64748b",
          600: "#475569",
          700: "#35393e",
          800: "#202326",
          900: "#151719",
          950: "#0d0e10",
        },
      },
      fontFamily: {
        sans: ["Manrope", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["JetBrains Mono", "Fira Code", "ui-monospace", "monospace"],
      },
      animation: {
        "fade-in": "fadeIn 0.2s ease-in-out",
        "slide-up": "slideUp 0.3s ease-out",
        "pulse-slow": "pulse 3s cubic-bezier(0.4, 0, 0.6, 1) infinite",
      },
      keyframes: {
        fadeIn: {
          "0%": { opacity: "0" },
          "100%": { opacity: "1" },
        },
        slideUp: {
          "0%": { transform: "translateY(10px)", opacity: "0" },
          "100%": { transform: "translateY(0)", opacity: "1" },
        },
      },
    },
  },
  plugins: [],
}
