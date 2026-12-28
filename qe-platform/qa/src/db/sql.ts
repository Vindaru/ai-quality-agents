import pg from "pg";
import { DATABASE_URL } from "../env.ts";

/**
 * Read-only access to the application database, so tests can confirm what the
 * application actually wrote (not just what the API said it wrote).
 * Always parameterised: test code follows the same SQL-injection rules as app code.
 */
export class Db {
  private readonly pool = new pg.Pool({ connectionString: DATABASE_URL, max: 2 });

  async rows<T extends pg.QueryResultRow>(sql: string, params: unknown[] = []): Promise<T[]> {
    return (await this.pool.query<T>(sql, params)).rows;
  }

  async one<T extends pg.QueryResultRow>(sql: string, params: unknown[] = []): Promise<T> {
    const rows = await this.rows<T>(sql, params);
    if (rows.length !== 1) throw new Error(`expected exactly one row, got ${rows.length}: ${sql}`);
    return rows[0]!;
  }

  async close() {
    await this.pool.end();
  }
}
