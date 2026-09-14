#!/usr/bin/env node
import { constants } from "node:fs";
import { mkdir, open, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { requireValue, HASH } from "./lib/local-release-contract.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
export async function verifyBuildInputs(directory, manifest) {
  requireValue(manifest.schemaVersion === "rockingest.build-inputs.v1" && Array.isArray(manifest.files), "invalid build input lock");
  for (const item of manifest.files) {
    requireValue(/^[a-z0-9-]+\.tar\.gz$/u.test(item.name) && HASH.test(item.sha256), "invalid build input identity");
    const handle = await open(path.join(directory, item.name), constants.O_RDONLY | constants.O_NOFOLLOW);
    try {
      const before = await handle.stat();
      requireValue(before.isFile() && before.size > 0, `missing build input: ${item.name}`);
      const hash = createHash("sha256");
      for await (const chunk of handle.createReadStream({ autoClose: false })) hash.update(chunk);
      const after = await handle.stat();
      requireValue(hash.digest("hex") === item.sha256 && before.size === after.size && before.mtimeMs === after.mtimeMs,
        `changed build input: ${item.name}`);
    } finally { await handle.close(); }
  }
  return true;
}
async function main() {
  const [action, directory, ...extra] = process.argv.slice(2);
  requireValue(["verify", "refresh"].includes(action) && directory && path.isAbsolute(directory) && !extra.length,
    "usage: local-build-inputs.mjs verify|refresh /absolute/inputs-directory");
  const manifest = JSON.parse(await readFile(path.join(root, "ops/local-release/build-inputs.lock.json"), "utf8"));
  if (action === "refresh") {
    await mkdir(directory, { recursive: true, mode: 0o700 });
    for (const item of manifest.files) {
      const destination = path.join(directory, item.name), temporary = `${destination}.pending-${process.pid}`;
      const response = await fetch(item.url);
      requireValue(response.ok && response.body, `build input download failed: ${item.name}`);
      const handle = await open(temporary, "wx", 0o600);
      try {
        await pipeline(Readable.fromWeb(response.body), handle.createWriteStream());
        const contents = await readFile(temporary);
        requireValue(createHash("sha256").update(contents).digest("hex") === item.sha256, `input checksum mismatch: ${item.name}`);
        await rename(temporary, destination);
      } finally { await handle.close().catch(() => {}); await rm(temporary, { force: true }); }
    }
    await writeFile(path.join(directory, "build-inputs.lock.json"), `${JSON.stringify(manifest, null, 2)}\n`, { mode: 0o600 });
  }
  await verifyBuildInputs(directory, manifest);
  process.stdout.write("retained build inputs verified\n");
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch(error => { process.stderr.write(`${error.message}\n`); process.exitCode = 1; });
}
