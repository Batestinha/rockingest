import "dotenv/config";
import { closeDb, pool } from "./db.js";
import { importRuntimeSettingsFromEnv } from "./runtimeSettings.js";

async function main(): Promise<void> {
  const entries = await importRuntimeSettingsFromEnv(pool);
  console.log(`Imported ${entries.length} runtime setting(s) from environment.`);
  if (!entries.length) {
    console.log("No runtime config environment values were present; DB defaults remain in effect.");
  }
}

main()
  .catch((error) => {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
