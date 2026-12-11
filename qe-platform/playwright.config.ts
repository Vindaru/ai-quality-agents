import { defineConfig, devices } from "@playwright/test";

const PORT = Number(process.env.QE_PORT ?? 3100);
const BASE_URL = process.env.CAREFLOW_BASE_URL ?? `http://localhost:${PORT}`;
const CI = !!process.env.CI;
// Set CAREFLOW_BASE_URL to test a deployed environment: Playwright then does not start the app itself.
const EXTERNAL = !!process.env.CAREFLOW_BASE_URL;

/**
 * Projects, smallest first:
 *   setup    signs each persona in once through the real OIDC UI flow and saves storageState
 *   api      REST, auth-boundary and database checks; no browser
 *   chromium UI tests (hand-written + Forge-generated) on desktop Chrome
 *   mobile   the @mobile subset on a Pixel 7 viewport
 */
export default defineConfig({
  testDir: "qa/tests",
  outputDir: "test-results",
  fullyParallel: true,
  forbidOnly: CI,
  retries: CI ? 1 : 0, // one retry, so a pass-on-retry is visible as "flaky" instead of hidden
  workers: CI ? 2 : undefined,
  timeout: 30_000,
  expect: { timeout: 5_000 },
  reporter: [
    ["list"],
    ["html", { outputFolder: "playwright-report", open: "never" }],
    ["json", { outputFile: "reports/qe/playwright-results.json" }],
    ["junit", { outputFile: "reports/qe/junit.xml" }],
  ],
  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure", // full trace (DOM, network, console) only for failures
    screenshot: "only-on-failure",
    actionTimeout: 10_000, // a missing element fails in 10 s with a clear locator error, not a 30 s test timeout
    extraHTTPHeaders: { "X-Requested-By": "playwright" },
  },
  projects: [
    { name: "setup", testMatch: /setup\/.*\.setup\.ts/ },
    { name: "api", testMatch: /(api|security|db)\/.*\.spec\.ts/ },
    {
      name: "chromium",
      testMatch: /(ui|generated)\/.*\.spec\.ts/,
      dependencies: ["setup"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "mobile",
      testMatch: /ui\/.*\.spec\.ts/,
      grep: /@mobile/,
      dependencies: ["setup"],
      use: { ...devices["Pixel 7"] },
    },
  ],
  webServer: EXTERNAL ? undefined : {
    command: "npx vite build --logLevel warn && npx tsx app/server/index.ts",
    url: `${BASE_URL}/api/health`,
    reuseExistingServer: !CI,
    timeout: 60_000,
    env: {
      PORT: String(PORT),
      CAREFLOW_BASE_URL: BASE_URL,
      CAREFLOW_UI_VARIANT: process.env.CAREFLOW_UI_VARIANT ?? "v1",
      CAREFLOW_FAULT: process.env.CAREFLOW_FAULT ?? "",
      CAREFLOW_STREAM_DELAY_MS: "5",
    },
  },
});
