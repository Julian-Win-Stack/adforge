import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// The page calls /api and /media, and plays shared videos from /shared, on its own address;
// Vite passes them on to Django. The Host header is kept as the page's own, so Django's CSRF
// check sees the request come from the same place as its Origin header, as it does behind
// Caddy.
const apiTarget = process.env.API_TARGET ?? "http://localhost:8000";
const toDjango = { target: apiTarget, changeOrigin: false };

// Each build gets its own version (issue #1581): APP_VERSION when the deploy sets one, else
// the build's time. It goes into the bundle and into /version.json beside index.html, which
// an open tab reads to learn that a newer build is served (src/newVersion.ts).
const appVersion = process.env.APP_VERSION || new Date().toISOString();

function versionFile(): Plugin {
  return {
    name: "adforge-version-file",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "version.json",
        source: JSON.stringify({ version: appVersion }),
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), versionFile()],
  define: { __APP_VERSION__: JSON.stringify(appVersion) },
  test: {
    environment: "jsdom",
    setupFiles: ["src/testSetup.ts"],
  },
  server: {
    proxy: {
      "/api": toDjango,
      "/media": toDjango,
      "/shared": toDjango,
    },
  },
});
