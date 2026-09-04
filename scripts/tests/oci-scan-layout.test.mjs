import assert from "node:assert/strict";
import { lstat, mkdir, mkdtemp, readFile, symlink, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

const helper = new URL("../prepare-oci-scan-layout.sh", import.meta.url);

async function createArchive(releaseRoot, role) {
  const source = path.join(releaseRoot, `${role}-source`);
  await mkdir(path.join(source, "blobs", "sha256"), { recursive: true });
  await writeFile(path.join(source, "index.json"), "{}\n");
  await writeFile(path.join(source, "oci-layout"), '{"imageLayoutVersion":"1.0.0"}\n');
  await writeFile(path.join(source, "blobs", "sha256", "fixture"), "fixture\n");
  const result = spawnSync("tar", ["-C", source, "-cf", path.join(releaseRoot, `${role}.oci.tar`), "."], {
    encoding: "utf8"
  });
  assert.equal(result.status, 0, result.stderr);
}

function runHelper(releaseRoot, role) {
  return spawnSync(helper.pathname, [releaseRoot, role], { encoding: "utf8" });
}

test("OCI scan preparation retains archives and expands only the selected role", async () => {
  const releaseRoot = await mkdtemp(path.join(tmpdir(), "rockingest-oci-layout."));
  await createArchive(releaseRoot, "database");
  await createArchive(releaseRoot, "api");
  await writeFile(path.join(releaseRoot, "inventory.json"), `${JSON.stringify({
    artifacts: [
      { role: "database", archive: "database.oci.tar" },
      { role: "api", archive: "api.oci.tar" }
    ]
  })}\n`);

  let result = runHelper(releaseRoot, "database");
  assert.equal(result.status, 0, result.stderr);
  assert.equal((await lstat(path.join(releaseRoot, "database.oci"))).isDirectory(), true);
  assert.equal((await lstat(path.join(releaseRoot, "database.oci.tar"))).isFile(), true);

  result = runHelper(releaseRoot, "api");
  assert.equal(result.status, 0, result.stderr);
  await assert.rejects(lstat(path.join(releaseRoot, "database.oci")), /ENOENT/u);
  assert.equal(JSON.parse(await readFile(path.join(releaseRoot, "api.oci", "index.json"), "utf8")) instanceof Object, true);
});

test("OCI scan preparation rejects archive path traversal and unsafe prior layouts", async () => {
  const releaseRoot = await mkdtemp(path.join(tmpdir(), "rockingest-oci-layout-negative."));
  await writeFile(path.join(releaseRoot, "inventory.json"), `${JSON.stringify({
    artifacts: [{ role: "database", archive: "../database.oci.tar" }]
  })}\n`);
  let result = runHelper(releaseRoot, "database");
  assert.notEqual(result.status, 0);

  await createArchive(releaseRoot, "database");
  await writeFile(path.join(releaseRoot, "inventory.json"), `${JSON.stringify({
    artifacts: [{ role: "database", archive: "database.oci.tar" }]
  })}\n`);
  await symlink(path.join(releaseRoot, "database.oci.tar"), path.join(releaseRoot, "api.oci"));
  result = runHelper(releaseRoot, "database");
  assert.notEqual(result.status, 0);
});
