import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";

const { parseDatabaseConfig } = await import("./databaseConfig.js");

test("database utilities require only their database URL", () => {
  const databaseUrl = "postgres://migrator:secret@database:5432/climbing_guide_ingest";
  assert.deepEqual(parseDatabaseConfig({ DATABASE_URL: databaseUrl }), {
    DATABASE_URL: databaseUrl
  });
});

test("database utilities reject a missing or empty database URL", () => {
  assert.throws(() => parseDatabaseConfig({}), /DATABASE_URL/u);
  assert.throws(() => parseDatabaseConfig({ DATABASE_URL: "" }), /DATABASE_URL/u);
});
