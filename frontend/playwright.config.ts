import { defineConfig } from "@playwright/test";

// Chaque projet a son propre serveur, donc ses propres données : ils peuvent tourner en même temps.
const python = process.env.NEXUS_PYTHON ?? (process.platform === "win32" ? "..\\.venv\\Scripts\\python.exe" : "../.venv/bin/python");
const channel = process.env.NEXUS_BROWSER ?? (process.platform === "win32" ? "msedge" : undefined);
const server = (port: number) => ({ command: `${python} -W ignore ../tests/e2e_server.py ${port}`, url: `http://127.0.0.1:${port}/api/health`, reuseExistingServer: false });
export default defineConfig({
  testDir: "e2e", workers: 2, fullyParallel: true, timeout: 40_000,
  reporter: [["list"], ["json", { outputFile: "test-results/e2e.json" }]],
  use: { locale: "fr-FR", channel, actionTimeout: 6_000, screenshot: "only-on-failure" },
  webServer: [server(8011), server(8012)],
  projects: [
    { name: "parcours", use: { baseURL: "http://127.0.0.1:8011", viewport: { width: 1440, height: 900 } }, testMatch: "app.spec.ts" },
    { name: "compte", use: { baseURL: "http://127.0.0.1:8012" }, testMatch: "account.setup.ts" },
    { name: "affichage", use: { baseURL: "http://127.0.0.1:8012", viewport: { width: 1440, height: 900 } }, testMatch: "views.spec.ts", dependencies: ["compte"] },
  ],
});
