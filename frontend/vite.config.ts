import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The page calls /api and /media, and plays shared videos from /shared, on its own address;
// Vite passes them on to Django. The Host header is kept as the page's own, so Django's CSRF
// check sees the request come from the same place as its Origin header, as it does behind
// Caddy.
const apiTarget = process.env.API_TARGET ?? "http://localhost:8000";
const toDjango = { target: apiTarget, changeOrigin: false };

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
  },
  server: {
    proxy: {
      "/api": toDjango,
      "/media": toDjango,
      "/shared": toDjango,
    },
  },
});
