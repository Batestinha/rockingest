import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { mkdtemp, open, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { SOURCE_UPLOAD_CHUNK_BYTES, MAX_SOURCE_UPLOAD_BYTES, type SourceUploadManifest } from "@topomare/rockingest-core";
import { createResumableUploadFile, resumableUploadPath, verifyResumableUpload, writeResumableUploadChunk } from "./resumableUploadFiles.js";

test("10 GB resumable source survives interrupted writes and committed retries beyond 4 GiB", {
  skip: process.env.ROCKINGEST_RUN_UPLOAD_LOAD_ACCEPTANCE === "1" ? false : "requires isolated 10 GB load acceptance",
  timeout: 600_000
}, async () => {
  const root = await mkdtemp(path.join(process.env.ROCKINGEST_TEST_STORAGE_ROOT ?? tmpdir(), "rockingest-resumable-load-"));
  const uploadId = randomUUID();
  const chunkBytes = SOURCE_UPLOAD_CHUNK_BYTES;
  const first = Buffer.alloc(chunkBytes, 0x20); first.write("%PDF-1.7\n");
  const repeated = Buffer.alloc(chunkBytes, 0x61);
  const chunks = Math.ceil(MAX_SOURCE_UPLOAD_BYTES / chunkBytes);
  const tail = repeated.subarray(0, MAX_SOURCE_UPLOAD_BYTES % chunkBytes);
  const digest = (value: Buffer) => createHash("sha256").update(value).digest("hex");
  const firstDigest = digest(first), repeatedDigest = digest(repeated), tailDigest = digest(tail);
  const manifest: SourceUploadManifest = { fileName: "resumable-maximum.pdf", mediaType: "application/pdf", sizeBytes: MAX_SOURCE_UPLOAD_BYTES, chunkSizeBytes: chunkBytes,
    chunkSha256s: Array.from({ length: chunks }, (_, index) => index === 0 ? firstDigest : index === chunks - 1 ? tailDigest : repeatedDigest) };
  const whole = createHash("sha256");
  const baseline = process.memoryUsage().rss; let peak = baseline; let committed = 0; let recoveryChecked = false;
  const watch = setInterval(() => { peak = Math.max(peak, process.memoryUsage().rss); }, 5);
  const stream = async function* (bytes: Buffer) { for (let at = 0; at < bytes.length; at += 64 * 1024) yield bytes.subarray(at, at + 64 * 1024); };
  try {
    await createResumableUploadFile(root, uploadId);
    for (let index = 0; index < chunks; index++) {
      const bytes = index === 0 ? first : index === chunks - 1 ? tail : repeated;
      const input = { storageRoot: root, uploadId, manifest, committedBytes: committed, offset: committed, declaredSha256: manifest.chunkSha256s[index]! };
      if (!recoveryChecked && committed > 2 ** 32) {
        await assert.rejects(writeResumableUploadChunk({ ...input, body: (async function* () { yield bytes.subarray(0, 512 * 1024); throw new Error("simulated connection loss"); })() }), /connection loss/);
        assert.equal((await stat(await resumableUploadPath(root, uploadId))).size, committed);
        // Simulate a process crash after a write, before its durable DB checkpoint.
        const handle = await open(await resumableUploadPath(root, uploadId), "r+");
        try { await handle.write(bytes.subarray(0, 1024), 0, 1024, committed); await handle.sync(); } finally { await handle.close(); }
        recoveryChecked = true;
      }
      committed = await writeResumableUploadChunk({ ...input, body: stream(bytes) }); whole.update(bytes);
      if (recoveryChecked && index === Math.floor(2 ** 32 / chunkBytes) + 1) {
        assert.equal(await writeResumableUploadChunk({ ...input, committedBytes: committed, body: stream(bytes) }), committed);
      }
    }
    manifest.expectedSha256 = whole.digest("hex");
    const result = await verifyResumableUpload({ storageRoot: root, uploadId, manifest });
    assert.equal(result.sizeBytes, 10_000_000_000); assert.equal(result.sha256, manifest.expectedSha256);
    assert.equal((await stat(result.stagingPath)).mode & 0o777, 0o400);
    assert.ok(recoveryChecked); assert.ok(peak - baseline < 128 * 1024 * 1024, `RSS growth ${peak - baseline} bytes`);
  } finally { clearInterval(watch); await rm(root, { recursive: true, force: true }); }
});
