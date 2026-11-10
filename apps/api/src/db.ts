import pg from "pg";
import { databaseConfig } from "./databaseConfig.js";
import {workflowPool} from './workflow.js';

const { Pool } = pg;

export const pool = workflowPool(new Pool({
  connectionString: databaseConfig.DATABASE_URL
}));
// An idle connection the server drops (a database restart, an administrator's terminate) is an 'error' on the pool;
// without a listener it ends the process. The pool discards that client and the next query opens a new one.
pool.on("error", (error) => {
  console.warn(JSON.stringify({ event: "database_idle_connection_lost", code: (error as { code?: string }).code ?? null, message: error.message }));
});

export async function closeDb(): Promise<void> {
  await pool.end();
}
