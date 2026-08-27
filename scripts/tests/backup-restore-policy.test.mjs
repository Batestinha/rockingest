import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const rehearsalUrl = new URL("./backup-restore-rehearsal.sh", import.meta.url);
const verifierUrl = new URL("./fixtures/verify-restored-storage.mjs", import.meta.url);

test("backup restore verifies numeric ACL identities and only Rockingest-owned storage", async () => {
  const [rehearsal, verifier] = await Promise.all([
    readFile(rehearsalUrl, "utf8"),
    readFile(verifierUrl, "utf8"),
  ]);

  assert.match(rehearsal, /getfacl -cpn "\$\{restore_storage\}"/u);
  assert.match(rehearsal, /user:10001:rwx/u);
  assert.match(rehearsal, /user:0:r-x/u);
  assert.doesNotMatch(verifier, /\btopo_images\b/u);
  assert.match(verifier, /FROM source_documents/u);
  assert.match(verifier, /FROM extraction_artifacts/u);
});
