import { readFileSync } from "node:fs";
import pg from "pg";
import { config } from "./config.ts";

export const pool = new pg.Pool({ connectionString: config.databaseUrl, max: 10 });

export const DEMO_USERS = [
  { id: "u-alex", username: "alex.member", displayName: "Alex Rivera", role: "member" },
  { id: "u-blake", username: "blake.member", displayName: "Blake Chen", role: "member" },
  { id: "u-casey", username: "casey.reviewer", displayName: "Casey Morgan", role: "reviewer" },
] as const;

export type Role = (typeof DEMO_USERS)[number]["role"];

export async function migrate(): Promise<void> {
  const sql = readFileSync(new URL("./schema.sql", import.meta.url), "utf8");
  // Serialise concurrent boots (several Playwright workers, a rolling deploy).
  const client = await pool.connect();
  try {
    await client.query("SELECT pg_advisory_lock(42)");
    await client.query(sql);
    for (const u of DEMO_USERS) {
      await client.query(
        `INSERT INTO users (id, username, display_name, role) VALUES ($1, $2, $3, $4)
         ON CONFLICT (id) DO NOTHING`,
        [u.id, u.username, u.displayName, u.role],
      );
    }
  } finally {
    await client.query("SELECT pg_advisory_unlock(42)");
    client.release();
  }
}
