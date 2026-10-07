import assert from "node:assert/strict";
import test from "node:test";
import { documentOriginalAvailable } from "./documentDeletion.js";

test("retains a fail-closed compatibility check for historically deleted originals", () => {
  assert.equal(documentOriginalAvailable({}), true);
  assert.equal(documentOriginalAvailable({ originalDeletedAt: "2026-07-17T12:00:00Z" }), false);
  assert.equal(documentOriginalAvailable({ originalDeletedAt: null }), false);
});
