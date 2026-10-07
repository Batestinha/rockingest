import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open, readdir } from "node:fs/promises";
import path from "node:path";
import type { PoolClient } from "pg";

const migrationFilenamePattern = /^(\d{3})_[a-z0-9]+(?:_[a-z0-9]+)*\.sql$/;
const sha256CharactersPattern = /^[0-9a-f]+$/;
const utf8Decoder = new TextDecoder("utf-8", { fatal: true });

export const migrationAdvisoryLockId = "724309652278495312";
export const migrationLedgerTable = "public.schema_migrations";

export type MigrationQueryable = Pick<PoolClient, "query">;

export interface MigrationFile {
  filename: string;
  version: number;
  size: number;
  sha256: string;
  bytes: Buffer;
  sql: string;
}

export interface MigrationManifestEntry {
  filename: string;
  position: number;
  sha256: string;
  size: number;
}

export interface MigrationManifest {
  formatVersion: 1;
  hashAlgorithm: "sha256";
  files: MigrationManifestEntry[];
}

export interface MigrationLedgerRow {
  filename: unknown;
  sha256: unknown;
  appliedAt: unknown;
}

export interface MigrationLedgerInspection {
  exists: boolean;
  relationKind: string | null;
  relationPersistence: string | null;
  rowLevelSecurityEnabled: boolean;
  unexpectedRuleCount: number;
  appliedAtColumnDefault: string | null;
  hasDigestColumn: boolean;
  digestColumnNullable: boolean;
  digestColumnDefault: string | null;
  digestFormatConstraintDefinition: string | null;
  hasFilenamePrimaryKey: boolean;
  hasValidMutationGuards: boolean;
  rows: MigrationLedgerRow[];
}

export interface MigrationRunResult {
  alreadyApplied: string[];
  applied: string[];
}

export interface MigrationRunOptions {
  maximumFilename?: string | undefined;
  onApplied?: (filename: string) => void;
}

export class MigrationLedgerAdoptionRequiredError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MigrationLedgerAdoptionRequiredError";
  }
}

function deterministicCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

export function sha256Hex(value: Buffer | string): string {
  return createHash("sha256").update(value).digest("hex");
}

export function isLowercaseSha256(value: unknown): value is string {
  return typeof value === "string" && value.length === 64 && sha256CharactersPattern.test(value);
}

function canonicalize(value: unknown): unknown {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return value;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new Error("Canonical JSON cannot contain a non-finite number");
    }
    return value;
  }
  if (Array.isArray(value)) {
    return value.map(canonicalize);
  }
  if (typeof value === "object") {
    const object = value as Record<string, unknown>;
    const result: Record<string, unknown> = {};
    for (const key of Object.keys(object).sort(deterministicCompare)) {
      const child = object[key];
      if (child === undefined) {
        throw new Error(`Canonical JSON cannot contain undefined at key ${key}`);
      }
      result[key] = canonicalize(child);
    }
    return result;
  }
  throw new Error(`Canonical JSON cannot contain ${typeof value}`);
}

export function canonicalJson(value: unknown): string {
  return `${JSON.stringify(canonicalize(value), null, 2)}\n`;
}

function decodeUtf8(bytes: Uint8Array, description: string): string {
  try {
    return utf8Decoder.decode(bytes);
  } catch {
    throw new Error(`${description} is not valid UTF-8`);
  }
}

function topLevelSqlStatements(sql: string, filename: string): string[][] {
  const statements: string[][] = [];
  let words: string[] = [];
  let index = 0;

  const finishStatement = () => {
    if (words.length > 0) {
      statements.push(words);
      words = [];
    }
  };

  while (index < sql.length) {
    const character = sql[index]!;
    const next = sql[index + 1];
    if (character === "-" && next === "-") {
      const newline = sql.indexOf("\n", index + 2);
      index = newline === -1 ? sql.length : newline + 1;
      continue;
    }
    if (character === "/" && next === "*") {
      let depth = 1;
      index += 2;
      while (index < sql.length && depth > 0) {
        if (sql[index] === "/" && sql[index + 1] === "*") {
          depth += 1;
          index += 2;
        } else if (sql[index] === "*" && sql[index + 1] === "/") {
          depth -= 1;
          index += 2;
        } else {
          index += 1;
        }
      }
      if (depth !== 0) {
        throw new Error(`Migration ${JSON.stringify(filename)} contains an unterminated block comment`);
      }
      continue;
    }
    if (character === "'" || character === '"') {
      const quote = character;
      const escapeStringPrefix =
        quote === "'" &&
        (sql[index - 1] === "E" || sql[index - 1] === "e") &&
        (index < 2 || !/[A-Za-z0-9_$]/.test(sql[index - 2]!));
      if (escapeStringPrefix && words.at(-1) === "E") {
        words.pop();
      }
      index += 1;
      let closed = false;
      while (index < sql.length) {
        if (sql[index] === "\\" && escapeStringPrefix) {
          index += 2;
          continue;
        }
        if (sql[index] === quote) {
          if (sql[index + 1] === quote) {
            index += 2;
            continue;
          }
          index += 1;
          closed = true;
          break;
        }
        index += 1;
      }
      if (!closed) {
        throw new Error(`Migration ${JSON.stringify(filename)} contains an unterminated quoted value`);
      }
      continue;
    }
    if (character === "$") {
      const tag = /^\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$/.exec(sql.slice(index))?.[0];
      if (tag) {
        const closingIndex = sql.indexOf(tag, index + tag.length);
        if (closingIndex === -1) {
          throw new Error(`Migration ${JSON.stringify(filename)} contains an unterminated dollar quote`);
        }
        index = closingIndex + tag.length;
        continue;
      }
    }
    if (character === ";") {
      finishStatement();
      index += 1;
      continue;
    }
    if (/[A-Za-z_]/.test(character)) {
      let end = index + 1;
      while (end < sql.length && /[A-Za-z0-9_$]/.test(sql[end]!)) {
        end += 1;
      }
      words.push(sql.slice(index, end).toUpperCase());
      index = end;
      continue;
    }
    index += 1;
  }
  finishStatement();
  return statements;
}

export function assertMigrationSqlSafety(sql: string, filename: string): void {
  const transactionCommands = new Set([
    "ABORT",
    "BEGIN",
    "COMMIT",
    "END",
    "RELEASE",
    "ROLLBACK",
    "SAVEPOINT"
  ]);
  const sessionEscapeFunctions = new Set([
    "PG_ADVISORY_UNLOCK",
    "PG_ADVISORY_UNLOCK_ALL",
    "PG_ADVISORY_UNLOCK_SHARED",
    "PG_CANCEL_BACKEND",
    "PG_TERMINATE_BACKEND",
    "SET_CONFIG"
  ]);
  if (/\bstandard_conforming_strings\b/i.test(sql)) {
    throw new Error(
      `Migration ${JSON.stringify(filename)} may not change standard_conforming_strings`
    );
  }
  for (const words of topLevelSqlStatements(sql, filename)) {
    const first = words[0]!;
    if (
      transactionCommands.has(first) ||
      first === "RESET" ||
      first === "SET" ||
      (first === "START" && words[1] === "TRANSACTION") ||
      (first === "PREPARE" && words[1] === "TRANSACTION") ||
      (first === "DISCARD" && words[1] === "ALL")
    ) {
      throw new Error(
        `Migration ${JSON.stringify(filename)} contains forbidden top-level transaction or session control ${first}`
      );
    }
    const escape = words.find((word) => sessionEscapeFunctions.has(word));
    if (escape) {
      throw new Error(
        `Migration ${JSON.stringify(filename)} contains forbidden session escape function ${escape}`
      );
    }
  }
}

export async function loadMigrationFiles(directory: string): Promise<MigrationFile[]> {
  const entries = await readdir(directory, { encoding: "buffer", withFileTypes: true });
  const files: MigrationFile[] = [];
  const filenames = new Set<string>();
  const versions = new Map<number, string>();

  for (const entry of entries) {
    const filename = decodeUtf8(entry.name, "Migration filename");
    if (!entry.isFile()) {
      const kind = entry.isSymbolicLink() ? "symbolic link" : "non-regular file";
      throw new Error(`Migration directory entry ${JSON.stringify(filename)} is a ${kind}`);
    }

    const match = migrationFilenamePattern.exec(filename);
    if (!match || match[0].length !== filename.length) {
      throw new Error(`Invalid migration filename ${JSON.stringify(filename)}`);
    }
    if (filenames.has(filename)) {
      throw new Error(`Duplicate migration filename ${JSON.stringify(filename)}`);
    }
    filenames.add(filename);

    const version = Number.parseInt(match[1]!, 10);
    if (version === 0) {
      throw new Error(`Migration version must be greater than zero in ${JSON.stringify(filename)}`);
    }
    const duplicateVersion = versions.get(version);
    if (duplicateVersion) {
      throw new Error(
        `Duplicate migration version ${match[1]} in ${JSON.stringify(duplicateVersion)} and ${JSON.stringify(filename)}`
      );
    }
    versions.set(version, filename);

    const fullPath = path.join(directory, filename);
    let handle;
    try {
      handle = await open(fullPath, constants.O_RDONLY | constants.O_NOFOLLOW);
      const fileStat = await handle.stat();
      if (!fileStat.isFile()) {
        throw new Error(`Migration ${JSON.stringify(filename)} is not a regular file`);
      }
      const bytes = await handle.readFile();
      const sql = decodeUtf8(bytes, `Migration ${JSON.stringify(filename)}`);
      assertMigrationSqlSafety(sql, filename);
      files.push({
        filename,
        version,
        size: bytes.byteLength,
        sha256: sha256Hex(bytes),
        bytes,
        sql
      });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ELOOP") {
        throw new Error(`Migration ${JSON.stringify(filename)} is a symbolic link`);
      }
      throw error;
    } finally {
      await handle?.close();
    }
  }

  files.sort((left, right) => deterministicCompare(left.filename, right.filename));
  for (let index = 0; index < files.length; index += 1) {
    const expectedVersion = index + 1;
    if (files[index]!.version !== expectedVersion) {
      throw new Error(
        `Migration versions must be continuous from 001; expected ${String(expectedVersion).padStart(3, "0")} but found ${String(files[index]!.version).padStart(3, "0")}`
      );
    }
  }
  return files;
}

export function selectMigrationFilesThrough(
  files: readonly MigrationFile[],
  maximumFilename: string | undefined
): readonly MigrationFile[] {
  if (maximumFilename === undefined) {
    return files;
  }
  const ceilingIndex = files.findIndex((file) => file.filename === maximumFilename);
  if (ceilingIndex === -1) {
    throw new Error(
      `Migration ceiling ${JSON.stringify(maximumFilename)} is not an exact migration filename`
    );
  }
  return files.slice(0, ceilingIndex + 1);
}

export function buildMigrationManifest(files: readonly MigrationFile[]): MigrationManifest {
  return {
    formatVersion: 1,
    hashAlgorithm: "sha256",
    files: files.map((file, index) => ({
      filename: file.filename,
      position: index + 1,
      sha256: file.sha256,
      size: file.size
    }))
  };
}

export async function findMigrationDirectory(startDirectory = process.cwd()): Promise<string> {
  const candidates = [
    path.resolve(startDirectory, "db/migrations"),
    path.resolve(startDirectory, "../../db/migrations"),
    path.resolve(startDirectory, "../../../db/migrations")
  ];

  for (const candidate of candidates) {
    try {
      const candidateStat = await lstat(candidate);
      if (candidateStat.isSymbolicLink() || !candidateStat.isDirectory()) {
        throw new Error(`Migration directory candidate ${candidate} is not a regular directory`);
      }
      return candidate;
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ENOENT" || code === "ENOTDIR") {
        continue;
      }
      throw error;
    }
  }

  throw new Error(`Could not find db/migrations from ${startDirectory}`);
}

export async function withMigrationAdvisoryLock<T>(
  client: MigrationQueryable,
  operation: () => Promise<T>
): Promise<T> {
  await client.query("SELECT pg_advisory_lock($1::bigint)", [migrationAdvisoryLockId]);
  try {
    return await operation();
  } finally {
    await client.query("SELECT pg_advisory_unlock($1::bigint)", [migrationAdvisoryLockId]);
  }
}

export async function inspectMigrationLedger(
  client: MigrationQueryable
): Promise<MigrationLedgerInspection> {
  const tableResult = await client.query<{
    relation_kind: string;
    relation_persistence: string;
    row_level_security: boolean;
    table_oid: string;
  }>(
    `
      SELECT c.oid::text AS table_oid,
             c.relkind AS relation_kind,
             c.relpersistence AS relation_persistence,
             c.relrowsecurity OR c.relforcerowsecurity AS row_level_security
      FROM pg_class c
      WHERE c.oid = to_regclass('public.schema_migrations')
    `
  );
  if (tableResult.rows.length === 0) {
    return {
      exists: false,
      relationKind: null,
      relationPersistence: null,
      rowLevelSecurityEnabled: false,
      unexpectedRuleCount: 0,
      appliedAtColumnDefault: null,
      hasDigestColumn: false,
      digestColumnNullable: true,
      digestColumnDefault: null,
      digestFormatConstraintDefinition: null,
      hasFilenamePrimaryKey: false,
      hasValidMutationGuards: false,
      rows: []
    };
  }

  const columnsResult = await client.query<{
    column_default: string | null;
    column_name: string;
    data_type: string;
    is_nullable: "YES" | "NO";
  }>(
    `
      SELECT column_name, data_type, is_nullable, column_default
      FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'schema_migrations'
    `
  );
  const columns = new Map(columnsResult.rows.map((column) => [column.column_name, column]));
  const filenameColumn = columns.get("filename");
  const appliedAtColumn = columns.get("applied_at");
  if (filenameColumn?.data_type !== "text" || filenameColumn.is_nullable !== "NO") {
    throw new Error("schema_migrations.filename must be a non-null text column");
  }
  if (appliedAtColumn?.data_type !== "timestamp with time zone" || appliedAtColumn.is_nullable !== "NO") {
    throw new Error("schema_migrations.applied_at must be a non-null timestamptz column");
  }

  const digestColumn = columns.get("sha256");
  if (digestColumn && digestColumn.data_type !== "text") {
    throw new Error("schema_migrations.sha256 must be a text column");
  }
  const constraintResult = await client.query<{ definition: string }>(
    `
      SELECT pg_get_constraintdef(oid, true) AS definition
      FROM pg_constraint
      WHERE conrelid = 'public.schema_migrations'::regclass
        AND conname = 'schema_migrations_sha256_format'
        AND contype = 'c'
        AND convalidated
    `
  );
  const rulesResult = await client.query<{ count: number }>(
    `
      SELECT count(*)::int AS count
      FROM pg_rewrite
      WHERE ev_class = 'public.schema_migrations'::regclass
    `
  );
  const primaryKeyResult = await client.query<{ present: boolean }>(
    `
      SELECT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.schema_migrations'::regclass
          AND contype = 'p'
          AND pg_get_constraintdef(oid, true) = 'PRIMARY KEY (filename)'
      ) AS present
    `
  );
  const guardResult = await client.query<{ valid: boolean }>(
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
               (t.tgname = 'schema_migrations_reject_row_mutation' AND t.tgtype = 27)
               OR (t.tgname = 'schema_migrations_reject_truncate' AND t.tgtype = 34)
             )
             AND bool_and(
               regexp_replace(p.prosrc, '\\s+', '', 'g') =
               'BEGINRAISEEXCEPTION''schemamigrationhistoryisappend-only'';END;'
             ) AS valid
      FROM pg_trigger t
      JOIN pg_proc p ON p.oid = t.tgfoid
      JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
      WHERE t.tgrelid = 'public.schema_migrations'::regclass
        AND NOT t.tgisinternal
    `
  );
  const digestSelect = digestColumn ? "sha256" : "NULL::text AS sha256";
  const rowsResult = await client.query<{
    applied_at: string;
    filename: string;
    sha256: string | null;
  }>(
    `
      SELECT filename, ${digestSelect},
             to_char(applied_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS applied_at
      FROM public.schema_migrations
      ORDER BY filename COLLATE "C" ASC
    `
  );

  return {
    exists: true,
    relationKind: tableResult.rows[0]!.relation_kind,
    relationPersistence: tableResult.rows[0]!.relation_persistence,
    rowLevelSecurityEnabled: tableResult.rows[0]!.row_level_security,
    unexpectedRuleCount: rulesResult.rows[0]?.count ?? 0,
    appliedAtColumnDefault: appliedAtColumn.column_default,
    hasDigestColumn: Boolean(digestColumn),
    digestColumnNullable: digestColumn?.is_nullable !== "NO",
    digestColumnDefault: digestColumn?.column_default ?? null,
    digestFormatConstraintDefinition: constraintResult.rows[0]?.definition ?? null,
    hasFilenamePrimaryKey: primaryKeyResult.rows[0]?.present === true,
    hasValidMutationGuards: guardResult.rows[0]?.valid === true,
    rows: rowsResult.rows.map((row) => ({
      filename: row.filename,
      sha256: row.sha256,
      appliedAt: row.applied_at
    }))
  };
}

export function validateMigrationLedgerRows(
  files: readonly MigrationFile[],
  rows: readonly MigrationLedgerRow[]
): string[] {
  if (rows.length > files.length) {
    throw new Error(
      `Migration ledger has ${rows.length} receipts, but disk has only ${files.length} migration files`
    );
  }

  const applied: string[] = [];
  for (let index = 0; index < rows.length; index += 1) {
    const row = rows[index]!;
    const expected = files[index]!;
    if (typeof row.filename !== "string") {
      throw new Error(`Migration ledger row ${index + 1} has an invalid filename`);
    }
    if (row.filename !== expected.filename) {
      const diskIndex = files.findIndex((file) => file.filename === row.filename);
      if (diskIndex === -1) {
        throw new Error(`Migration ledger contains unknown receipt ${JSON.stringify(row.filename)}`);
      }
      if (diskIndex > index) {
        throw new Error(
          `Migration ledger is missing receipt ${JSON.stringify(expected.filename)} before ${JSON.stringify(row.filename)}`
        );
      }
      throw new Error(
        `Migration ledger receipt ${JSON.stringify(row.filename)} is out of order; expected ${JSON.stringify(expected.filename)}`
      );
    }
    if (!isLowercaseSha256(row.sha256)) {
      throw new Error(
        `Migration receipt ${JSON.stringify(row.filename)} must contain an exact lowercase SHA-256 digest`
      );
    }
    if (row.sha256 !== expected.sha256) {
      throw new Error(
        `Migration ${JSON.stringify(row.filename)} does not match its recorded SHA-256 digest`
      );
    }
    if (typeof row.appliedAt !== "string" || row.appliedAt.length === 0) {
      throw new Error(`Migration receipt ${JSON.stringify(row.filename)} has an invalid applied_at value`);
    }
    applied.push(row.filename);
  }
  return applied;
}

function hasValidDigestConstraint(inspection: MigrationLedgerInspection): boolean {
  const normalized = inspection.digestFormatConstraintDefinition?.replace(/\s+/g, "");
  return (
    normalized === "CHECK(octet_length(sha256)=64ANDsha256~'^[0-9a-f]+$'::text)" ||
    normalized === "CHECK(((octet_length(sha256)=64)AND(sha256~'^[0-9a-f]+$'::text)))"
  );
}

export function assertStrictMigrationLedgerMetadata(inspection: MigrationLedgerInspection): void {
  if (
    inspection.relationKind !== "r" ||
    inspection.relationPersistence !== "p" ||
    inspection.rowLevelSecurityEnabled ||
    inspection.unexpectedRuleCount !== 0
  ) {
    throw new Error(
      "schema_migrations must be an ordinary persistent table without row-level security or rewrite rules"
    );
  }
  if (!inspection.hasFilenamePrimaryKey) {
    throw new Error("schema_migrations.filename must be the ledger primary key");
  }
  if (inspection.appliedAtColumnDefault !== "clock_timestamp()") {
    throw new Error("schema_migrations.applied_at must default to clock_timestamp()");
  }
  if (!inspection.hasDigestColumn) {
    throw new Error("Hashed schema_migrations ledger is missing its sha256 column");
  }
  if (inspection.digestColumnNullable) {
    throw new Error("Hashed schema_migrations ledger must enforce non-null SHA-256 receipts");
  }
  if (inspection.digestColumnDefault !== null) {
    throw new Error("schema_migrations.sha256 must not have a default value");
  }
  if (!hasValidDigestConstraint(inspection)) {
    throw new Error("schema_migrations has no valid exact lowercase SHA-256 format constraint");
  }
  if (!inspection.hasValidMutationGuards) {
    throw new Error("schema_migrations append-only guards are missing or invalid");
  }
}

async function createStrictMigrationLedger(client: MigrationQueryable): Promise<void> {
  await client.query(`
    CREATE TABLE public.schema_migrations (
      filename text PRIMARY KEY,
      sha256 text NOT NULL,
      applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      CONSTRAINT schema_migrations_sha256_format
        CHECK (octet_length(sha256) = 64 AND sha256 ~ '^[0-9a-f]+$')
    )
  `);
}

export async function enforceMigrationLedgerDigestConstraints(
  client: MigrationQueryable,
  inspection: MigrationLedgerInspection
): Promise<void> {
  if (!inspection.hasFilenamePrimaryKey) {
    await client.query(
      "ALTER TABLE public.schema_migrations ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (filename)"
    );
  }
  if (inspection.appliedAtColumnDefault !== "clock_timestamp()") {
    await client.query(
      "ALTER TABLE public.schema_migrations ALTER COLUMN applied_at SET DEFAULT clock_timestamp()"
    );
  }
  if (!inspection.hasDigestColumn) {
    await client.query("ALTER TABLE public.schema_migrations ADD COLUMN sha256 text");
  }
  if (inspection.digestColumnDefault !== null) {
    await client.query("ALTER TABLE public.schema_migrations ALTER COLUMN sha256 DROP DEFAULT");
  }
  if (inspection.digestColumnNullable || !inspection.hasDigestColumn) {
    await client.query("ALTER TABLE public.schema_migrations ALTER COLUMN sha256 SET NOT NULL");
  }
  const constraintIsValid = hasValidDigestConstraint(inspection);
  if (inspection.digestFormatConstraintDefinition !== null && !constraintIsValid) {
    await client.query(
      "ALTER TABLE public.schema_migrations DROP CONSTRAINT schema_migrations_sha256_format"
    );
  }
  if (!constraintIsValid) {
    await client.query(`
      ALTER TABLE public.schema_migrations
      ADD CONSTRAINT schema_migrations_sha256_format
      CHECK (octet_length(sha256) = 64 AND sha256 ~ '^[0-9a-f]+$')
    `);
  }
  await enforceMigrationHistoryImmutability(client, "schema_migrations");
}

export async function enforceMigrationHistoryImmutability(
  client: MigrationQueryable,
  tableName: "schema_migrations" | "schema_migration_adoptions"
): Promise<void> {
  await client.query(`
    CREATE OR REPLACE FUNCTION public.reject_schema_migration_history_mutation()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $migration_history_guard$
    BEGIN
      RAISE EXCEPTION 'schema migration history is append-only';
    END;
    $migration_history_guard$
  `);
  await client.query(`DROP TRIGGER IF EXISTS ${tableName}_reject_row_mutation ON public.${tableName}`);
  await client.query(`DROP TRIGGER IF EXISTS ${tableName}_reject_truncate ON public.${tableName}`);
  await client.query(`
    CREATE TRIGGER ${tableName}_reject_row_mutation
    BEFORE UPDATE OR DELETE ON public.${tableName}
    FOR EACH ROW
    EXECUTE FUNCTION public.reject_schema_migration_history_mutation()
  `);
  await client.query(`
    CREATE TRIGGER ${tableName}_reject_truncate
    BEFORE TRUNCATE ON public.${tableName}
    FOR EACH STATEMENT
    EXECUTE FUNCTION public.reject_schema_migration_history_mutation()
  `);
}

export async function prepareMigrationLedger(
  client: MigrationQueryable,
  files: readonly MigrationFile[]
): Promise<string[]> {
  const inspection = await inspectMigrationLedger(client);
  if (!inspection.exists || inspection.rows.length === 0) {
    await client.query("BEGIN");
    try {
      const lockedInspection = await inspectMigrationLedger(client);
      if (lockedInspection.exists) {
        await client.query("LOCK TABLE public.schema_migrations IN ACCESS EXCLUSIVE MODE");
      }
      const currentInspection = await inspectMigrationLedger(client);
      if (currentInspection.rows.length > 0) {
        if (
          !currentInspection.hasDigestColumn ||
          currentInspection.rows.some((row) => row.sha256 === null)
        ) {
          throw new MigrationLedgerAdoptionRequiredError(
            "Nonempty legacy schema_migrations ledger appeared during bootstrap; ordinary startup will not adopt it."
          );
        }
        const applied = validateMigrationLedgerRows(files, currentInspection.rows);
        assertStrictMigrationLedgerMetadata(currentInspection);
        await client.query("COMMIT");
        return applied;
      }
      if (!currentInspection.exists) {
        await createStrictMigrationLedger(client);
        await enforceMigrationHistoryImmutability(client, "schema_migrations");
      } else {
        await enforceMigrationLedgerDigestConstraints(client, currentInspection);
      }
      assertStrictMigrationLedgerMetadata(await inspectMigrationLedger(client));
      await client.query("COMMIT");
      return [];
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    }
  }

  if (!inspection.hasDigestColumn || inspection.rows.some((row) => row.sha256 === null)) {
    throw new MigrationLedgerAdoptionRequiredError(
      "Nonempty legacy schema_migrations ledger has no complete digest receipts; ordinary startup will not adopt it. Run the explicit offline migration-ledger adoption procedure."
    );
  }

  const applied = validateMigrationLedgerRows(files, inspection.rows);
  assertStrictMigrationLedgerMetadata(inspection);
  return applied;
}

export async function applyPendingMigrations(
  client: MigrationQueryable,
  files: readonly MigrationFile[],
  appliedFilenames: readonly string[],
  onApplied: (filename: string) => void = () => undefined
): Promise<MigrationRunResult> {
  const appliedSet = new Set(appliedFilenames);
  const newlyApplied: string[] = [];

  for (const file of files) {
    if (appliedSet.has(file.filename)) {
      continue;
    }

    await client.query("BEGIN");
    try {
      await client.query("SET LOCAL standard_conforming_strings = on");
      await client.query(file.sql);
      const receipt = await client.query<{ filename: string; sha256: string }>(
        "INSERT INTO public.schema_migrations (filename, sha256) VALUES ($1, $2) RETURNING filename, sha256",
        [file.filename, file.sha256]
      );
      if (
        receipt.rowCount !== 1 ||
        receipt.rows[0]?.filename !== file.filename ||
        receipt.rows[0]?.sha256 !== file.sha256
      ) {
        throw new Error(`Migration ${JSON.stringify(file.filename)} did not persist one exact receipt`);
      }
      await client.query("COMMIT");
    } catch (error) {
      await client.query("ROLLBACK");
      throw error;
    }
    newlyApplied.push(file.filename);
    onApplied(file.filename);
  }

  return { alreadyApplied: [...appliedFilenames], applied: newlyApplied };
}

export async function runMigrationLedger(
  lockClient: MigrationQueryable,
  migrationClient: MigrationQueryable,
  migrationsDirectory: string,
  options: MigrationRunOptions | ((filename: string) => void) = {}
): Promise<MigrationRunResult> {
  if (lockClient === migrationClient) {
    throw new Error("Migration advisory lock and SQL execution require separate database sessions");
  }
  return withMigrationAdvisoryLock(lockClient, async () => {
    const files = await loadMigrationFiles(migrationsDirectory);
    const normalizedOptions = typeof options === "function" ? { onApplied: options } : options;
    const applicableFiles = selectMigrationFilesThrough(files, normalizedOptions.maximumFilename);
    // Inspect receipts against the complete immutable chain. This deliberately
    // permits an older, compatible release to restart after a later phase has
    // applied more migrations, while never applying beyond its signed ceiling.
    const applied = await prepareMigrationLedger(migrationClient, files);
    return applyPendingMigrations(
      migrationClient,
      applicableFiles,
      applied,
      normalizedOptions.onApplied
    );
  });
}

export const migrationLedgerInternals = {
  migrationFilenamePattern,
  sha256CharactersPattern,
  topLevelSqlStatements
};
