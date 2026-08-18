import { readFile } from "node:fs/promises";
import { closeDb, pool } from "./db.js";

async function main(): Promise<void> {
  const sql = await readFile(
    new URL("../../../ops/database/provision-runtime-access.sql", import.meta.url),
    "utf8"
  );
  const client = await pool.connect();
  try {
    await client.query(sql);
  } finally {
    client.release();
  }
  console.log("Reconciled climbing_runtime database access.");
}

main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
