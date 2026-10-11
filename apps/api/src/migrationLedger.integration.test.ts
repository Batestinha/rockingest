import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import pg, { type Pool, type PoolClient } from "pg";
import {
  applyMigrationAdoption,
  createMigrationAdoptionPlanArtifact,
  migrationAdoptionAcknowledgement,
  migrationAdoptionApprovalAction,
  parseMigrationAdoptionApproval,
  parseMigrationAdoptionPlan,
  type CanonicalArtifact,
  type MigrationAdoptionApproval,
  type MigrationAdoptionPlan
} from "./migrationAdoption.js";
import {
  MigrationLedgerAdoptionRequiredError,
  canonicalJson,
  findMigrationDirectory,
  loadMigrationFiles,
  migrationAdvisoryLockId,
  runMigrationLedger,
  sha256Hex
} from "./migrationLedger.js";

const { Pool: PgPool } = pg;
const execFileAsync = promisify(execFile);
const databaseUrl = process.env.MIGRATION_LEDGER_TEST_DATABASE_URL;
if (process.env.MIGRATION_LEDGER_TEST_REQUIRED === "1" && !databaseUrl) {
  throw new Error(
    "MIGRATION_LEDGER_TEST_DATABASE_URL is required for the mandatory PostgreSQL migration-ledger gate"
  );
}
const databaseTest = databaseUrl ? test : test.skip;

function quoteIdentifier(identifier: string): string {
  assert.match(identifier, /^[a-z0-9_]+$/);
  return `"${identifier}"`;
}

function databaseConnectionUrl(baseUrl: string, databaseName: string): string {
  const url = new URL(baseUrl);
  url.pathname = `/${databaseName}`;
  return url.toString();
}

async function withDisposableDatabase(
  operation: (pool: Pool, connectionUrl: string) => Promise<void>
): Promise<void> {
  assert.ok(databaseUrl);
  const adminPool = new PgPool({ connectionString: databaseUrl, max: 4 });
  const databaseName = `migration_ledger_${process.pid}_${Date.now()}_${Math.floor(Math.random() * 1_000_000)}`;
  await adminPool.query(`CREATE DATABASE ${quoteIdentifier(databaseName)}`);
  const connectionUrl = databaseConnectionUrl(databaseUrl, databaseName);
  const pool = new PgPool({ connectionString: connectionUrl, max: 8 });
  try {
    await operation(pool, connectionUrl);
  } finally {
    try {
      await pool.end();
      // pg-pool releases its clients before every socket's termination has
      // reached PostgreSQL. Killing those closing sessions races their error
      // handlers and can fail the next test with an uncaught admin shutdown.
      const deadline = Date.now() + 5000;
      while ((await adminPool.query('SELECT count(*)::int AS count FROM pg_stat_activity WHERE datname=$1',
        [databaseName])).rows[0].count > 0) {
        assert.ok(Date.now() < deadline, 'Disposable migration connections did not close');
        await new Promise(resolve => setTimeout(resolve, 20));
      }
      await adminPool.query(`DROP DATABASE IF EXISTS ${quoteIdentifier(databaseName)}`);
    } finally {
      await adminPool.end();
    }
  }
}

async function withMigrationDirectory(
  files: ReadonlyArray<readonly [string, string]>,
  operation: (directory: string) => Promise<void>
): Promise<void> {
  const directory = await mkdtemp(path.join(tmpdir(), "climbing-migration-pg-test-"));
  try {
    for (const [filename, sql] of files) {
      await writeFile(path.join(directory, filename), sql);
    }
    await operation(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

async function createLegacyLedger(client: Pool | PoolClient, filenames: readonly string[]): Promise<void> {
  await client.query(`
    CREATE TABLE public.schema_migrations (
      filename text PRIMARY KEY,
      applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
    )
  `);
  for (let index = 0; index < filenames.length; index += 1) {
    await client.query(
      "INSERT INTO public.schema_migrations (filename, applied_at) VALUES ($1, $2::timestamptz)",
      [filenames[index], new Date(Date.UTC(2026,7,18,12,0,index)).toISOString()]
    );
  }
}

async function runMigrationsFromPool(pool: Pool, directory: string) {
  const lockClient = await pool.connect();
  try {
    const migrationClient = await pool.connect();
    try {
      return await runMigrationLedger(lockClient, migrationClient, directory);
    } finally {
      migrationClient.release();
    }
  } finally {
    lockClient.release();
  }
}

function approvalForPlan(
  plan: CanonicalArtifact<MigrationAdoptionPlan>
): CanonicalArtifact<MigrationAdoptionApproval> {
  const value: MigrationAdoptionApproval = {
    acknowledgement: migrationAdoptionAcknowledgement,
    action: migrationAdoptionApprovalAction,
    approvedAt: "2026-08-18T12:34:56.789Z",
    approvedPlanSha256: plan.sha256,
    formatVersion: 1,
    operator: "integration-test-operator"
  };
  const bytes = Buffer.from(canonicalJson(value));
  return parseMigrationAdoptionApproval(bytes, sha256Hex(bytes));
}

databaseTest("runs every current migration from a fresh database and verifies every raw-byte receipt", async () => {
  await withDisposableDatabase(async (pool) => {
    const directory = await findMigrationDirectory();
    const files = await loadMigrationFiles(directory);
    assert.equal(files.at(-1)?.filename, '088_workflow_empty_allocation_turns.sql');
    const lockClient = await pool.connect();
    const client = await pool.connect();
    try {
      const first = await runMigrationLedger(lockClient, client, directory);
      assert.deepEqual(first.applied, files.map((file) => file.filename));
      const receipts = await client.query<{ filename: string; sha256: string }>(
        "SELECT filename, sha256 FROM public.schema_migrations ORDER BY filename"
      );
      assert.deepEqual(
        receipts.rows,
        files.map((file) => ({ filename: file.filename, sha256: file.sha256 }))
      );
      const second = await runMigrationLedger(lockClient, client, directory);
      assert.deepEqual(second.alreadyApplied, files.map((file) => file.filename));
      assert.deepEqual(second.applied, []);
      await assert.rejects(
        client.query("UPDATE public.schema_migrations SET sha256 = repeat('0', 64) WHERE filename = '001_initial.sql'"),
        /append-only/
      );
      await assert.rejects(client.query("TRUNCATE public.schema_migrations"), /append-only/);
    } finally {
      client.release();
      lockClient.release();
    }
  });
});

databaseTest("refuses a populated legacy ledger before executing or recording migration SQL", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_probe.sql"]);
    await withMigrationDirectory(
      [["001_probe.sql", "CREATE TABLE public.must_not_run (id integer PRIMARY KEY);\n"]],
      async (directory) => {
        await assert.rejects(
          runMigrationsFromPool(pool, directory),
          (error) => error instanceof MigrationLedgerAdoptionRequiredError
        );
      }
    );
    assert.equal(
      (await pool.query("SELECT to_regclass('public.must_not_run') AS relation")).rows[0]?.relation,
      null
    );
    assert.equal(
      (
        await pool.query(
          "SELECT count(*)::int AS count FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'schema_migrations' AND column_name = 'sha256'"
        )
      ).rows[0]?.count,
      0
    );
  });
});

databaseTest("refuses all-null and mixed-digest legacy ledgers before numbered SQL", async () => {
  for (const state of ["all-null", "mixed"] as const) {
    await withDisposableDatabase(async (pool) => {
      await pool.query(`
        CREATE TABLE public.schema_migrations (
          filename text PRIMARY KEY,
          sha256 text,
          applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
      `);
      await pool.query(
        "INSERT INTO public.schema_migrations (filename, sha256) VALUES ('001_probe.sql', $1)",
        [state === "mixed" ? "0".repeat(64) : null]
      );
      await pool.query(
        "INSERT INTO public.schema_migrations (filename, sha256) VALUES ('002_second.sql', NULL)"
      );
      await withMigrationDirectory(
        [
          ["001_probe.sql", "CREATE TABLE public.null_digest_must_not_run (id integer);\n"],
          ["002_second.sql", "SELECT 2;\n"]
        ],
        async (directory) => {
          await assert.rejects(
            runMigrationsFromPool(pool, directory),
            (error) => error instanceof MigrationLedgerAdoptionRequiredError
          );
        }
      );
      assert.equal(
        (
          await pool.query("SELECT to_regclass('public.null_digest_must_not_run') AS relation")
        ).rows[0]?.relation,
        null
      );
      const receipts = await pool.query("SELECT sha256 FROM schema_migrations ORDER BY filename");
      assert.deepEqual(
        receipts.rows,
        state === "mixed" ? [{ sha256: "0".repeat(64) }, { sha256: null }] : [{ sha256: null }, { sha256: null }]
      );
    });
  }
});

databaseTest("bootstraps a genuinely empty legacy ledger and records SQL atomically", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, []);
    await withMigrationDirectory(
      [["001_probe.sql", "CREATE TABLE public.empty_bootstrap_probe (id integer PRIMARY KEY);\n"]],
      async (directory) => {
        const result = await runMigrationsFromPool(pool, directory);
        assert.deepEqual(result.applied, ["001_probe.sql"]);
        const file = (await loadMigrationFiles(directory))[0]!;
        const receipt = await pool.query("SELECT filename, sha256 FROM public.schema_migrations");
        assert.deepEqual(receipt.rows, [{ filename: file.filename, sha256: file.sha256 }]);
      }
    );
  });
});

databaseTest("rejects explicit transaction escape before creating a ledger or partial DDL", async () => {
  await withDisposableDatabase(async (pool) => {
    await withMigrationDirectory(
      [["001_escape.sql", "CREATE TABLE public.escaped_ddl (id integer); COMMIT; SELECT 1 / 0;\n"]],
      async (directory) => {
        await assert.rejects(
          runMigrationsFromPool(pool, directory),
          /forbidden top-level transaction or session control COMMIT/
        );
      }
    );
    const relations = await pool.query(
      "SELECT to_regclass('public.schema_migrations') AS ledger, to_regclass('public.escaped_ddl') AS escaped"
    );
    assert.deepEqual(relations.rows, [{ escaped: null, ledger: null }]);
  });
});

databaseTest("rejects the ordinary-string backslash transaction escape before database work", async () => {
  await withDisposableDatabase(async (pool) => {
    const bypass =
      String.raw`CREATE TABLE public.escape_probe(id int); SELECT '\'; COMMIT; SELECT 1/0; --'` + "\n";
    await withMigrationDirectory([["001_escape.sql", bypass]], async (directory) => {
      await assert.rejects(
        runMigrationsFromPool(pool, directory),
        /forbidden top-level transaction or session control COMMIT/
      );
    });
    const relations = await pool.query(
      "SELECT to_regclass('public.schema_migrations') AS ledger, to_regclass('public.escape_probe') AS escaped"
    );
    assert.deepEqual(relations.rows, [{ escaped: null, ledger: null }]);
  });
});

databaseTest("rejects unlogged ledgers and unexpected INSERT triggers before numbered SQL", async () => {
  for (const unsafeState of ["unlogged", "insert-trigger"] as const) {
    await withDisposableDatabase(async (pool) => {
      await pool.query(`
        CREATE ${unsafeState === "unlogged" ? "UNLOGGED " : ""}TABLE public.schema_migrations (
          filename text PRIMARY KEY,
          applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
      `);
      if (unsafeState === "insert-trigger") {
        await pool.query(`
          CREATE FUNCTION public.drop_migration_receipt()
          RETURNS trigger LANGUAGE plpgsql AS $guard$
          BEGIN
            RETURN NULL;
          END;
          $guard$;
          CREATE TRIGGER drop_migration_receipt
          BEFORE INSERT ON public.schema_migrations
          FOR EACH ROW EXECUTE FUNCTION public.drop_migration_receipt()
        `);
      }
      await withMigrationDirectory(
        [["001_probe.sql", "CREATE TABLE public.unsafe_ledger_must_not_run (id integer);\n"]],
        async (directory) => {
          await assert.rejects(
            runMigrationsFromPool(pool, directory),
            /ordinary persistent table|append-only guards/
          );
        }
      );
      assert.equal(
        (await pool.query("SELECT to_regclass('public.unsafe_ledger_must_not_run') AS relation")).rows[0]
          ?.relation,
        null
      );
      assert.equal(
        (
          await pool.query(
            "SELECT count(*)::int AS count FROM information_schema.columns WHERE table_name = 'schema_migrations' AND column_name = 'sha256'"
          )
        ).rows[0]?.count,
        0
      );
    });
  }
});

databaseTest("adopts exact legacy receipts once and replays the approved artifact idempotently", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await withMigrationDirectory(
      [
        ["001_one.sql", "CREATE TABLE public.one (id integer);\n"],
        ["002_two.sql", "CREATE TABLE public.two (id integer);\n"]
      ],
      async (directory) => {
        const client = await pool.connect();
        try {
          const plan = await createMigrationAdoptionPlanArtifact(client, directory);
          const approval = approvalForPlan(plan);
          const adopted = await applyMigrationAdoption(client, directory, plan, approval);
          assert.equal(adopted.alreadyAdopted, false);
          assert.equal(adopted.receiptCount, 1);
          const migrated = await runMigrationsFromPool(pool, directory);
          assert.deepEqual(migrated.applied, ["002_two.sql"]);
          const repeated = await applyMigrationAdoption(client, directory, plan, approval);
          assert.equal(repeated.alreadyAdopted, true);
          assert.equal(repeated.receiptCount, 1);

          const evidence = await client.query<{
            approval_bytes: Buffer;
            approval_sha256: string;
            plan_bytes: Buffer;
            plan_sha256: string;
          }>(
            "SELECT plan_sha256, approval_sha256, plan_bytes, approval_bytes FROM public.schema_migration_adoptions"
          );
          assert.equal(evidence.rows[0]?.plan_sha256, plan.sha256);
          assert.equal(evidence.rows[0]?.approval_sha256, approval.sha256);
          assert.ok(Buffer.from(evidence.rows[0]!.plan_bytes).equals(plan.bytes));
          assert.ok(Buffer.from(evidence.rows[0]!.approval_bytes).equals(approval.bytes));
          await assert.rejects(
            client.query("DELETE FROM public.schema_migration_adoptions"),
            /append-only/
          );
        } finally {
          client.release();
        }
      }
    );
  });
});

databaseTest("runs the credential-free CLI plan/apply contract end to end", async () => {
  await withDisposableDatabase(async (pool, connectionUrl) => {
    const migrationsDirectory = await findMigrationDirectory();
    const files = await loadMigrationFiles(migrationsDirectory);
    await createLegacyLedger(pool, files.map((file) => file.filename));
    const artifactsDirectory = await mkdtemp(path.join(tmpdir(), "climbing-migration-cli-test-"));
    const planPath = path.join(artifactsDirectory, "plan.json");
    const approvalPath = path.join(artifactsDirectory, "approval.json");
    const cliPath = fileURLToPath(new URL(import.meta.url.endsWith('.ts')?
      '../dist/adoptMigrationLedger.js':'./adoptMigrationLedger.js', import.meta.url));
    const cliEnvironment = {
      ...process.env,
      CLIMBING_INGEST_MIGRATION_DATABASE_URL: connectionUrl,
      DATABASE_URL: "postgres://ignored:ignored@127.0.0.1:1/must_not_be_used"
    };
    try {
      const planned = await execFileAsync(process.execPath, [cliPath, "plan", "--output", planPath], {
        cwd: process.cwd(),
        env: cliEnvironment
      });
      assert.equal(planned.stderr, "");
      assert.doesNotMatch(planned.stdout, /ledger_test_password|postgres:\/\//);
      assert.equal((await stat(planPath)).mode & 0o777, 0o600);

      const plan = parseMigrationAdoptionPlan(await readFile(planPath));
      const approval = approvalForPlan(plan);
      await writeFile(approvalPath, approval.bytes, { mode: 0o600 });
      const applied = await execFileAsync(
        process.execPath,
        [
          cliPath,
          "apply",
          "--plan",
          planPath,
          "--approval",
          approvalPath,
          "--approval-sha256",
          approval.sha256
        ],
        { cwd: process.cwd(), env: cliEnvironment }
      );
      assert.equal(applied.stderr, "");
      assert.doesNotMatch(applied.stdout, /ledger_test_password|postgres:\/\//);
      assert.match(applied.stdout, /migration-ledger-adoption-complete/);
      assert.equal(
        (await pool.query("SELECT count(*)::int AS count FROM schema_migrations WHERE sha256 IS NOT NULL"))
          .rows[0]?.count,
        files.length
      );
      assert.equal(
        (await pool.query("SELECT count(*)::int AS count FROM schema_migration_adoptions")).rows[0]?.count,
        1
      );
    } finally {
      await rm(artifactsDirectory, { recursive: true, force: true });
    }
  });
});

databaseTest("rejects changed files without partially adopting the ledger", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
      const client = await pool.connect();
      try {
        const plan = await createMigrationAdoptionPlanArtifact(client, directory);
        const approval = approvalForPlan(plan);
        await writeFile(path.join(directory, "001_one.sql"), "SELECT 2;\n");
        await assert.rejects(
          applyMigrationAdoption(client, directory, plan, approval),
          /does not match the approved adoption plan/
        );
      } finally {
        client.release();
      }
    });
    assert.equal(
      (
        await pool.query(
          "SELECT count(*)::int AS count FROM information_schema.columns WHERE table_name = 'schema_migrations' AND column_name = 'sha256'"
        )
      ).rows[0]?.count,
      0
    );
  });
});

databaseTest("rejects a plan generated for a different database", async () => {
  await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
    let foreignPlan: CanonicalArtifact<MigrationAdoptionPlan> | undefined;
    let foreignApproval: CanonicalArtifact<MigrationAdoptionApproval> | undefined;
    await withDisposableDatabase(async (firstPool) => {
      await createLegacyLedger(firstPool, ["001_one.sql"]);
      const client = await firstPool.connect();
      try {
        foreignPlan = await createMigrationAdoptionPlanArtifact(client, directory);
        foreignApproval = approvalForPlan(foreignPlan);
      } finally {
        client.release();
      }
    });
    await withDisposableDatabase(async (secondPool) => {
      await createLegacyLedger(secondPool, ["001_one.sql"]);
      const client = await secondPool.connect();
      try {
        await assert.rejects(
          applyMigrationAdoption(client, directory, foreignPlan!, foreignApproval!),
          /does not match the approved adoption plan/
        );
      } finally {
        client.release();
      }
    });
  });
});

databaseTest("rejects extra or missing legacy receipts after plan approval", async () => {
  for (const drift of ["extra", "missing"] as const) {
    await withDisposableDatabase(async (pool) => {
      await createLegacyLedger(pool, ["001_one.sql", ...(drift === "missing" ? ["002_two.sql"] : [])]);
      await withMigrationDirectory(
        [
          ["001_one.sql", "SELECT 1;\n"],
          ["002_two.sql", "SELECT 2;\n"]
        ],
        async (directory) => {
          const client = await pool.connect();
          try {
            const plan = await createMigrationAdoptionPlanArtifact(client, directory);
            const approval = approvalForPlan(plan);
            if (drift === "extra") {
              await client.query(
                "INSERT INTO public.schema_migrations (filename, applied_at) VALUES ('002_two.sql', '2026-08-18T12:00:01Z')"
              );
            } else {
              await client.query("DELETE FROM public.schema_migrations WHERE filename = '002_two.sql'");
            }
            await assert.rejects(
              applyMigrationAdoption(client, directory, plan, approval),
              /does not match the approved adoption plan|nonempty legacy/
            );
          } finally {
            client.release();
          }
        }
      );
    });
  }
});

databaseTest("rejects a pre-existing weak evidence relation without backfilling receipts", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await pool.query(`
      CREATE TABLE public.schema_migration_adoptions (
        plan_sha256 text,
        manifest_sha256 text,
        database_fingerprint_sha256 text,
        approval_sha256 text,
        plan_bytes bytea,
        approval_bytes bytea,
        receipt_count integer,
        adopted_at timestamptz DEFAULT now(),
        CONSTRAINT force_adoption_failure CHECK (false)
      )
    `);
    await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
      const client = await pool.connect();
      try {
        const plan = await createMigrationAdoptionPlanArtifact(client, directory);
        const approval = approvalForPlan(plan);
        await assert.rejects(
          applyMigrationAdoption(client, directory, plan, approval),
          /not the exact immutable evidence table/
        );
      } finally {
        client.release();
      }
    });
    assert.equal(
      (
        await pool.query(
          "SELECT count(*)::int AS count FROM information_schema.columns WHERE table_name = 'schema_migrations' AND column_name = 'sha256'"
        )
      ).rows[0]?.count,
      0
    );
    assert.equal((await pool.query("SELECT count(*)::int AS count FROM schema_migration_adoptions")).rows[0]?.count, 0);
  });
});

databaseTest("rolls back receipt backfill and guards when evidence creation fails", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await pool.query(`
      CREATE FUNCTION public.reject_evidence_table_creation()
      RETURNS event_trigger LANGUAGE plpgsql AS $event_guard$
      BEGIN
        RAISE EXCEPTION 'forced evidence creation failure';
      END;
      $event_guard$;
      CREATE EVENT TRIGGER reject_evidence_table_creation
      ON ddl_command_end
      WHEN TAG IN ('CREATE TABLE')
      EXECUTE FUNCTION public.reject_evidence_table_creation()
    `);
    await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
      const client = await pool.connect();
      try {
        const plan = await createMigrationAdoptionPlanArtifact(client, directory);
        const approval = approvalForPlan(plan);
        await assert.rejects(
          applyMigrationAdoption(client, directory, plan, approval),
          /forced evidence creation failure/
        );
      } finally {
        client.release();
      }
    });
    assert.equal(
      (
        await pool.query(
          "SELECT count(*)::int AS count FROM information_schema.columns WHERE table_name = 'schema_migrations' AND column_name = 'sha256'"
        )
      ).rows[0]?.count,
      0
    );
    assert.equal(
      (await pool.query("SELECT to_regclass('public.schema_migration_adoptions') AS relation")).rows[0]
        ?.relation,
      null
    );
  });
});

databaseTest("serializes the runner behind the shared session advisory lock", async () => {
  await withDisposableDatabase(async (pool) => {
    await withMigrationDirectory(
      [["001_lock_probe.sql", "CREATE TABLE public.lock_probe (id integer);\n"]],
      async (directory) => {
        const blocker = await pool.connect();
        const runnerLock = await pool.connect();
        const runnerSql = await pool.connect();
        let blockedRun: Promise<unknown> | undefined;
        try {
          await blocker.query("SELECT pg_advisory_lock($1::bigint)", [migrationAdvisoryLockId]);
          const runnerPid = Number((await runnerLock.query("SELECT pg_backend_pid() AS pid")).rows[0]?.pid);
          blockedRun = runMigrationLedger(runnerLock, runnerSql, directory);
          let waiting = false;
          for (let attempt = 0; attempt < 100; attempt += 1) {
            const state = await pool.query<{ waiting: boolean }>(
              `
                SELECT EXISTS (
                  SELECT 1 FROM pg_stat_activity
                  WHERE pid = $1 AND wait_event_type = 'Lock' AND wait_event = 'advisory'
                ) AS waiting
              `,
              [runnerPid]
            );
            if (state.rows[0]?.waiting) {
              waiting = true;
              break;
            }
            await new Promise((resolve) => setTimeout(resolve, 20));
          }
          assert.equal(waiting, true);
          assert.equal(
            (await pool.query("SELECT to_regclass('public.lock_probe') AS relation")).rows[0]?.relation,
            null
          );
          await blocker.query("SELECT pg_advisory_unlock($1::bigint)", [migrationAdvisoryLockId]);
          await blockedRun;
          assert.equal(
            (await pool.query("SELECT to_regclass('public.lock_probe') AS relation")).rows[0]?.relation,
            "lock_probe"
          );
        } finally {
          await blocker.query("SELECT pg_advisory_unlock($1::bigint)", [migrationAdvisoryLockId]).catch(() => undefined);
          await blockedRun?.catch(() => undefined);
          blocker.release();
          runnerSql.release();
          runnerLock.release();
        }
      }
    );
  });
});

databaseTest("detects sealed applied_at tampering even after exact guards are restored", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
      const client = await pool.connect();
      try {
        const plan = await createMigrationAdoptionPlanArtifact(client, directory);
        const approval = approvalForPlan(plan);
        await applyMigrationAdoption(client, directory, plan, approval);
        await client.query("DROP TRIGGER schema_migrations_reject_row_mutation ON public.schema_migrations");
        await client.query(
          "UPDATE public.schema_migrations SET applied_at = applied_at + interval '1 second' WHERE filename = '001_one.sql'"
        );
        await client.query(`
          CREATE TRIGGER schema_migrations_reject_row_mutation
          BEFORE UPDATE OR DELETE ON public.schema_migrations
          FOR EACH ROW
          EXECUTE FUNCTION public.reject_schema_migration_history_mutation()
        `);
        await assert.rejects(
          applyMigrationAdoption(client, directory, plan, approval),
          /receipts changed after the approved adoption/
        );
      } finally {
        client.release();
      }
    });
  });
});

databaseTest("rejects conditionally disabled append-only guards", async () => {
  await withDisposableDatabase(async (pool) => {
    await createLegacyLedger(pool, ["001_one.sql"]);
    await withMigrationDirectory([["001_one.sql", "SELECT 1;\n"]], async (directory) => {
      const client = await pool.connect();
      try {
        const plan = await createMigrationAdoptionPlanArtifact(client, directory);
        const approval = approvalForPlan(plan);
        await applyMigrationAdoption(client, directory, plan, approval);
        await client.query("DROP TRIGGER schema_migrations_reject_row_mutation ON public.schema_migrations");
        await client.query(`
          CREATE TRIGGER schema_migrations_reject_row_mutation
          BEFORE UPDATE OR DELETE ON public.schema_migrations
          FOR EACH ROW
          WHEN (false)
          EXECUTE FUNCTION public.reject_schema_migration_history_mutation()
        `);
        await assert.rejects(
          applyMigrationAdoption(client, directory, plan, approval),
          /append-only guards/
        );
      } finally {
        client.release();
      }
    });
  });
});
