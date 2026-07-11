import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { closeDb, pool } from "./db.js";

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function migrationDirectory(): Promise<string> {
  const candidates = [
    path.resolve(process.cwd(), "db/migrations"),
    path.resolve(process.cwd(), "../../db/migrations"),
    path.resolve(process.cwd(), "../../../db/migrations")
  ];

  for (const candidate of candidates) {
    try {
      await readdir(candidate);
      return candidate;
    } catch {
      continue;
    }
  }

  throw new Error(`Could not find db/migrations from ${process.cwd()}`);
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
  const migrationsDir = await migrationDirectory();
  const files = (await readdir(migrationsDir)).filter((file) => file.endsWith(".sql")).sort();

  await waitForDatabase();

  await pool.query(`
    CREATE TABLE IF NOT EXISTS schema_migrations (
      filename text PRIMARY KEY,
      applied_at timestamptz NOT NULL DEFAULT now()
    )
  `);

  for (const file of files) {
    const existing = await pool.query("SELECT filename FROM schema_migrations WHERE filename = $1", [file]);
    if (existing.rowCount) {
      continue;
    }

    const sql = await readFile(path.join(migrationsDir, file), "utf8");
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      await client.query(sql);
      await client.query("INSERT INTO schema_migrations (filename) VALUES ($1)", [file]);
      await client.query("COMMIT");
      console.log(`Applied ${file}`);
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    } finally {
      client.release();
    }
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
