import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// 本机 5173 端口常被其它项目占用，前端固定使用 5174。
// 后端地址优先取 .env / .env.local 中的 VITE_API_TARGET，其次取进程环境变量，最后回落到 8000。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.VITE_API_TARGET || process.env.VITE_API_TARGET || "http://127.0.0.1:8000";

  return {
    plugins: [react()],
    server: {
      port: 5174,
      host: true,
      proxy: {
        "/api": { target: apiTarget, changeOrigin: true },
        "/healthz": { target: apiTarget, changeOrigin: true },
      },
    },
    build: {
      outDir: "dist",
      chunkSizeWarningLimit: 1600,
    },
  };
});
