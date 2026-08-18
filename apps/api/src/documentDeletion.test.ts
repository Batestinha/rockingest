import assert from "node:assert/strict";
import test from "node:test";

import {
  documentOriginalAvailable,
  documentOriginalDeletedAt,
  isStoragePathInsideRoot,
  uniqueStoragePaths
} from "./documentDeletion.js";

test("detects original file deletion metadata", () => {
  assert.equal(documentOriginalAvailable({}), true);
  assert.equal(documentOriginalDeletedAt({}), null);
  assert.equal(documentOriginalAvailable({ originalDeletedAt: "2026-07-17T12:00:00Z" }), false);
  assert.equal(documentOriginalAvailable({ originalDeletedAt: null }), false);
  assert.equal(documentOriginalDeletedAt({ originalDeletedAt: "2026-07-17T12:00:00Z" }), "2026-07-17T12:00:00Z");
  assert.equal(documentOriginalDeletedAt({ originalDeletedAt: null }), null);
});

test("deduplicates non-empty storage paths", () => {
  assert.deepEqual(
    uniqueStoragePaths(["/tmp/a.pdf", "", null, "/tmp/a.pdf", "/tmp/b.pdf"]),
    ["/tmp/a.pdf", "/tmp/b.pdf"]
  );
});

test("only allows deletion inside configured storage root", () => {
  assert.equal(isStoragePathInsideRoot("/var/lib/climbing", "/var/lib/climbing/originals/a.pdf"), true);
  assert.equal(isStoragePathInsideRoot("/var/lib/climbing", "/var/lib/climbing"), false);
  assert.equal(isStoragePathInsideRoot("/var/lib/climbing", "/var/lib/other/a.pdf"), false);
  assert.equal(isStoragePathInsideRoot("/var/lib/climbing", "/var/lib/climbing/../other/a.pdf"), false);
});
