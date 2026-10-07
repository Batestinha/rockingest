import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("Catalog consumer projection files remain byte-for-byte pinned to their declared owner revisions", async () => {
  const directory = new URL("../src/rockdb-contract/", import.meta.url);
  const manifest = JSON.parse(await readFile(new URL("upstream.json", directory), "utf8"));
  assert.match(manifest.revision, /^[a-f0-9]{40}$/);
  const files = new Set<string>();
  const revisions = { [manifest.revision]: manifest.files, ...manifest.additionalOwnerRevisions };
  for (const [revision, revisionFiles] of Object.entries(revisions)) {
    assert.match(revision, /^[a-f0-9]{40}$/);
    for (const [name, digest] of Object.entries(revisionFiles as Record<string, string>)) {
      assert.equal(files.has(name), false, `${name} is pinned to more than one owner revision`);
      files.add(name);
      assert.equal(createHash("sha256").update(await readFile(new URL(name, directory))).digest("hex"), digest, name);
    }
  }
  const decoder = (await readFile(new URL("../src/sourcePixelDecoder.ts", import.meta.url), "utf8"))
    .replace('"./rockdb-contract/canonical-json.js"', '"@topomare/rockdb-contracts"');
  assert.equal(createHash("sha256").update(decoder).digest("hex"), manifest.pixelDecoder.sha256);
});
