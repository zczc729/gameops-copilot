import { defineConfig } from "@playwright/test";

const port = 4179;
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  reporter: "list",
  retries: 0,
  use: {
    baseURL,
    viewport: { width: 1440, height: 1000 },
    locale: "ko-KR",
    timezoneId: "America/Los_Angeles",
    reducedMotion: "reduce",
    channel: process.env.PLAYWRIGHT_CHROME === "1" ? "chrome" : undefined,
    trace: "retain-on-failure",
  },
  webServer: {
    command: `npm run preview -- --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL,
    reuseExistingServer: false,
    env: { GAMEOPS_API_TARGET: "http://127.0.0.1:1" },
  },
});
