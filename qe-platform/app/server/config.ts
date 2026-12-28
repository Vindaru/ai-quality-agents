// All runtime configuration in one place, read from the environment once.
const port = Number(process.env.PORT ?? 3000);

export const config = {
  port,
  baseUrl: process.env.CAREFLOW_BASE_URL ?? `http://localhost:${port}`,
  databaseUrl:
    process.env.DATABASE_URL ?? "postgres://careflow:careflow@localhost:5433/careflow",
  // Synthetic demo users share one password. It only exists in local and CI
  // databases that are created and thrown away per run.
  demoPassword: process.env.CAREFLOW_DEMO_PASSWORD ?? "careflow-demo",
  accessTokenTtlSeconds: Number(process.env.CAREFLOW_TOKEN_TTL ?? 900),
  streamDelayMs: Number(process.env.CAREFLOW_STREAM_DELAY_MS ?? 15),
  // Change simulators used to exercise the self-healing agent:
  //   CAREFLOW_UI_VARIANT=v2           a harmless UI copy change (button relabelled)
  //   CAREFLOW_FAULT=approve-status    a real product bug (approve stores "denied")
  uiVariant: process.env.CAREFLOW_UI_VARIANT ?? "v1",
  fault: process.env.CAREFLOW_FAULT ?? "",
  memberHashSalt: process.env.CAREFLOW_HASH_SALT ?? "local-salt",
} as const;
