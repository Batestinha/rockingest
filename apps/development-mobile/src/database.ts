import * as Crypto from "expo-crypto";
import * as SecureStore from "expo-secure-store";
import { type DB, open } from "@op-engineering/op-sqlite";
import { PILOT_SITE } from "./site";

const DATABASE_KEY_NAME = "topomare.m0.database-key";
const DATABASE_NAME = "topomare-field-m0.sqlite";

let databasePromise: Promise<DatabaseHandle> | undefined;

export type Observation = {
  id: string;
  siteId: string;
  note: string;
  latitude: number | null;
  longitude: number | null;
  photoUri: string | null;
  photoSha256: string | null;
  createdAt: string;
  syncState: "pending" | "synced";
};

export type NewObservation = Omit<Observation, "id" | "siteId" | "createdAt" | "syncState">;

export type DatabaseHandle = {
  db: DB;
  cipherVersion: string;
};

function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}

async function databaseKey(): Promise<string> {
  const existing = await SecureStore.getItemAsync(DATABASE_KEY_NAME);
  if (existing) {
    return existing;
  }

  const created = bytesToHex(await Crypto.getRandomBytesAsync(32));
  await SecureStore.setItemAsync(DATABASE_KEY_NAME, created, {
    keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY
  });
  return created;
}

async function createDatabase(): Promise<DatabaseHandle> {
  const encryptionKey = await databaseKey();
  const db = open({ name: DATABASE_NAME, encryptionKey });

  await db.execute("PRAGMA foreign_keys = ON");
  await db.execute("PRAGMA journal_mode = WAL");
  await db.execute(`
    CREATE TABLE IF NOT EXISTS observations (
      id TEXT PRIMARY KEY,
      site_id TEXT NOT NULL,
      note TEXT NOT NULL,
      latitude REAL,
      longitude REAL,
      photo_uri TEXT,
      photo_sha256 TEXT,
      created_at TEXT NOT NULL,
      sync_state TEXT NOT NULL CHECK (sync_state IN ('pending', 'synced'))
    )
  `);
  await db.execute(`
    CREATE TABLE IF NOT EXISTS pending_mutations (
      operation_id TEXT PRIMARY KEY,
      entity_type TEXT NOT NULL,
      entity_id TEXT NOT NULL,
      action TEXT NOT NULL,
      payload_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      attempt_count INTEGER NOT NULL DEFAULT 0,
      last_error TEXT
    )
  `);

  const cipherResult = await db.execute("PRAGMA cipher_version");
  const cipherVersion = String(cipherResult.rows[0]?.cipher_version ?? "unavailable");
  return { db, cipherVersion };
}

export function getDatabase(): Promise<DatabaseHandle> {
  databasePromise ??= createDatabase();
  return databasePromise;
}

function nullableNumber(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

function nullableString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

export async function listObservations(): Promise<Observation[]> {
  const { db } = await getDatabase();
  const result = await db.execute(`
    SELECT
      id,
      site_id,
      note,
      latitude,
      longitude,
      photo_uri,
      photo_sha256,
      created_at,
      sync_state
    FROM observations
    WHERE site_id = ?
    ORDER BY created_at DESC
  `, [PILOT_SITE.id]);

  return result.rows.map((row) => ({
    id: String(row.id),
    siteId: String(row.site_id),
    note: String(row.note),
    latitude: nullableNumber(row.latitude),
    longitude: nullableNumber(row.longitude),
    photoUri: nullableString(row.photo_uri),
    photoSha256: nullableString(row.photo_sha256),
    createdAt: String(row.created_at),
    syncState: row.sync_state === "synced" ? "synced" : "pending"
  }));
}

export async function saveObservation(input: NewObservation): Promise<Observation> {
  const { db } = await getDatabase();
  const observation: Observation = {
    id: Crypto.randomUUID(),
    siteId: PILOT_SITE.id,
    note: input.note.trim(),
    latitude: input.latitude,
    longitude: input.longitude,
    photoUri: input.photoUri,
    photoSha256: input.photoSha256,
    createdAt: new Date().toISOString(),
    syncState: "pending"
  };
  const operationId = Crypto.randomUUID();

  await db.transaction(async (tx) => {
    await tx.execute(
      `
        INSERT INTO observations (
          id, site_id, note, latitude, longitude, photo_uri, photo_sha256, created_at, sync_state
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      `,
      [
        observation.id,
        observation.siteId,
        observation.note,
        observation.latitude,
        observation.longitude,
        observation.photoUri,
        observation.photoSha256,
        observation.createdAt,
        observation.syncState
      ]
    );
    await tx.execute(
      `
        INSERT INTO pending_mutations (
          operation_id, entity_type, entity_id, action, payload_json, created_at
        ) VALUES (?, 'observation', ?, 'create', ?, ?)
      `,
      [operationId, observation.id, JSON.stringify(observation), observation.createdAt]
    );
  });

  return observation;
}

export async function pendingMutationCount(): Promise<number> {
  const { db } = await getDatabase();
  const result = await db.execute("SELECT count(*) AS count FROM pending_mutations");
  return Number(result.rows[0]?.count ?? 0);
}
