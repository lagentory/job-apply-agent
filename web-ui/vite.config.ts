/// <reference types="vitest/config" />
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app is served by FastAPI at /app (src/jobagent/web/app.py); the build goes into the Python package.
// `npm run dev` sends API calls to the running web app: JOBAGENT_API, default http://127.0.0.1:8765
// (the sandbox, scripts/ui_sandbox.py, is http://127.0.0.1:8799).
const api = process.env.JOBAGENT_API || "http://127.0.0.1:8765";

export default defineConfig({
  base: "/app/",
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  build: { outDir: "../src/jobagent/web/spa", emptyOutDir: true, chunkSizeWarningLimit: 1200 },
  server: {
    port: 5173,
    proxy: { "/api": api, "/files": api },
  },
  test: { environment: "jsdom", setupFiles: ["./src/test/setup.ts"], css: false },
});
