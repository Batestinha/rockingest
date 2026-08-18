import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import type { PoolClient } from "pg";
import { adoptionCliInternals } from "./adoptMigrationLedger.js";
import {
  applyMigrationAdoption,
  migrationAdoptionAcknowledgement,
  migrationAdoptionAction,
  migrationAdoptionApprovalAction,
  parseMigrationAdoptionApproval,
  parseMigrationAdoptionPlan,
  type MigrationAdoptionApproval,
  type MigrationAdoptionPlan
} from "./migrationAdoption.js";
import { canonicalJson, sha256Hex } from "./migrationLedger.js";

const migrationSha256 = "0".repeat(64);

function planForDatabase(databaseName: string, databaseOid: string): MigrationAdoptionPlan {
  const database = {
    databaseName,
    databaseOid,
    serverVersionNumber: "170005",
    systemIdentifier: "7529928123456789012"
  };
  const manifest = {
    files: [
      {
        filename: "001_initial.sql",
        position: 1,
        sha256: migrationSha256,
        size: 123
      }
    ],
    formatVersion: 1 as const,
    hashAlgorithm: "sha256" as const
  };
  return {
    action: migrationAdoptionAction,
    database,
    databaseFingerprintSha256: sha256Hex(canonicalJson(database)),
    formatVersion: 1,
    ledger: {
      digestState: "absent",
      receipts: [
        {
          appliedAt: "2026-08-18T12:00:00.000000Z",
          filename: "001_initial.sql",
          sha256: migrationSha256
        }
      ],
      table: "public.schema_migrations"
    },
    manifest,
    manifestSha256: sha256Hex(canonicalJson(manifest))
  };
}

function approvalForPlan(planSha256: string): MigrationAdoptionApproval {
  return {
    acknowledgement: migrationAdoptionAcknowledgement,
    action: migrationAdoptionApprovalAction,
    approvedAt: "2026-08-18T12:34:56.789Z",
    approvedPlanSha256: planSha256,
    formatVersion: 1,
    operator: "release-operator@example.test"
  };
}

test("parses exact canonical plan and approval bytes bound by raw SHA-256", () => {
  const planBytes = Buffer.from(canonicalJson(planForDatabase("climbing", "16384")));
  const plan = parseMigrationAdoptionPlan(planBytes);
  const approvalBytes = Buffer.from(canonicalJson(approvalForPlan(plan.sha256)));
  const approvalSha256 = createHash("sha256").update(approvalBytes).digest("hex");
  const approval = parseMigrationAdoptionApproval(approvalBytes, approvalSha256);
  assert.equal(approval.value.approvedPlanSha256, plan.sha256);
  assert.equal(approval.sha256, approvalSha256);
  assert.doesNotMatch(planBytes.toString("utf8"), /postgres:\/\/|password|credential/i);
  assert.doesNotMatch(approvalBytes.toString("utf8"), /postgres:\/\/|password|credential/i);
});

test("rejects noncanonical, changed, or incorrectly digested approval artifacts", () => {
  const planBytes = Buffer.from(canonicalJson(planForDatabase("climbing", "16384")));
  const plan = parseMigrationAdoptionPlan(planBytes);
  const canonicalApproval = Buffer.from(canonicalJson(approvalForPlan(plan.sha256)));
  const canonicalDigest = sha256Hex(canonicalApproval);
  const noncanonical = Buffer.from(JSON.stringify(approvalForPlan(plan.sha256)));

  assert.throws(
    () => parseMigrationAdoptionApproval(noncanonical, sha256Hex(noncanonical)),
    /canonical JSON/
  );
  assert.throws(
    () =>
      parseMigrationAdoptionApproval(
        canonicalApproval,
        `${canonicalDigest.slice(0, -1)}${canonicalDigest.endsWith("0") ? "1" : "0"}`
      ),
    /digest does not match/
  );
  const changed = Buffer.from(canonicalApproval);
  changed[changed.length - 2] = changed[changed.length - 2] === 32 ? 33 : 32;
  assert.throws(
    () => parseMigrationAdoptionApproval(changed, canonicalDigest),
    /digest does not match/
  );
});

test("rejects internally inconsistent plan digests and database-specific plan reuse", () => {
  const first = planForDatabase("climbing", "16384");
  const second = planForDatabase("climbing", "16385");
  assert.notEqual(canonicalJson(first), canonicalJson(second));
  assert.notEqual(first.databaseFingerprintSha256, second.databaseFingerprintSha256);

  const tampered = structuredClone(first);
  tampered.manifest.files[0]!.size += 1;
  assert.throws(
    () => parseMigrationAdoptionPlan(Buffer.from(canonicalJson(tampered))),
    /manifest digest does not match/
  );
});

test("requires approval for the exact plan before opening the database", async () => {
  const firstBytes = Buffer.from(canonicalJson(planForDatabase("climbing", "16384")));
  const secondBytes = Buffer.from(canonicalJson(planForDatabase("climbing", "16385")));
  const first = parseMigrationAdoptionPlan(firstBytes);
  const second = parseMigrationAdoptionPlan(secondBytes);
  const approvalBytes = Buffer.from(canonicalJson(approvalForPlan(first.sha256)));
  const approval = parseMigrationAdoptionApproval(approvalBytes, sha256Hex(approvalBytes));
  const neverQueried = {
    query: async () => {
      throw new Error("database should not be queried");
    }
  } as unknown as PoolClient;
  await assert.rejects(
    applyMigrationAdoption(neverQueried, "/not/read", second, approval),
    /does not approve the supplied plan/
  );
});

test("CLI never falls back from its dedicated adoption URL to DATABASE_URL", () => {
  const previousDedicated = process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL;
  const previousGeneral = process.env.DATABASE_URL;
  try {
    delete process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL;
    process.env.DATABASE_URL = "postgres://must-not-be-used.invalid/secret";
    assert.throws(adoptionCliInternals.requiredDatabaseUrl, /fallback is intentionally disabled/);

    process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL = "postgres://dedicated.invalid/adoption";
    assert.equal(
      adoptionCliInternals.requiredDatabaseUrl(),
      "postgres://dedicated.invalid/adoption"
    );
  } finally {
    if (previousDedicated === undefined) {
      delete process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL;
    } else {
      process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL = previousDedicated;
    }
    if (previousGeneral === undefined) {
      delete process.env.DATABASE_URL;
    } else {
      process.env.DATABASE_URL = previousGeneral;
    }
  }
});

test("CLI requires exactly the plan/apply argument surface", () => {
  assert.deepEqual(adoptionCliInternals.parseArguments(["plan", "--output", "plan.json"]), {
    command: "plan",
    options: new Map([["--output", "plan.json"]])
  });
  assert.throws(
    () => adoptionCliInternals.parseArguments(["apply", "--plan", "plan.json"]),
    /Missing required option/
  );
  assert.throws(
    () => adoptionCliInternals.parseArguments(["plan", "--output", "a", "--url", "secret"]),
    /Unknown option/
  );
});
