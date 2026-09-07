import assert from "node:assert/strict";
import { chmod, link, mkdir, readFile, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { mkdtemp, rm } from "node:fs/promises";
import {
  cleanupAbandonedDocumentUploads,
  detectUploadMediaType,
  discardStagedDocumentUpload,
  DocumentUploadError,
  normalizeMultipartUploadError,
  publishStagedDocumentUpload,
  stageDocumentUpload
} from "./documentUpload.js";

async function* chunks(...values: Uint8Array[]): AsyncGenerator<Uint8Array> {
  for (const value of values) yield value;
}

async function* prematurelyEndedChunks(): AsyncGenerator<Uint8Array> {
  yield Buffer.from("%PDF-1.7");
  throw new Error("Unexpected end of multipart data");
}

test("detects every supported upload format from magic bytes", () => {
  assert.equal(detectUploadMediaType(Buffer.from("%PDF-1.7")), "application/pdf");
  assert.equal(detectUploadMediaType(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])), "image/png");
  assert.equal(detectUploadMediaType(Buffer.from([0xff, 0xd8, 0xff, 0xe0])), "image/jpeg");
  assert.equal(detectUploadMediaType(Buffer.from("RIFFxxxxWEBP")), "image/webp");
  assert.equal(detectUploadMediaType(Buffer.from([0x49, 0x49, 0x2a, 0x00])), "image/tiff");
  assert.equal(detectUploadMediaType(Buffer.from("BM")), "image/bmp");
  assert.equal(detectUploadMediaType(Buffer.from("not-an-image")), null);
});

test("streams, hashes, and atomically publishes an immutable upload", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-test-"));
  try {
    const first = Buffer.from("%PDF-1.7\n");
    const second = Buffer.alloc(1024 * 1024, 0x61);
    const staged = await stageDocumentUpload(root, {
      filename: "guide.pdf",
      mimetype: "application/octet-stream",
      file: Object.assign(chunks(first, second), { truncated: false })
    });
    assert.equal(staged.sizeBytes, first.byteLength + second.byteLength);
    assert.equal((await stat(staged.stagingPath)).isFile(), true);
    await publishStagedDocumentUpload(staged);
    assert.equal((await stat(staged.storagePath)).mode & 0o777, 0o400);
    assert.deepEqual(await readFile(staged.storagePath), Buffer.concat([first, second]));
    await assert.rejects(stat(staged.stagingPath), /ENOENT/u);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("rejects unsupported, mismatched, truncated, and oversized streams without residue", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-reject-"));
  try {
    const cases = [
      { filename: "guide.txt", data: Buffer.from("plain text"), truncated: false, code: "unsupported_format" },
      { filename: "guide.pdf", mimetype: "image/png", data: Buffer.from("%PDF-1.7"), truncated: false, code: "media_type_mismatch" },
      { filename: "guide.png", data: Buffer.from("%PDF-1.7"), truncated: false, code: "extension_mismatch" },
      { filename: "guide.pdf", data: Buffer.from("%PDF-1.7"), truncated: true, code: "upload_too_large" },
      { filename: "guide.pdf", data: Buffer.from("%PDF-1.7 extra"), truncated: false, code: "upload_too_large", max: 4 }
    ] as const;
    for (const fixture of cases) {
      await assert.rejects(stageDocumentUpload(root, {
        filename: fixture.filename,
        ...("mimetype" in fixture ? { mimetype: fixture.mimetype } : {}),
        file: Object.assign(chunks(fixture.data), { truncated: fixture.truncated })
      }, "max" in fixture ? fixture.max : 1024), (error: unknown) => (
        error instanceof DocumentUploadError && error.code === fixture.code
      ));
    }
    const stagingEntries = await import("node:fs/promises").then(({ readdir }) => (
      readdir(path.join(root, ".upload-staging"))
    ));
    assert.deepEqual(stagingEntries, []);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("maps prematurely ended and malformed multipart input to bounded client errors", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-truncated-"));
  try {
    await assert.rejects(stageDocumentUpload(root, {
      filename: "guide.pdf",
      file: Object.assign(prematurelyEndedChunks(), { truncated: false })
    }), (error: unknown) => error instanceof DocumentUploadError
      && error.code === "truncated_upload"
      && error.statusCode === 400);
    const malformed = normalizeMultipartUploadError(Object.assign(new Error("parts"), {
      code: "FST_PARTS_LIMIT"
    }));
    assert.equal(malformed?.code, "invalid_multipart");
    assert.equal(malformed?.statusCode, 400);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("reuses an identical no-overwrite target and cleans abandoned staging files", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-dedupe-"));
  try {
    const uploadInput = () => ({
      filename: "guide.pdf",
      file: Object.assign(chunks(Buffer.from("%PDF-1.7\nbody")), { truncated: false })
    });
    const first = await stageDocumentUpload(root, uploadInput());
    await publishStagedDocumentUpload(first);
    const second = await stageDocumentUpload(root, uploadInput());
    await publishStagedDocumentUpload(second);
    assert.equal((await stat(second.storagePath)).nlink, 1);

    const stagingDirectory = path.join(root, ".upload-staging");
    await mkdir(stagingDirectory, { recursive: true });
    const abandoned = path.join(stagingDirectory, "upload-11111111-1111-4111-8111-111111111111.part");
    await writeFile(abandoned, "partial");
    await chmod(abandoned, 0o600);
    const removed = await cleanupAbandonedDocumentUploads(root, { now: Date.now() + 10_000, minimumAgeMs: 1 });
    assert.deepEqual(removed, [abandoned]);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("refuses to deduplicate onto a target that is not immutable", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-unsafe-dedupe-"));
  let staged: Awaited<ReturnType<typeof stageDocumentUpload>> | undefined;
  try {
    const bytes = Buffer.from("%PDF-1.7\nbody");
    staged = await stageDocumentUpload(root, {
      filename: "guide.pdf",
      file: Object.assign(chunks(bytes), { truncated: false })
    });
    await writeFile(staged.storagePath, bytes, { flag: "wx", mode: 0o600 });
    await chmod(staged.storagePath, 0o600);

    await assert.rejects(
      publishStagedDocumentUpload(staged),
      (error: unknown) => error instanceof DocumentUploadError && error.code === "unsafe_storage"
    );
    assert.equal((await stat(staged.storagePath)).mode & 0o777, 0o600);
    assert.deepEqual(await readFile(staged.storagePath), bytes);
  } finally {
    if (staged) await discardStagedDocumentUpload(staged);
    await rm(root, { recursive: true, force: true });
  }
});

test("concurrent duplicate publication keeps one immutable target and no staging residue", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-concurrent-"));
  try {
    const uploadInput = () => ({
      filename: "same-guide.pdf",
      file: Object.assign(chunks(Buffer.from("%PDF-1.7\nidentical")), { truncated: false })
    });
    const [first, second] = await Promise.all([
      stageDocumentUpload(root, uploadInput()),
      stageDocumentUpload(root, uploadInput())
    ]);
    assert.equal(first.storagePath, second.storagePath);

    await Promise.all([
      publishStagedDocumentUpload(first),
      publishStagedDocumentUpload(second)
    ]);

    const published = await stat(first.storagePath);
    assert.equal(published.nlink, 1);
    assert.deepEqual(await readFile(first.storagePath), Buffer.from("%PDF-1.7\nidentical"));
    const stagingEntries = await import("node:fs/promises").then(({ readdir }) => (
      readdir(path.join(root, ".upload-staging"))
    ));
    assert.deepEqual(stagingEntries, []);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("deduplicates while the winning publication still has its staging hard link", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-inflight-dedupe-"));
  try {
    const uploadInput = () => ({
      filename: "inflight-guide.pdf",
      file: Object.assign(chunks(Buffer.from("%PDF-1.7\ninflight")), { truncated: false })
    });
    const winner = await stageDocumentUpload(root, uploadInput());
    const duplicate = await stageDocumentUpload(root, uploadInput());
    await link(winner.stagingPath, winner.storagePath);
    assert.equal((await stat(winner.storagePath)).nlink, 2);

    await publishStagedDocumentUpload(duplicate);
    assert.equal((await stat(winner.storagePath)).nlink, 2);
    await discardStagedDocumentUpload(winner);
    assert.equal((await stat(winner.storagePath)).nlink, 1);
    assert.deepEqual(await readFile(winner.storagePath), Buffer.from("%PDF-1.7\ninflight"));
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("abandoned post-publication hard links are recovered without deleting the original", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-link-recovery-"));
  try {
    const staged = await stageDocumentUpload(root, {
      filename: "recovery.pdf",
      file: Object.assign(chunks(Buffer.from("%PDF-1.7\nrecovery")), { truncated: false })
    });
    await link(staged.stagingPath, staged.storagePath);
    assert.equal((await stat(staged.storagePath)).nlink, 2);

    const removed = await cleanupAbandonedDocumentUploads(root, {
      now: Date.now() + 10_000,
      minimumAgeMs: 1
    });
    assert.deepEqual(removed, [staged.stagingPath]);
    assert.equal((await stat(staged.storagePath)).nlink, 1);
    assert.deepEqual(await readFile(staged.storagePath), Buffer.from("%PDF-1.7\nrecovery"));
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("discard is idempotent after a deduplicated staged upload", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "rockingest-upload-discard-"));
  try {
    const staged = await stageDocumentUpload(root, {
      filename: "source.bmp",
      file: Object.assign(chunks(Buffer.from("BMpayload")), { truncated: false })
    });
    await discardStagedDocumentUpload(staged);
    await discardStagedDocumentUpload(staged);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
