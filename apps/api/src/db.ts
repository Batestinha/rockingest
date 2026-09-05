import pg from "pg";
import { databaseConfig } from "./databaseConfig.js";

const { Pool } = pg;

export const pool = new Pool({
  connectionString: databaseConfig.DATABASE_URL
});

export async function closeDb(): Promise<void> {
  await pool.end();
}
