import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtemp, mkdir, rm, stat, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { checkout } from "../../ops/local-release/authority.mjs";

test("private authority checkouts preserve runtime-readable Git modes and restore the caller umask", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "rockingest-checkout-modes-"));
  const originalMask = process.umask();
  const repository = path.join(root, "repository");
  const run = args => execFileSync("git", ["-C", repository, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
  try {
    await mkdir(repository);
    run(["init", "-b", "main"]);
    await writeFile(path.join(repository, "config.json"), "{}\n");
    await writeFile(path.join(repository, "init.sh"), "#!/bin/sh\nexit 0\n");
    run(["add", "."]);
    run(["update-index", "--chmod=+x", "init.sh"]);
    run(["-c", "user.name=Test", "-c", "user.email=test@invalid", "commit", "-m", "fixture"]);
    const commit = run(["rev-parse", "HEAD"]);
    const destination = path.join(root, "checkout");
    process.umask(0o077);
    assert.equal((await checkout({ repository }, commit, destination)).commit, commit);
    assert.equal(process.umask(), 0o077);
    for (const [name, mode] of [["", 0o700], ["config.json", 0o644], ["init.sh", 0o755]]) {
      assert.equal((await stat(path.join(destination, name))).mode & 0o777, mode, name);
    }
    await assert.rejects(checkout({ repository: path.join(root, "absent") }, commit, path.join(root, "failed")));
    assert.equal(process.umask(), 0o077);
    await assert.rejects(checkout({ repository }, commit, destination), { code: "EEXIST" });
  } finally {
    process.umask(originalMask);
    await rm(root, { recursive: true, force: true });
  }
});
