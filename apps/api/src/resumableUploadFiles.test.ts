import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { mkdtemp, open, readFile, rm, stat, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { MAX_SOURCE_UPLOAD_BYTES, SOURCE_UPLOAD_CHUNK_BYTES, SourceUploadManifestSchema, type SourceUploadManifest } from "@topomare/rockingest-core";
import { publishStagedDocumentUpload } from "./documentUpload.js";
import { createResumableUploadFile, removeResumableUploadFile, resumableUploadPath, verifyResumableUpload, writeResumableUploadChunk } from "./resumableUploadFiles.js";

const digest = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");
function manifestFor(bytes: Buffer): SourceUploadManifest {
  return SourceUploadManifestSchema.parse({ fileName: "guide.pdf", mediaType: "application/pdf", sizeBytes: bytes.length,
    chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES,
    chunkSha256s: Array.from({ length: Math.ceil(bytes.length / SOURCE_UPLOAD_CHUNK_BYTES) }, (_, i) => digest(bytes.subarray(i * SOURCE_UPLOAD_CHUNK_BYTES, (i + 1) * SOURCE_UPLOAD_CHUNK_BYTES))) });
}
async function* body(bytes: Uint8Array) { yield bytes; }
async function fixture(action: (root: string, id: string) => Promise<void>) {
  const root = await mkdtemp(path.join(tmpdir(), "resumable-upload-"));
  try { await action(root, randomUUID()); } finally { await rm(root, { recursive: true, force: true }); }
}

test("accepts exactly decimal 10GB and rejects one extra byte or an incomplete ordered manifest", () => {
  const candidate = { fileName: "guide.pdf", mediaType: "application/pdf", sizeBytes: MAX_SOURCE_UPLOAD_BYTES,
    chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES, chunkSha256s: Array(Math.ceil(MAX_SOURCE_UPLOAD_BYTES / SOURCE_UPLOAD_CHUNK_BYTES)).fill("a".repeat(64)) };
  assert.equal(SourceUploadManifestSchema.parse(candidate).sizeBytes, 10_000_000_000);
  assert.equal(SourceUploadManifestSchema.safeParse({ ...candidate, sizeBytes: MAX_SOURCE_UPLOAD_BYTES + 1 }).success, false);
  assert.equal(SourceUploadManifestSchema.safeParse({ ...candidate, chunkSha256s: candidate.chunkSha256s.slice(1) }).success, false);
  assert.equal(SourceUploadManifestSchema.safeParse({ ...candidate, sizeBytes: 0 }).success, false);
});

test("resumes after an uncommitted partial write; retries a committed chunk without duplicating bytes", () => fixture(async (root, id) => {
  const bytes = Buffer.alloc(SOURCE_UPLOAD_CHUNK_BYTES + 13, 83);
  bytes.write("%PDF-1.7\n");
  const manifest = manifestFor(bytes);
  await createResumableUploadFile(root, id);
  const first = bytes.subarray(0, SOURCE_UPLOAD_CHUNK_BYTES);
  const input = { storageRoot: root, uploadId: id, manifest, committedBytes: 0, offset: 0, declaredSha256: manifest.chunkSha256s[0]! };
  const checkpoint = await writeResumableUploadChunk({ ...input, body: body(first) });
  assert.equal(checkpoint, SOURCE_UPLOAD_CHUNK_BYTES);
  assert.equal(await writeResumableUploadChunk({ ...input, committedBytes: checkpoint, body: body(first) }), checkpoint);
  const filename = await resumableUploadPath(root, id);
  const crashed = await open(filename, "a");
  await crashed.write(Buffer.from("partial crash bytes"));
  await crashed.close();
  assert.equal(await writeResumableUploadChunk({ ...input, committedBytes: checkpoint, offset: checkpoint,
    declaredSha256: manifest.chunkSha256s[1]!, body: body(bytes.subarray(checkpoint)) }), bytes.length);
  const staged = await verifyResumableUpload({ storageRoot: root, uploadId: id, manifest });
  assert.equal(staged.sha256, digest(bytes));
  assert.deepEqual(await readFile(filename), bytes);
  assert.equal((await stat(filename)).mode & 0o777, 0o400);
  // Simulate process loss after immutable publication but before the DB commit.
  await publishStagedDocumentUpload(staged, { retainStaging: true });
  const again = await verifyResumableUpload({ storageRoot: root, uploadId: id, manifest });
  await publishStagedDocumentUpload(again, { retainStaging: true });
  await removeResumableUploadFile(root, id);
  assert.deepEqual(await readFile(staged.storagePath), bytes);
  assert.equal((await stat(staged.storagePath)).nlink, 1);
}));

test("bad, short, oversized and interrupted chunks roll back only uncommitted bytes", () => fixture(async (root, id) => {
  const bytes = Buffer.from("%PDF-1.7\nsource evidence");
  const manifest = manifestFor(bytes);
  await createResumableUploadFile(root, id);
  const input = { storageRoot: root, uploadId: id, manifest, committedBytes: 0, offset: 0, declaredSha256: manifest.chunkSha256s[0]! };
  await assert.rejects(writeResumableUploadChunk({ ...input, body: body(Buffer.alloc(bytes.length)) }), /checksum/u);
  await assert.rejects(writeResumableUploadChunk({ ...input, body: body(bytes.subarray(1)) }), /ended/u);
  await assert.rejects(writeResumableUploadChunk({ ...input, body: body(Buffer.concat([bytes, bytes])) }), /exceeds/u);
  async function* interrupted() { yield bytes.subarray(0, 5); throw new Error("connection lost"); }
  await assert.rejects(writeResumableUploadChunk({ ...input, body: interrupted() }), /connection lost/u);
  const filename = await resumableUploadPath(root, id);
  assert.equal((await stat(filename)).size, 0);
  await writeResumableUploadChunk({ ...input, body: body(bytes) });
  await assert.rejects(writeResumableUploadChunk({ ...input, committedBytes: bytes.length, body: body(Buffer.alloc(bytes.length)) }), /checksum/u);
  assert.deepEqual(await readFile(filename), bytes);
}));

test("missing committed bytes are never fabricated by retry cleanup", () => fixture(async (root, id) => {
  const bytes = Buffer.alloc(SOURCE_UPLOAD_CHUNK_BYTES + 1, 1);
  const manifest = manifestFor(bytes);
  await createResumableUploadFile(root, id);
  await assert.rejects(writeResumableUploadChunk({ storageRoot: root, uploadId: id, manifest, committedBytes: SOURCE_UPLOAD_CHUNK_BYTES,
    offset: SOURCE_UPLOAD_CHUNK_BYTES, declaredSha256: manifest.chunkSha256s[1]!, body: body(bytes.subarray(SOURCE_UPLOAD_CHUNK_BYTES)) }), /missing/u);
  assert.equal((await stat(await resumableUploadPath(root, id))).size, 0);
}));

test("completion detects stored-byte tampering and source format mismatch", () => fixture(async (root, id) => {
  const bytes = Buffer.from("%PDF-1.7\nevidence");
  const manifest = manifestFor(bytes);
  await createResumableUploadFile(root, id);
  await writeResumableUploadChunk({ storageRoot: root, uploadId: id, manifest, committedBytes: 0, offset: 0,
    declaredSha256: manifest.chunkSha256s[0]!, body: body(bytes) });
  await assert.rejects(verifyResumableUpload({ storageRoot: root, uploadId: id, manifest: { ...manifest, fileName: "guide.png" } }), /signature/u);
  const file = await open(await resumableUploadPath(root, id), "r+");
  await file.write(Buffer.from("X"), 0, 1, 12);
  await file.close();
  await assert.rejects(verifyResumableUpload({ storageRoot: root, uploadId: id, manifest }), /no longer matches/u);
}));

test("rejects path traversal and symlink staging without changing the target", () => fixture(async (root, id) => {
  await assert.rejects(resumableUploadPath(root, "../../target"), /identity/u);
  const filename = await resumableUploadPath(root, id);
  const target = path.join(root, "target.pdf");
  const targetHandle = await open(target, "wx", 0o600);
  await targetHandle.writeFile("%PDF-untouched");
  await targetHandle.close();
  await symlink(target, filename);
  const bytes = Buffer.from("%PDF-untouched");
  const manifest = manifestFor(bytes);
  await assert.rejects(writeResumableUploadChunk({ storageRoot: root, uploadId: id, manifest, committedBytes: 0, offset: 0,
    declaredSha256: manifest.chunkSha256s[0]!, body: body(bytes) }));
  assert.equal(await readFile(target, "utf8"), "%PDF-untouched");
}));
