import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";

test("recovery imports require local signatures, exact archives and one database image", () => {
  const result = spawnSync("python3", [fileURLToPath(new URL("./local_recovery_image_test.py", import.meta.url))],
    { encoding: "utf8", timeout: 30000 });
  assert.equal(result.status, 0, result.stderr || result.error?.message);
});
