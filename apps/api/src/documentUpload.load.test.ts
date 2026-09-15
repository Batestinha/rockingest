import assert from "node:assert/strict";
import { mkdtemp, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  discardStagedDocumentUpload,
  MAX_UPLOAD_BYTES,
  stageDocumentUpload
} from "./documentUpload.js";

const RUN_LOAD_ACCEPTANCE = process.env.ROCKINGEST_RUN_UPLOAD_LOAD_ACCEPTANCE === "1";
const CHUNK_BYTES = 1024 * 1024;
const MAX_RSS_GROWTH_BYTES = 96 * 1024 * 1024;

test("exactly 10 GB upload remains bounded to chunk-scale API memory", {
  skip: RUN_LOAD_ACCEPTANCE
    ? false
    : "set ROCKINGEST_RUN_UPLOAD_LOAD_ACCEPTANCE=1 in an isolated CI runner"
}, async () => {
  const root = await mkdtemp(path.join(process.env.ROCKINGEST_TEST_STORAGE_ROOT ?? tmpdir(), "rockingest-upload-load-"));
  const firstChunk = Buffer.alloc(CHUNK_BYTES, 0x20);
  firstChunk.write("%PDF-1.7\n", 0, "ascii");
  const repeatedChunk = Buffer.alloc(CHUNK_BYTES, 0x61);
  const baselineRss = process.memoryUsage().rss;
  let peakRss = baselineRss;

  async function* exactMaximumUpload(): AsyncGenerator<Uint8Array> {
    yield firstChunk;
    for (let offset = CHUNK_BYTES; offset < MAX_UPLOAD_BYTES; offset += CHUNK_BYTES) {
      peakRss = Math.max(peakRss, process.memoryUsage().rss);
      yield repeatedChunk.subarray(0, Math.min(CHUNK_BYTES, MAX_UPLOAD_BYTES - offset));
    }
  }

  try {
    const staged = await stageDocumentUpload(root, {
      filename: "maximum-size-guide.pdf",
      mimetype: "application/pdf",
      file: Object.assign(exactMaximumUpload(), { truncated: false })
    });
    peakRss = Math.max(peakRss, process.memoryUsage().rss);
    assert.equal(staged.sizeBytes, MAX_UPLOAD_BYTES);
    assert.equal((await stat(staged.stagingPath)).size, MAX_UPLOAD_BYTES);
    assert.ok(
      peakRss - baselineRss < MAX_RSS_GROWTH_BYTES,
      `upload RSS grew by ${peakRss - baselineRss} bytes`
    );
    await discardStagedDocumentUpload(staged);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
