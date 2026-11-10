import { it } from "node:test";
import assert from "node:assert/strict";

it("keeps the API running when the database drops an idle connection", async () => {
  process.env.DATABASE_URL ??= "postgresql://nobody@127.0.0.1:1/none";
  const { pool } = await import("./db.js");
  assert.ok(pool.listenerCount("error") > 0, "the pool listens for dropped connections");
  const warnings: unknown[] = [], warn = console.warn;
  console.warn = (...args: unknown[]) => { warnings.push(args[0]); };
  try {
    const terminated = Object.assign(new Error("terminating connection due to administrator command"), { code: "57P01" });
    assert.doesNotThrow(() => pool.emit("error", terminated, undefined as never));
    assert.match(String(warnings[0]), /57P01/);
  } finally {
    console.warn = warn;
    await pool.end();
  }
});
