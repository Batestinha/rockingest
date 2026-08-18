import { constants } from "node:fs";
import { open } from "node:fs/promises";
import type { PoolClient } from "pg";
import {
  buildMigrationManifest,
  canonicalJson,
  assertStrictMigrationLedgerMetadata,
  enforceMigrationHistoryImmutability,
  enforceMigrationLedgerDigestConstraints,
  inspectMigrationLedger,
  isLowercaseSha256,
  loadMigrationFiles,
  sha256Hex,
  validateMigrationLedgerRows,
  withMigrationAdvisoryLock,
  type MigrationFile,
  type MigrationLedgerInspection,
  type MigrationQueryable,
  type MigrationManifest
} from "./migrationLedger.js";

export const migrationAdoptionAction = "adopt-climbing-ingest-migration-ledger-sha256";
export const migrationAdoptionApprovalAction = "approve-climbing-ingest-migration-ledger-adoption";
export const migrationAdoptionAcknowledgement =
  "I verified the plan, stopped every application and legacy migration runner, and approve the exact database-specific adoption identified by approvedPlanSha256.";
export const migrationAdoptionEvidenceTable = "public.schema_migration_adoptions";

const utf8Decoder = new TextDecoder("utf-8", { fatal: true });

export interface MigrationDatabaseFingerprint {
  databaseName: string;
  databaseOid: string;
  serverVersionNumber: string;
  systemIdentifier: string;
}

export interface MigrationAdoptionReceipt {
  appliedAt: string;
  filename: string;
  sha256: string;
}

export interface MigrationAdoptionPlan {
  action: typeof migrationAdoptionAction;
  database: MigrationDatabaseFingerprint;
  databaseFingerprintSha256: string;
  formatVersion: 1;
  ledger: {
    digestState: "absent" | "all-null";
    receipts: MigrationAdoptionReceipt[];
    table: "public.schema_migrations";
  };
  manifest: MigrationManifest;
  manifestSha256: string;
}

export interface MigrationAdoptionApproval {
  acknowledgement: typeof migrationAdoptionAcknowledgement;
  action: typeof migrationAdoptionApprovalAction;
  approvedAt: string;
  approvedPlanSha256: string;
  formatVersion: 1;
  operator: string;
}

export interface CanonicalArtifact<T> {
  bytes: Buffer;
  sha256: string;
  value: T;
}

export interface MigrationAdoptionResult {
  alreadyAdopted: boolean;
  planSha256: string;
  receiptCount: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function assertExactKeys(value: Record<string, unknown>, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new Error(`${label} must contain exactly: ${wanted.join(", ")}`);
  }
}

function decodeArtifact(bytes: Buffer, label: string): string {
  try {
    return utf8Decoder.decode(bytes);
  } catch {
    throw new Error(`${label} is not valid UTF-8`);
  }
}

export async function readStrictArtifact(filePath: string, label: string): Promise<Buffer> {
  let handle;
  try {
    handle = await open(filePath, constants.O_RDONLY | constants.O_NOFOLLOW);
    const fileStat = await handle.stat();
    if (!fileStat.isFile()) {
      throw new Error(`${label} must be a regular file`);
    }
    return await handle.readFile();
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ELOOP") {
      throw new Error(`${label} must not be a symbolic link`);
    }
    throw error;
  } finally {
    await handle?.close();
  }
}

function parseCanonicalJson(bytes: Buffer, label: string): unknown {
  const text = decodeArtifact(bytes, label);
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`${label} is not valid JSON`);
  }
  if (canonicalJson(parsed) !== text) {
    throw new Error(`${label} is not in the required canonical JSON format`);
  }
  return parsed;
}

function validateManifest(value: unknown): asserts value is MigrationManifest {
  if (!isRecord(value)) {
    throw new Error("Adoption plan manifest must be an object");
  }
  assertExactKeys(value, ["files", "formatVersion", "hashAlgorithm"], "Adoption plan manifest");
  if (value.formatVersion !== 1 || value.hashAlgorithm !== "sha256" || !Array.isArray(value.files)) {
    throw new Error("Adoption plan manifest has an unsupported format");
  }
  for (let index = 0; index < value.files.length; index += 1) {
    const entry = value.files[index];
    if (!isRecord(entry)) {
      throw new Error(`Adoption plan manifest entry ${index + 1} must be an object`);
    }
    assertExactKeys(entry, ["filename", "position", "sha256", "size"], "Adoption plan manifest entry");
    if (
      typeof entry.filename !== "string" ||
      entry.position !== index + 1 ||
      !isLowercaseSha256(entry.sha256) ||
      !Number.isSafeInteger(entry.size) ||
      (entry.size as number) < 0
    ) {
      throw new Error(`Adoption plan manifest entry ${index + 1} is invalid`);
    }
  }
}

function validateDatabaseFingerprint(value: unknown): asserts value is MigrationDatabaseFingerprint {
  if (!isRecord(value)) {
    throw new Error("Adoption plan database fingerprint must be an object");
  }
  assertExactKeys(
    value,
    ["databaseName", "databaseOid", "serverVersionNumber", "systemIdentifier"],
    "Adoption plan database fingerprint"
  );
  for (const key of ["databaseName", "databaseOid", "serverVersionNumber", "systemIdentifier"] as const) {
    if (typeof value[key] !== "string" || value[key].length === 0) {
      throw new Error(`Adoption plan database fingerprint ${key} is invalid`);
    }
  }
}

export function parseMigrationAdoptionPlan(bytes: Buffer): CanonicalArtifact<MigrationAdoptionPlan> {
  const value = parseCanonicalJson(bytes, "Migration adoption plan");
  if (!isRecord(value)) {
    throw new Error("Migration adoption plan must be an object");
  }
  assertExactKeys(
    value,
    [
      "action",
      "database",
      "databaseFingerprintSha256",
      "formatVersion",
      "ledger",
      "manifest",
      "manifestSha256"
    ],
    "Migration adoption plan"
  );
  if (value.action !== migrationAdoptionAction || value.formatVersion !== 1) {
    throw new Error("Migration adoption plan has an unsupported format or action");
  }
  validateDatabaseFingerprint(value.database);
  if (!isLowercaseSha256(value.databaseFingerprintSha256) || !isLowercaseSha256(value.manifestSha256)) {
    throw new Error("Migration adoption plan contains an invalid digest");
  }
  validateManifest(value.manifest);
  if (!isRecord(value.ledger)) {
    throw new Error("Migration adoption plan ledger must be an object");
  }
  assertExactKeys(value.ledger, ["digestState", "receipts", "table"], "Migration adoption plan ledger");
  if (
    value.ledger.table !== "public.schema_migrations" ||
    (value.ledger.digestState !== "absent" && value.ledger.digestState !== "all-null") ||
    !Array.isArray(value.ledger.receipts) ||
    value.ledger.receipts.length === 0
  ) {
    throw new Error("Migration adoption plan ledger is invalid");
  }
  for (let index = 0; index < value.ledger.receipts.length; index += 1) {
    const receipt = value.ledger.receipts[index];
    if (!isRecord(receipt)) {
      throw new Error(`Migration adoption receipt ${index + 1} must be an object`);
    }
    assertExactKeys(receipt, ["appliedAt", "filename", "sha256"], "Migration adoption receipt");
    if (
      typeof receipt.appliedAt !== "string" ||
      receipt.appliedAt.length === 0 ||
      typeof receipt.filename !== "string" ||
      !isLowercaseSha256(receipt.sha256)
    ) {
      throw new Error(`Migration adoption receipt ${index + 1} is invalid`);
    }
  }

  const plan = value as unknown as MigrationAdoptionPlan;
  if (sha256Hex(canonicalJson(plan.database)) !== plan.databaseFingerprintSha256) {
    throw new Error("Migration adoption plan database fingerprint digest does not match");
  }
  if (sha256Hex(canonicalJson(plan.manifest)) !== plan.manifestSha256) {
    throw new Error("Migration adoption plan manifest digest does not match");
  }
  return { bytes, sha256: sha256Hex(bytes), value: plan };
}

export function parseMigrationAdoptionApproval(
  bytes: Buffer,
  expectedSha256: string
): CanonicalArtifact<MigrationAdoptionApproval> {
  if (!isLowercaseSha256(expectedSha256)) {
    throw new Error("Expected approval digest must be exact lowercase 64-hex SHA-256");
  }
  const actualSha256 = sha256Hex(bytes);
  if (actualSha256 !== expectedSha256) {
    throw new Error("Migration adoption approval artifact digest does not match the required digest");
  }
  const value = parseCanonicalJson(bytes, "Migration adoption approval artifact");
  if (!isRecord(value)) {
    throw new Error("Migration adoption approval artifact must be an object");
  }
  assertExactKeys(
    value,
    ["acknowledgement", "action", "approvedAt", "approvedPlanSha256", "formatVersion", "operator"],
    "Migration adoption approval artifact"
  );
  if (
    value.acknowledgement !== migrationAdoptionAcknowledgement ||
    value.action !== migrationAdoptionApprovalAction ||
    value.formatVersion !== 1 ||
    !isLowercaseSha256(value.approvedPlanSha256) ||
    typeof value.operator !== "string" ||
    !/^[A-Za-z0-9._@-]{1,128}$/.test(value.operator) ||
    typeof value.approvedAt !== "string" ||
    Number.isNaN(Date.parse(value.approvedAt)) ||
    new Date(value.approvedAt).toISOString() !== value.approvedAt
  ) {
    throw new Error("Migration adoption approval artifact is invalid");
  }
  return {
    bytes,
    sha256: actualSha256,
    value: value as unknown as MigrationAdoptionApproval
  };
}

export async function queryMigrationDatabaseFingerprint(
  client: MigrationQueryable
): Promise<MigrationDatabaseFingerprint> {
  const result = await client.query<{
    database_name: string;
    database_oid: string;
    server_version_number: string;
    system_identifier: string;
  }>(
    `
      SELECT current_database() AS database_name,
             (SELECT oid::text FROM pg_database WHERE datname = current_database()) AS database_oid,
             current_setting('server_version_num') AS server_version_number,
             (SELECT system_identifier::text FROM pg_control_system()) AS system_identifier
    `
  );
  const row = result.rows[0];
  if (
    !row?.database_name ||
    !row.database_oid ||
    !row.server_version_number ||
    !row.system_identifier
  ) {
    throw new Error("Could not derive a stable database fingerprint for migration adoption");
  }
  return {
    databaseName: row.database_name,
    databaseOid: row.database_oid,
    serverVersionNumber: row.server_version_number,
    systemIdentifier: row.system_identifier
  };
}

function validateLegacyReceiptPrefix(
  files: readonly MigrationFile[],
  inspection: MigrationLedgerInspection
): MigrationAdoptionReceipt[] {
  if (!inspection.exists || inspection.rows.length === 0) {
    throw new Error("Migration adoption is only valid for a nonempty legacy schema_migrations ledger");
  }
  if (inspection.hasDigestColumn) {
    const digestCount = inspection.rows.filter((row) => row.sha256 !== null).length;
    if (digestCount !== 0) {
      throw new Error("Migration adoption requires every legacy digest receipt to be null");
    }
  }
  if (inspection.rows.length > files.length) {
    throw new Error("Legacy migration ledger has more receipts than the migration manifest");
  }
  return inspection.rows.map((row, index) => {
    const expected = files[index]!;
    if (row.filename !== expected.filename) {
      const known = files.some((file) => file.filename === row.filename);
      throw new Error(
        known
          ? `Legacy migration ledger is missing or out of order at ${JSON.stringify(expected.filename)}`
          : `Legacy migration ledger contains unknown receipt ${JSON.stringify(row.filename)}`
      );
    }
    if (typeof row.appliedAt !== "string" || row.appliedAt.length === 0) {
      throw new Error(`Legacy migration receipt ${JSON.stringify(row.filename)} has invalid applied_at evidence`);
    }
    return {
      appliedAt: row.appliedAt,
      filename: expected.filename,
      sha256: expected.sha256
    };
  });
}

export async function buildMigrationAdoptionPlan(
  client: MigrationQueryable,
  files: readonly MigrationFile[]
): Promise<MigrationAdoptionPlan> {
  const inspection = await inspectMigrationLedger(client);
  const receipts = validateLegacyReceiptPrefix(files, inspection);
  const manifest = buildMigrationManifest(files);
  const database = await queryMigrationDatabaseFingerprint(client);
  return {
    action: migrationAdoptionAction,
    database,
    databaseFingerprintSha256: sha256Hex(canonicalJson(database)),
    formatVersion: 1,
    ledger: {
      digestState: inspection.hasDigestColumn ? "all-null" : "absent",
      receipts,
      table: "public.schema_migrations"
    },
    manifest,
    manifestSha256: sha256Hex(canonicalJson(manifest))
  };
}

export async function createMigrationAdoptionPlanArtifact(
  client: MigrationQueryable,
  migrationsDirectory: string
): Promise<CanonicalArtifact<MigrationAdoptionPlan>> {
  return withMigrationAdvisoryLock(client, async () => {
    const files = await loadMigrationFiles(migrationsDirectory);
    const plan = await buildMigrationAdoptionPlan(client, files);
    const bytes = Buffer.from(canonicalJson(plan), "utf8");
    return { bytes, sha256: sha256Hex(bytes), value: plan };
  });
}

async function createAdoptionEvidenceTable(client: MigrationQueryable): Promise<void> {
  await client.query(`
    CREATE TABLE public.schema_migration_adoptions (
      plan_sha256 text PRIMARY KEY,
      manifest_sha256 text NOT NULL,
      database_fingerprint_sha256 text NOT NULL,
      approval_sha256 text NOT NULL,
      plan_bytes bytea NOT NULL,
      approval_bytes bytea NOT NULL,
      receipt_count integer NOT NULL CHECK (receipt_count > 0),
      adopted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      CONSTRAINT schema_migration_adoptions_plan_sha256_format
        CHECK (octet_length(plan_sha256) = 64 AND plan_sha256 ~ '^[0-9a-f]+$'),
      CONSTRAINT schema_migration_adoptions_manifest_sha256_format
        CHECK (octet_length(manifest_sha256) = 64 AND manifest_sha256 ~ '^[0-9a-f]+$'),
      CONSTRAINT schema_migration_adoptions_database_sha256_format
        CHECK (
          octet_length(database_fingerprint_sha256) = 64
          AND database_fingerprint_sha256 ~ '^[0-9a-f]+$'
        ),
      CONSTRAINT schema_migration_adoptions_approval_sha256_format
        CHECK (octet_length(approval_sha256) = 64 AND approval_sha256 ~ '^[0-9a-f]+$')
    )
  `);
}

interface AdoptionEvidenceInspection {
  exists: boolean;
  valid: boolean;
}

function exactShaConstraint(definition: string, column: string): boolean {
  const normalized = definition.replace(/\s+/g, "");
  return (
    normalized ===
      `CHECK(octet_length(${column})=64AND${column}~'^[0-9a-f]+$'::text)` ||
    normalized ===
      `CHECK(((octet_length(${column})=64)AND(${column}~'^[0-9a-f]+$'::text)))`
  );
}

async function inspectAdoptionEvidenceTable(
  client: MigrationQueryable
): Promise<AdoptionEvidenceInspection> {
  const relation = await client.query<{
    relation_kind: string;
    relation_persistence: string;
    row_level_security: boolean;
  }>(
    `
      SELECT c.relkind AS relation_kind,
             c.relpersistence AS relation_persistence,
             c.relrowsecurity OR c.relforcerowsecurity AS row_level_security
      FROM pg_class c
      WHERE c.oid = to_regclass('public.schema_migration_adoptions')
    `
  );
  if (relation.rows.length === 0) {
    return { exists: false, valid: false };
  }
  const columns = await client.query<{
    column_default: string | null;
    column_name: string;
    data_type: string;
    is_nullable: "NO" | "YES";
  }>(
    `
      SELECT column_name, data_type, is_nullable, column_default
      FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'schema_migration_adoptions'
      ORDER BY ordinal_position
    `
  );
  const expectedColumns = new Map<string, string>([
    ["plan_sha256", "text"],
    ["manifest_sha256", "text"],
    ["database_fingerprint_sha256", "text"],
    ["approval_sha256", "text"],
    ["plan_bytes", "bytea"],
    ["approval_bytes", "bytea"],
    ["receipt_count", "integer"],
    ["adopted_at", "timestamp with time zone"]
  ]);
  const columnsValid =
    columns.rows.length === expectedColumns.size &&
    columns.rows.every((column) => {
      const expectedType = expectedColumns.get(column.column_name);
      if (expectedType !== column.data_type || column.is_nullable !== "NO") {
        return false;
      }
      return column.column_name === "adopted_at"
        ? column.column_default === "clock_timestamp()"
        : column.column_default === null;
    });
  const constraints = await client.query<{
    definition: string;
    name: string;
    type: "c" | "p";
    validated: boolean;
  }>(
    `
      SELECT conname AS name, contype AS type, convalidated AS validated,
             pg_get_constraintdef(oid, true) AS definition
      FROM pg_constraint
      WHERE conrelid = 'public.schema_migration_adoptions'::regclass
    `
  );
  const constraintMap = new Map(constraints.rows.map((constraint) => [constraint.name, constraint]));
  const primaryKey = constraintMap.get("schema_migration_adoptions_pkey");
  const receiptCount = constraintMap.get("schema_migration_adoptions_receipt_count_check");
  const constraintsValid =
    constraints.rows.length === 6 &&
    constraints.rows.every((constraint) => constraint.validated) &&
    primaryKey?.type === "p" &&
    primaryKey.definition === "PRIMARY KEY (plan_sha256)" &&
    receiptCount?.type === "c" &&
    receiptCount.definition.replace(/\s+/g, "") === "CHECK(receipt_count>0)" &&
    exactShaConstraint(
      constraintMap.get("schema_migration_adoptions_plan_sha256_format")?.definition ?? "",
      "plan_sha256"
    ) &&
    exactShaConstraint(
      constraintMap.get("schema_migration_adoptions_manifest_sha256_format")?.definition ?? "",
      "manifest_sha256"
    ) &&
    exactShaConstraint(
      constraintMap.get("schema_migration_adoptions_database_sha256_format")?.definition ?? "",
      "database_fingerprint_sha256"
    ) &&
    exactShaConstraint(
      constraintMap.get("schema_migration_adoptions_approval_sha256_format")?.definition ?? "",
      "approval_sha256"
    );
  const rules = await client.query<{ count: number }>(
    `
      SELECT count(*)::int AS count
      FROM pg_rewrite
      WHERE ev_class = 'public.schema_migration_adoptions'::regclass
    `
  );
  const guards = await client.query<{ valid: boolean }>(
    `
      SELECT count(*) = 2
             AND bool_and(t.tgenabled = 'O')
             AND bool_and(p.proname = 'reject_schema_migration_history_mutation')
             AND bool_and(n.nspname = 'public')
             AND bool_and(l.lanname = 'plpgsql')
             AND bool_and(NOT p.prosecdef)
             AND bool_and(t.tgqual IS NULL)
             AND bool_and(t.tgattr = ''::int2vector)
             AND bool_and(
               (t.tgname = 'schema_migration_adoptions_reject_row_mutation' AND t.tgtype = 27)
               OR (t.tgname = 'schema_migration_adoptions_reject_truncate' AND t.tgtype = 34)
             )
             AND bool_and(
               regexp_replace(p.prosrc, '\\s+', '', 'g') =
               'BEGINRAISEEXCEPTION''schemamigrationhistoryisappend-only'';END;'
             ) AS valid
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
      WHERE t.tgrelid = 'public.schema_migration_adoptions'::regclass
        AND NOT t.tgisinternal
    `
  );
  const relationRow = relation.rows[0]!;
  return {
    exists: true,
    valid:
      relationRow.relation_kind === "r" &&
      relationRow.relation_persistence === "p" &&
      !relationRow.row_level_security &&
      columnsValid &&
      constraintsValid &&
      rules.rows[0]?.count === 0 &&
      guards.rows[0]?.valid === true
  };
}

async function assertStrictAdoptionEvidenceTable(client: MigrationQueryable): Promise<boolean> {
  const inspection = await inspectAdoptionEvidenceTable(client);
  if (inspection.exists && !inspection.valid) {
    throw new Error("schema_migration_adoptions exists but is not the exact immutable evidence table");
  }
  return inspection.exists;
}

async function validateIdempotentAdoption(
  client: MigrationQueryable,
  files: readonly MigrationFile[],
  plan: CanonicalArtifact<MigrationAdoptionPlan>,
  approval: CanonicalArtifact<MigrationAdoptionApproval>
): Promise<MigrationAdoptionResult | null> {
  if (!(await assertStrictAdoptionEvidenceTable(client))) {
    return null;
  }
  await client.query("LOCK TABLE public.schema_migration_adoptions IN ACCESS EXCLUSIVE MODE");
  const evidence = await client.query<{
    approval_bytes: Buffer;
    approval_sha256: string;
    database_fingerprint_sha256: string;
    manifest_sha256: string;
    plan_bytes: Buffer;
    receipt_count: number;
  }>(
    `
      SELECT manifest_sha256, database_fingerprint_sha256, approval_sha256,
             plan_bytes, approval_bytes, receipt_count
      FROM public.schema_migration_adoptions
      WHERE plan_sha256 = $1
    `,
    [plan.sha256]
  );
  const row = evidence.rows[0];
  if (!row) {
    throw new Error("Pre-existing migration adoption evidence does not contain the approved plan");
  }
  if (
    row.manifest_sha256 !== plan.value.manifestSha256 ||
    row.database_fingerprint_sha256 !== plan.value.databaseFingerprintSha256 ||
    row.approval_sha256 !== approval.sha256 ||
    !Buffer.from(row.plan_bytes).equals(plan.bytes) ||
    !Buffer.from(row.approval_bytes).equals(approval.bytes) ||
    row.receipt_count !== plan.value.ledger.receipts.length
  ) {
    throw new Error("Stored migration adoption evidence is missing, mutable, or does not match the approval");
  }
  const currentDatabase = await queryMigrationDatabaseFingerprint(client);
  if (canonicalJson(currentDatabase) !== canonicalJson(plan.value.database)) {
    throw new Error("Migration adoption database fingerprint changed after adoption");
  }
  const currentManifest = buildMigrationManifest(files);
  if (canonicalJson(currentManifest) !== canonicalJson(plan.value.manifest)) {
    throw new Error("Migration files changed after the approved adoption");
  }
  const inspection = await inspectMigrationLedger(client);
  const applied = validateMigrationLedgerRows(files, inspection.rows);
  assertStrictMigrationLedgerMetadata(inspection);
  if (applied.length < plan.value.ledger.receipts.length) {
    throw new Error("Migration ledger is missing receipts covered by the approved adoption");
  }
  for (let index = 0; index < plan.value.ledger.receipts.length; index += 1) {
    const approvedReceipt = plan.value.ledger.receipts[index]!;
    const currentReceipt = inspection.rows[index]!;
    if (
      currentReceipt.filename !== approvedReceipt.filename ||
      currentReceipt.sha256 !== approvedReceipt.sha256 ||
      currentReceipt.appliedAt !== approvedReceipt.appliedAt
    ) {
      throw new Error("Migration ledger receipts changed after the approved adoption");
    }
  }
  return {
    alreadyAdopted: true,
    planSha256: plan.sha256,
    receiptCount: plan.value.ledger.receipts.length
  };
}

export async function applyMigrationAdoption(
  client: PoolClient,
  migrationsDirectory: string,
  plan: CanonicalArtifact<MigrationAdoptionPlan>,
  approval: CanonicalArtifact<MigrationAdoptionApproval>
): Promise<MigrationAdoptionResult> {
  if (approval.value.approvedPlanSha256 !== plan.sha256) {
    throw new Error("Migration adoption approval does not approve the supplied plan artifact");
  }

  return withMigrationAdvisoryLock(client, async () => {
    await client.query("BEGIN");
    try {
      const table = await client.query<{ present: boolean }>(
        "SELECT to_regclass('public.schema_migrations') IS NOT NULL AS present"
      );
      if (table.rows[0]?.present !== true) {
        throw new Error("Migration adoption requires an existing nonempty legacy schema_migrations ledger");
      }
      await client.query("LOCK TABLE public.schema_migrations IN ACCESS EXCLUSIVE MODE");
      const files = await loadMigrationFiles(migrationsDirectory);

      const idempotent = await validateIdempotentAdoption(client, files, plan, approval);
      if (idempotent) {
        await client.query("COMMIT");
        return idempotent;
      }

      const livePlan = await buildMigrationAdoptionPlan(client, files);
      const livePlanBytes = Buffer.from(canonicalJson(livePlan), "utf8");
      if (!livePlanBytes.equals(plan.bytes)) {
        throw new Error("Live database or migration manifest does not match the approved adoption plan");
      }

      let inspection = await inspectMigrationLedger(client);
      if (!inspection.hasDigestColumn) {
        await client.query("ALTER TABLE public.schema_migrations ADD COLUMN sha256 text");
      }
      for (const receipt of plan.value.ledger.receipts) {
        const updated = await client.query(
          "UPDATE public.schema_migrations SET sha256 = $2 WHERE filename = $1 AND sha256 IS NULL",
          [receipt.filename, receipt.sha256]
        );
        if (updated.rowCount !== 1) {
          throw new Error(`Migration receipt ${JSON.stringify(receipt.filename)} changed during adoption`);
        }
      }

      inspection = await inspectMigrationLedger(client);
      validateMigrationLedgerRows(files, inspection.rows);
      await enforceMigrationLedgerDigestConstraints(client, inspection);
      assertStrictMigrationLedgerMetadata(await inspectMigrationLedger(client));
      await createAdoptionEvidenceTable(client);
      const evidenceReceipt = await client.query<{ plan_sha256: string }>(
        `
          INSERT INTO public.schema_migration_adoptions (
            plan_sha256, manifest_sha256, database_fingerprint_sha256,
            approval_sha256, plan_bytes, approval_bytes, receipt_count
          ) VALUES ($1, $2, $3, $4, $5, $6, $7)
          RETURNING plan_sha256
        `,
        [
          plan.sha256,
          plan.value.manifestSha256,
          plan.value.databaseFingerprintSha256,
          approval.sha256,
          plan.bytes,
          approval.bytes,
          plan.value.ledger.receipts.length
        ]
      );
      if (
        evidenceReceipt.rowCount !== 1 ||
        evidenceReceipt.rows[0]?.plan_sha256 !== plan.sha256
      ) {
        throw new Error("Migration adoption did not persist one exact immutable evidence row");
      }
      await enforceMigrationHistoryImmutability(client, "schema_migration_adoptions");
      if (!(await assertStrictAdoptionEvidenceTable(client))) {
        throw new Error("Migration adoption evidence table disappeared during adoption");
      }
      await client.query("COMMIT");
      return {
        alreadyAdopted: false,
        planSha256: plan.sha256,
        receiptCount: plan.value.ledger.receipts.length
      };
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    }
  });
}

export const migrationAdoptionInternals = {
  validateLegacyReceiptPrefix
};
