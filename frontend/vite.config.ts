import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  build: { target: "es2022", assetsInlineLimit: 0 },
  server: { port: 5173, proxy: { "/api": { target: process.env.NEXUS_API ?? "http://127.0.0.1:8000", changeOrigin: false } } },
  test: { environment: "jsdom", include: ["tests/**/*.test.{ts,tsx}"] },
});
