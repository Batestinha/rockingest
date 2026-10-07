import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";

const verifier = fileURLToPath(new URL("../../ops/backup/verify-evidence-manifest.awk", import.meta.url));
const hash = "a".repeat(64);
const entry = (filename, digest = hash) => `${digest}  ${filename}\n`;
function check(input) {
  const result = spawnSync("awk", ["-f", verifier], { input, encoding: "utf8", timeout: 5000 });
  assert.equal(result.error, undefined);
  assert.equal(result.stderr, "");
  return result.status;
}

test("accepts canonical manifests independently of digest ordering", () => {
  assert.equal(check(entry("originals/a.pdf")), 0);
  assert.equal(check(entry("originals/a.pdf", "f".repeat(64)) + entry("originals/b.pdf", "0".repeat(64))), 0);
});

test("rejects malformed hashes, separators, and unsafe evidence paths", () => {
  for (const invalid of [
    entry("originals/a.pdf", "a".repeat(63)), entry("originals/a.pdf", "a".repeat(65)),
    entry("originals/a.pdf", "A".repeat(64)), entry("originals/a.pdf", "g".repeat(64)),
    `${hash} originals/a.pdf\n`, `${hash}   originals/a.pdf\n`, `${hash}\toriginals/a.pdf\n`,
    entry(""), entry("/originals/a.pdf"), entry("originals//a.pdf"), entry("originals/../a.pdf"),
    entry("originals/./a.pdf"), entry("../a.pdf"), entry("."), entry(".."),
    entry("originals/a b.pdf"), entry("originals/a\\b.pdf"), entry("originals/a.pdf\r"),
    entry("originals/a\nb.pdf"), entry("originals/a.pdf\0"),
  ]) assert.equal(check(invalid), 1, JSON.stringify(invalid));
});

test("rejects duplicate paths even when their digests differ", () => {
  assert.equal(check(entry("originals/a.pdf") + entry("originals/a.pdf")), 1);
  assert.equal(check(entry("originals/a.pdf", "0".repeat(64)) + entry("originals/a.pdf", "f".repeat(64))), 1);
});
