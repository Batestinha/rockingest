import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  acquireHeavyJobLease,
  GLOBAL_HEAVY_JOB_ADVISORY_LOCK,
  heavyJobPressureReason,
  readHostPressure
} from "./heavyJobLease.js";

test("global heavy work uses exact pressure thresholds", () => {
  assert.equal(heavyJobPressureReason({ loadOne: 5.99, memoryAvailableMb: 1536 }), null);
  assert.equal(heavyJobPressureReason({ loadOne: 6, memoryAvailableMb: 4096 }), "host_load_not_below_6");
  assert.equal(heavyJobPressureReason({ loadOne: 0.1, memoryAvailableMb: 1535 }), "memory_available_below_1536mb");
});

test("host pressure reads MemAvailable, not free memory", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-pressure-"));
  try {
    await writeFile(path.join(root, "loadavg"), "1.25 2.0 3.0 1/1 1\n");
    await writeFile(path.join(root, "meminfo"), "MemFree: 1 kB\nMemAvailable: 1572864 kB\n");
    assert.deepEqual(await readHostPressure({
      loadavgPath: path.join(root, "loadavg"),
      meminfoPath: path.join(root, "meminfo")
    }), { loadOne: 1.25, memoryAvailableMb: 1536 });
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("failed lease audit releases the acquired session lock before pooling the connection", async () => {
  const events: string[] = [];
  const client = {
    async query(sql: string) {
      if (sql.includes("pg_try_advisory_lock")) {
        events.push("lock");
        return { rows: [{ acquired: true }] };
      }
      if (sql.includes("INSERT INTO heavy_job_attempts")) {
        events.push("audit-failed");
        throw new Error("audit unavailable");
      }
      if (sql.includes("pg_advisory_unlock")) {
        events.push(`unlock:${GLOBAL_HEAVY_JOB_ADVISORY_LOCK}`);
        return { rows: [{ pg_advisory_unlock: true }] };
      }
      throw new Error(`Unexpected query: ${sql}`);
    },
    release() {
      events.push("release");
    }
  };
  const database = {
    async connect() {
      return client;
    }
  };

  await assert.rejects(
    acquireHeavyJobLease({
      database: database as never,
      workload: "candidate_review",
      runId: "00000000-0000-4000-8000-000000000001",
      pressure: { loadOne: 1, memoryAvailableMb: 2048 }
    }),
    /audit unavailable/u
  );
  assert.deepEqual(events, [
    "lock",
    "audit-failed",
    `unlock:${GLOBAL_HEAVY_JOB_ADVISORY_LOCK}`,
    "release"
  ]);
});

test("a busy global lease defers targeted repair under its own workload label", async () => {
  const events: Array<{ sql: string; values: unknown[] }> = [];
  let released = false;
  const client = {
    async query(sql: string, values: unknown[] = []) {
      events.push({ sql, values });
      if (sql.includes("pg_try_advisory_lock")) return { rows: [{ acquired: false }] };
      if (sql.includes("INSERT INTO heavy_job_attempts")) return { rows: [] };
      throw new Error(`Unexpected query: ${sql}`);
    },
    release() { released = true; }
  };
  const database = { async connect() { return client; } };

  const lease = await acquireHeavyJobLease({
    database: database as never,
    workload: "targeted_repair",
    runId: "00000000-0000-4000-8000-000000000002",
    pressure: { loadOne: 1, memoryAvailableMb: 2048 }
  });

  assert.equal(lease, null);
  assert.equal(released, true);
  const audit = events.find((event) => event.sql.includes("INSERT INTO heavy_job_attempts"));
  assert.equal(audit?.values[0], "targeted_repair");
  assert.equal(audit?.values[2], 1);
  assert.equal(audit?.values[3], 2048);
});
