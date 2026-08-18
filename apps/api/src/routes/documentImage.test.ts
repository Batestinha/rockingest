import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";
process.env.TOPOMARE_API_ORIGIN ??= "https://api.topomare.test";
process.env.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN ??= "https://ingest.example-tailnet.ts.net";

const { openStorageFileInsideRoot } = await import("./documents.js");

test("opens only regular files whose resolved descriptor remains inside the canonical storage root", async () => {
  const tempRoot = await mkdtemp(path.join(os.tmpdir(), "climbing-ingest-image-test-"));
  const storageRoot = path.join(tempRoot, "storage");
  const outsideRoot = path.join(tempRoot, "outside");
  await mkdir(storageRoot);
  await mkdir(outsideRoot);
  const insideFile = path.join(storageRoot, "page.png");
  const outsideFile = path.join(outsideRoot, "secret.png");
  await writeFile(insideFile, "inside");
  await writeFile(outsideFile, "outside");
  await symlink(outsideFile, path.join(storageRoot, "final-symlink.png"));
  await symlink(outsideRoot, path.join(storageRoot, "parent-symlink"));

  try {
    const handle = await openStorageFileInsideRoot(storageRoot, insideFile);
    assert.equal(await readFile(`/proc/self/fd/${handle.fd}`, "utf8"), "inside");
    await handle.close();
    await assert.rejects(() => openStorageFileInsideRoot(storageRoot, outsideFile));
    await assert.rejects(() => openStorageFileInsideRoot(storageRoot, path.join(storageRoot, "final-symlink.png")));
    await assert.rejects(() => openStorageFileInsideRoot(
      storageRoot,
      path.join(storageRoot, "parent-symlink", "secret.png")
    ));
  } finally {
    await rm(tempRoot, { recursive: true, force: true });
  }
});
