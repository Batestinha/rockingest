import { readFile } from "node:fs/promises";
import { closeDb, pool } from "./db.js";

async function main(): Promise<void> {
  const cutoverPhase = process.env.ROCKINGEST_CUTOVER_PHASE ?? "api_control_retirement";
  if (cutoverPhase !== "subscription_additive" && cutoverPhase !== "api_control_retirement" && cutoverPhase !== "local_parser_releases" && cutoverPhase !== "evidence_review") {
    throw new Error("ROCKINGEST_CUTOVER_PHASE is invalid");
  }
  const sql = await readFile(
    new URL("../../../ops/database/provision-runtime-access.sql", import.meta.url),
    "utf8"
  );
  const client = await pool.connect();
  try {
    await client.query("SELECT set_config('rockingest.cutover_phase', $1, false)", [cutoverPhase]);
    await client.query(sql);
  } finally {
    client.release();
  }
  console.log("Reconciled Rockingest application database role access.");
}

main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
