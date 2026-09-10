import assert from "node:assert/strict";
import { chmod, lstat, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const helper = new URL("../prepare-oci-scan-layout.sh", import.meta.url);
const helperPath = fileURLToPath(helper);
const gitBash = path.join(
  process.env.ProgramFiles ?? "C:\\Program Files", "Git", "bin", "bash.exe"
);

function msysPath(value) {
  const resolved = path.resolve(value);
  if (process.platform !== "win32") return resolved;
  return resolved.replace(/^([A-Za-z]):/u,
    (_match, drive) => `/${drive.toLowerCase()}`).replaceAll("\\", "/");
}

async function installWindowsJqShim(releaseRoot) {
  if (process.platform !== "win32") return;
  const tools = path.join(releaseRoot, "test-tools");
  const jq = path.join(tools, "jq");
  const install = path.join(tools, "install");
  await mkdir(tools, { recursive: true });
  await writeFile(jq, [
    "#!/usr/bin/env node",
    "const fs = require('node:fs');",
    "const marker = process.argv.indexOf('--arg');",
    "const role = marker >= 0 ? process.argv[marker + 2] : '';",
    "const input = process.argv.at(-1);",
    "try {",
    "  const inventory = JSON.parse(fs.readFileSync(input, 'utf8'));",
    "  const archives = Array.isArray(inventory.artifacts)",
    "    ? inventory.artifacts.filter((entry) => entry.role === role).map((entry) => entry.archive)",
    "    : [];",
    "  if (archives.length !== 1 || typeof archives[0] !== 'string' ||",
    "      !/^[a-z0-9][a-z0-9-]*\\.oci\\.tar$/.test(archives[0])) process.exit(1);",
    "  process.stdout.write(archives[0] + '\\n');",
    "} catch { process.exit(1); }",
    ""
  ].join("\n"), { mode: 0o700 });
  await chmod(jq, 0o700);
  await writeFile(install, [
    "#!/usr/bin/env node",
    "const fs = require('node:fs');",
    "const target = process.argv.at(-1);",
    "if (!process.argv.includes('-d') || !target) process.exit(64);",
    "try { fs.mkdirSync(target, { recursive: true }); } catch { process.exit(1); }",
    ""
  ].join("\n"), { mode: 0o700 });
  await chmod(install, 0o700);
}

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
  if (process.platform !== "win32") {
    return spawnSync(helperPath, [releaseRoot, role], { encoding: "utf8" });
  }
  return spawnSync(gitBash, [
    "-lc",
    'export PATH="$1:$PATH"; exec "$2" "$3" "$4"',
    "oci-layout-test",
    msysPath(path.join(releaseRoot, "test-tools")),
    msysPath(helperPath),
    msysPath(releaseRoot),
    role
  ], { encoding: "utf8", timeout: 10_000 });
}

test("OCI scan preparation retains archives and expands only the selected role", async () => {
  const releaseRoot = await mkdtemp(path.join(tmpdir(), "rockingest-oci-layout."));
  try {
    await installWindowsJqShim(releaseRoot);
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
    assert.equal(JSON.parse(await readFile(
      path.join(releaseRoot, "api.oci", "index.json"), "utf8")) instanceof Object, true);
  } finally {
    await rm(releaseRoot, { recursive: true, force: true });
  }
});

test("OCI scan preparation rejects archive path traversal and unsafe prior layouts", async () => {
  const releaseRoot = await mkdtemp(path.join(tmpdir(), "rockingest-oci-layout-negative."));
  try {
    await installWindowsJqShim(releaseRoot);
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
  } finally {
    await rm(releaseRoot, { recursive: true, force: true });
  }
});
