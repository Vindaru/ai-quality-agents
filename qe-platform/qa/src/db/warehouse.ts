import { Db } from "./sql.ts";

export interface RequestFact {
  request_number: string;
  procedure_code: string;
  cost_band: string;
  urgency: string;
  status: string;
  member_hash: string;
  decision_hours: string;
}

/**
 * The analytics warehouse behind an interface. Locally and in CI it is the
 * `analytics` schema in Postgres; against a shared environment it is Snowflake
 * (WAREHOUSE=snowflake). The SQL is plain ANSI so both run it unchanged.
 */
export interface Warehouse {
  factsFor(requestNumber: string): Promise<RequestFact[]>;
  close(): Promise<void>;
}

const FACTS_SQL = `SELECT request_number, procedure_code, cost_band, urgency, status, member_hash,
                          CAST(decision_hours AS VARCHAR(20)) AS decision_hours
                   FROM analytics.request_facts WHERE request_number = ?`;

export class PostgresWarehouse implements Warehouse {
  private readonly db = new Db();
  factsFor(requestNumber: string) {
    return this.db.rows<RequestFact & Record<string, unknown>>(FACTS_SQL.replace("?", "$1"), [requestNumber]);
  }
  close() {
    return this.db.close();
  }
}

/**
 * Snowflake adapter. Needs the optional `snowflake-sdk` package and SNOWFLAKE_*
 * variables (account, user, role, warehouse, database; key-pair auth). Kept out
 * of the default install so local runs need no cloud account.
 */
export class SnowflakeWarehouse implements Warehouse {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  private connection: any;

  private async connect() {
    if (this.connection) return this.connection;
    const sdkName = "snowflake-sdk";
    const sdk = await import(sdkName).catch(() => {
      throw new Error("WAREHOUSE=snowflake needs `npm i snowflake-sdk` and SNOWFLAKE_* variables");
    });
    const conn = sdk.createConnection({
      account: process.env.SNOWFLAKE_ACCOUNT,
      username: process.env.SNOWFLAKE_USER,
      authenticator: "SNOWFLAKE_JWT",
      privateKeyPath: process.env.SNOWFLAKE_PRIVATE_KEY_PATH,
      role: process.env.SNOWFLAKE_ROLE,
      warehouse: process.env.SNOWFLAKE_WAREHOUSE,
      database: process.env.SNOWFLAKE_DATABASE,
    });
    await new Promise<void>((resolve, reject) => conn.connect((err: Error | undefined) => (err ? reject(err) : resolve())));
    this.connection = conn;
    return conn;
  }

  async factsFor(requestNumber: string): Promise<RequestFact[]> {
    const conn = await this.connect();
    return new Promise((resolve, reject) =>
      conn.execute({
        sqlText: FACTS_SQL,
        binds: [requestNumber],
        complete: (err: Error | undefined, _stmt: unknown, rows: Record<string, unknown>[]) =>
          err ? reject(err) : resolve(rows.map((r) => Object.fromEntries(Object.entries(r).map(([k, v]) => [k.toLowerCase(), v])) as unknown as RequestFact)),
      }),
    );
  }

  async close() {
    if (this.connection) await new Promise((r) => this.connection.destroy(r));
  }
}

export function warehouseFromEnv(): Warehouse {
  return process.env.WAREHOUSE === "snowflake" ? new SnowflakeWarehouse() : new PostgresWarehouse();
}
