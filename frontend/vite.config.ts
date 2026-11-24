import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, searchForWorkspaceRoot } from "vite";

const api = "http://127.0.0.1:8787";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // `../contracts` 是前后端**唯一**的共享面（职业→产物契约）。
    // 它被 `src/features/canvas/workflowContracts.ts` 在构建期 import；
    // 其余一切都在 `frontend/` 之内 —— 前端不读后端源码。
    fs: { allow: [searchForWorkspaceRoot("."), "../contracts"] },
    proxy: {
      // Keep the browser authority for the local APIs' same-origin checks.
      "/v1/settings": { target: api, changeOrigin: false },
      "/v1/previs": { target: api, changeOrigin: false },
      "/v1": api,
      "/healthz": api,
    },
  },
});
