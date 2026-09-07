import assert from "node:assert/strict";
import pg from "pg";
import {
  assertStrictMigrationLedgerMetadata,
  findMigrationDirectory,
  inspectMigrationLedger,
  loadMigrationFiles,
  validateMigrationLedgerRows
} from "/app/apps/api/dist/migrationLedger.js";

const databaseUrl = process.env.DATABASE_URL;
if (!databaseUrl) {
  throw new Error("DATABASE_URL is required");
}

const pool = new pg.Pool({ connectionString: databaseUrl, max: 1 });
const client = await pool.connect();
try {
  const migrationDirectory = await findMigrationDirectory("/app");
  const files = await loadMigrationFiles(migrationDirectory);
  assert.equal(files.length, 29, "the rehearsed release must contain exactly 29 migrations");
  const inspection = await inspectMigrationLedger(client);
  assert.equal(inspection.exists, true, "the restored migration ledger must already exist");
  assertStrictMigrationLedgerMetadata(inspection);
  assert.equal(inspection.rows.length, files.length, "the restored ledger must contain every receipt");
  const applied = validateMigrationLedgerRows(files, inspection.rows);
  assert.deepEqual(applied, files.map((file) => file.filename));
  process.stdout.write(`verified ${applied.length} exact restored migration receipts\n`);
} finally {
  client.release();
  await pool.end();
}
