// Paquete autónomo (JS + CSS) que usa el exportador de PNG del servidor.
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  publicDir: false,
  define: { "process.env.NODE_ENV": '"production"' },
  build: {
    outDir: "../src/marketpilot/creative/web",
    emptyOutDir: true,
    lib: { entry: "src/creative/render-entry.tsx", formats: ["iife"], name: "mpPiece", fileName: () => "render.js", cssFileName: "render" },
  },
});
