import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "GAMEOPS_");
  const target = process.env.GAMEOPS_API_TARGET || env.GAMEOPS_API_TARGET || "http://127.0.0.1:8000";
  const proxy = Object.fromEntries(["/health", "/ready", "/openapi.json", "/api/v1"].map(
    (path) => [path, { target, changeOrigin: true }],
  ));

  return {
    plugins: [react(), tailwindcss()],
    server: { proxy },
    preview: { proxy },
    test: {
      environment: "jsdom",
      include: ["tests/**/*.test.{ts,tsx}"],
      setupFiles: ["./tests/setup.ts"],
      restoreMocks: true,
    },
  };
});
