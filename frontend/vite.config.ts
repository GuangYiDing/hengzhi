import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/** 开发时把 /api 转到 FastAPI。 */
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: false,
        timeout: 300000,
        proxyTimeout: 300000,
      },
    },
  },
});
