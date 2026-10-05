import {readFile} from "node:fs/promises";
import {migrateRoutingSnapshot} from "./nativeRoutingMigration.js";
import { closeDb, pool } from "./db.js";
import {
  findMigrationDirectory,
  runMigrationLedger
} from "./migrationLedger.js";

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForDatabase(): Promise<void> {
  const attempts = 30;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      await pool.query("SELECT 1");
      return;
    } catch (error) {
      if (attempt === attempts) {
        throw error;
      }
      console.log(`Database is not ready yet; retrying ${attempt}/${attempts}`);
      await sleep(1000);
    }
  }
}

async function main(): Promise<void> {
  const migrationsDir = await findMigrationDirectory();
  const migrationCeiling = process.env.ROCKINGEST_MIGRATION_CEILING;

  await waitForDatabase();

  const lockClient = await pool.connect();
  try {
    const migrationClient = await pool.connect();
    try {
      if(process.env.ROCKINGEST_ROUTING_SNAPSHOT_FILE){
        const raw=JSON.parse(await readFile(process.env.ROCKINGEST_ROUTING_SNAPSHOT_FILE,'utf8'));
        if(!raw.alreadyMigrated)await migrationClient.query("SELECT set_config('rockingest.native_routing_snapshot',$1,false)",[JSON.stringify(migrateRoutingSnapshot(raw))]);
      }
      await runMigrationLedger(lockClient, migrationClient, migrationsDir, {
        maximumFilename: migrationCeiling,
        onApplied(filename) {
          console.log(`Applied ${filename}`);
        }
      });
    } finally {
      migrationClient.release();
    }
  } finally {
    lockClient.release();
  }
}

main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
