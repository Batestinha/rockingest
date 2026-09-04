import assert from "node:assert/strict";
import { chmod, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { hasPrivateRuntimeFilePermissions, readPrivateRuntimeFile } from "./modelProxyConfig.js";

test("runtime secret permissions accept only owner-private or root/service-group files", () => {
  assert.equal(hasPrivateRuntimeFilePermissions({ uid: 10001, gid: 10001, mode: 0o100600 }, 10001, 10001), true);
  assert.equal(hasPrivateRuntimeFilePermissions({ uid: 0, gid: 10001, mode: 0o100440 }, 10001, 10001), true);
  assert.equal(hasPrivateRuntimeFilePermissions({ uid: 0, gid: 0, mode: 0o100400 }, 10001, 10001), false);
  assert.equal(hasPrivateRuntimeFilePermissions({ uid: 0, gid: 10001, mode: 0o100444 }, 10001, 10001), false);
  assert.equal(hasPrivateRuntimeFilePermissions({ uid: 10001, gid: 10001, mode: 0o100640 }, 10001, 10001), false);
});

test("runtime secret reader enforces permissions before returning bytes", async () => {
  const root = await mkdtemp(join(tmpdir(), "rockingest-model-proxy-config-"));
  const secret = join(root, "token");
  try {
    await writeFile(secret, "a".repeat(32), { mode: 0o600 });
    assert.equal((await readPrivateRuntimeFile(secret, 64)).toString("utf8"), "a".repeat(32));
    await chmod(secret, 0o644);
    await assert.rejects(() => readPrivateRuntimeFile(secret, 64), /runtime identity/u);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
