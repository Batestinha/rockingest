import pg from "pg";
import { databaseConfig } from "./databaseConfig.js";
import {workflowPool} from './workflow.js';

const { Pool } = pg;

export const pool = workflowPool(new Pool({
  connectionString: databaseConfig.DATABASE_URL
}));

export async function closeDb(): Promise<void> {
  await pool.end();
}
