import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";

test("registry endpoint and PKI provisioning resume without replacing published identities", { timeout: 180000 }, () => {
  const result = spawnSync("python3", [fileURLToPath(new URL("./registry_provisioning_test.py", import.meta.url))],
    { encoding: "utf8", timeout: 170000 });
  assert.equal(result.status, 0, result.stderr || result.error?.message);
});
