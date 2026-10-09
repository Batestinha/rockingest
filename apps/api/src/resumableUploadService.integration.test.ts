import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { mkdtemp, rm, stat, utimes } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import pg from "pg";
import { SOURCE_UPLOAD_CHUNK_BYTES, type SourceUploadManifest } from "@topomare/rockingest-core";
import { findMigrationDirectory, runMigrationLedger } from "./migrationLedger.js";
import { createResumableUploadFile, resumableUploadPath } from "./resumableUploadFiles.js";
import { ResumableUploadService } from "./resumableUploadService.js";

test("resumable upload transactions preserve identity, retry receipts and source bytes across concurrency", {
  skip: process.env.ROCKINGEST_UPLOAD_DB_TEST_REQUIRED !== "1" ? "requires isolated upload database lane" : false
}, async () => {
  assert.ok(process.env.DATABASE_URL, "DATABASE_URL is required");
  const connection = new URL(process.env.DATABASE_URL!);
  connection.pathname = "/postgres";
  const admin = new pg.Pool({ connectionString: connection.toString(), max: 2 });
  const databaseName = `upload_test_${randomUUID().replaceAll("-", "")}`;
  await admin.query(`CREATE DATABASE ${databaseName}`);
  connection.pathname = `/${databaseName}`;
  const database = new pg.Pool({ connectionString: connection.toString(), max: 6 });
  const root = await mkdtemp(path.join(process.env.ROCKINGEST_TEST_STORAGE_ROOT ?? tmpdir(), "resumable-db-test-"));
  try {
    const locker = await database.connect();
    const migrator = await database.connect();
    try { await runMigrationLedger(locker, migrator, await findMigrationDirectory()); }
    finally { locker.release(); migrator.release(); }
    const service = new ResumableUploadService(database, root);
    const owner = randomUUID();
    const other = randomUUID();
    const bytes = Buffer.from("%PDF-1.7\nimmutable source\n");
    const sha256 = createHash("sha256").update(bytes).digest("hex");
    const manifest: SourceUploadManifest = { fileName: "guide.pdf", sizeBytes: bytes.length,
      mediaType: "application/pdf", chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES, chunkSha256s: [sha256] };
    const request = { requestId: randomUUID(), manifest };
    const [created, retried] = await Promise.all([service.create(owner, request), service.create(owner, request)]);
    assert.equal(created.uploadId, retried.uploadId);
    await assert.rejects(service.get(other, created.uploadId), /not found/u);
    await assert.rejects(service.chunk(other, created.uploadId, 0, sha256, (async function* () { yield bytes; })()), /not found/u);
    await assert.rejects(service.create(owner, { ...request, manifest: { ...manifest, fileName: "different.pdf" } }), /different source/u);
    await assert.rejects(service.complete(owner, created.uploadId), /every chunk/u);
    const write = () => service.chunk(owner, created.uploadId, 0, sha256, (async function* () { yield bytes; })());
    const checkpoints = await Promise.all([write(), write()]);
    assert.equal(checkpoints[0]!.committedBytes, bytes.length);
    assert.equal(checkpoints[1]!.committedBytes, bytes.length);
    const first = await service.complete(owner, created.uploadId);
    // Simulates a response lost after the transaction committed.
    const replay = await service.complete(owner, created.uploadId);
    assert.deepEqual(JSON.parse(JSON.stringify(replay)), JSON.parse(JSON.stringify(first)));
    assert.equal((await database.query("SELECT count(*)::int AS count FROM source_documents")).rows[0].count, 0);
    assert.equal((await database.query("SELECT count(*)::int AS count FROM ingestion_runs")).rows[0].count, 0);
    const document = (await database.query("SELECT received_path AS storage_path FROM source_captures")).rows[0];
    assert.equal((await database.query("SELECT count(*)::int AS count FROM capture_preparation_jobs")).rows[0].count, 1);
    assert.equal((await stat(document.storage_path)).mode & 0o777, 0o400);
    assert.equal((await stat(document.storage_path)).nlink, 1);
    await assert.rejects(service.cancel(owner, created.uploadId), /completed/u);
    await assert.rejects(database.query("UPDATE source_upload_sessions SET manifest='{}'::jsonb WHERE id=$1", [created.uploadId]), /immutable/u);
    await assert.rejects(database.query("UPDATE source_upload_sessions SET completion_result='{}'::jsonb WHERE id=$1", [created.uploadId]), /immutable/u);
    await assert.rejects(database.query("DELETE FROM source_upload_sessions WHERE id=$1", [created.uploadId]), /may not be deleted/u);
    const duplicate = await service.create(owner, { ...request, requestId: randomUUID() });
    await service.chunk(owner, duplicate.uploadId, 0, sha256, (async function* () { yield bytes; })());
    const duplicateReceipt = await service.complete(owner, duplicate.uploadId);
    assert.notEqual((duplicateReceipt.capture as { id: string }).id, (first.capture as { id: string }).id);
    assert.equal((await database.query("SELECT count(*)::int AS count FROM source_captures")).rows[0].count, 2);
    assert.equal((await database.query("SELECT count(*)::int AS count FROM ingestion_runs")).rows[0].count, 0);
    const cancel = await service.create(owner, { ...request, requestId: randomUUID() });
    assert.equal((await service.cancel(owner, cancel.uploadId)).status, "cancelled");
    assert.equal((await service.cancel(owner, cancel.uploadId)).status, "cancelled");
    await assert.rejects(stat(await resumableUploadPath(root, cancel.uploadId)), { code: "ENOENT" });
    const expired = await service.create(owner, { ...request, requestId: randomUUID() });
    await database.query("UPDATE source_upload_sessions SET expires_at=now()-interval '1 hour' WHERE id=$1", [expired.uploadId]);
    assert.equal((await service.get(owner, expired.uploadId)).status, "expired");
    await assert.rejects(service.chunk(owner, expired.uploadId, 0, sha256, (async function* () { yield bytes; })()), /expired/u);
    const orphan = randomUUID();
    await createResumableUploadFile(root, orphan);
    await utimes(await resumableUploadPath(root, orphan), new Date(0), new Date(0));
    assert.equal(await service.cleanupExpired(), 2);
    assert.equal(await service.cleanupExpired(), 0);
    await assert.rejects(stat(await resumableUploadPath(root, expired.uploadId)), { code: "ENOENT" });
    await assert.rejects(stat(await resumableUploadPath(root, orphan)), { code: "ENOENT" });
    assert.equal((await stat(document.storage_path)).size, bytes.length);
  } finally {
    await database.end();
    // Do not terminate pooled connections that are still closing after end().
    try { await admin.query(`DROP DATABASE ${databaseName}`); }
    finally {
      await admin.end();
      await rm(root, { recursive: true, force: true });
    }
  }
});
