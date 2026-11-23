import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, searchForWorkspaceRoot } from "vite";

const api = "http://127.0.0.1:8787";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    fs: { allow: [searchForWorkspaceRoot("."), "../src/little_crew/runtime/workflow_contracts.json"] },
    proxy: {
      // Keep the browser authority for the local APIs' same-origin checks.
      "/v1/settings": { target: api, changeOrigin: false },
      "/v1/previs": { target: api, changeOrigin: false },
      "/v1": api,
      "/healthz": api,
    },
  },
});
