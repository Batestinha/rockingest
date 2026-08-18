import assert from "node:assert/strict";
import { chmod, lstat, mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  CODEX_REVIEW_SANDBOX,
  codexChildProcessOptions,
  prepareCodexWorkspace
} from "./codexChildProcess.js";

test("Codex child gets only runtime essentials under a distinct UID/GID", () => {
  const child = codexChildProcessOptions({
    PATH: "/usr/local/bin:/usr/bin:/bin",
    HOME: "/home/codex-child",
    CODEX_HOME: "/home/codex-child/.codex",
    TMPDIR: "/tmp/codex-child",
    SSL_CERT_DIR: "/etc/ssl/certs",
    LANG: "C.UTF-8",
    HTTPS_PROXY: "http://model-proxy.invalid:8080",
    CODEX_CHILD_UID: "12002",
    CODEX_CHILD_GID: "12003",
    DATABASE_URL: "postgres://controller-secret",
    GH_TOKEN: "github-controller-secret",
    POSTGRES_PASSWORD: "database-controller-secret",
    TOPOMARE_API_ORIGIN: "https://controller.invalid",
    TAILSCALE_AUTHKEY: "tailscale-controller-secret",
    CONTROLLER_SECRET: "must-not-leak"
  }, { uid: 0, gid: 0 });

  assert.equal(child.uid, 12002);
  assert.equal(child.gid, 12003);
  for (const secret of [
    "DATABASE_URL",
    "GH_TOKEN",
    "POSTGRES_PASSWORD",
    "TOPOMARE_API_ORIGIN",
    "TAILSCALE_AUTHKEY",
    "CONTROLLER_SECRET"
  ]) {
    assert.equal(child.env[secret], undefined);
  }
  assert.deepEqual(child.env, {
    PATH: "/usr/local/bin:/usr/bin:/bin",
    HOME: "/home/codex-child",
    CODEX_HOME: "/home/codex-child/.codex",
    TMPDIR: "/tmp/codex-child",
    SSL_CERT_DIR: "/etc/ssl/certs",
    LANG: "C.UTF-8",
    HTTPS_PROXY: "http://model-proxy.invalid:8080"
  });
  assert.equal(CODEX_REVIEW_SANDBOX, "read-only");
});

test("Codex child identity rejects root, malformed, and parent identities", () => {
  assert.throws(
    () => codexChildProcessOptions({ CODEX_CHILD_UID: "0", CODEX_CHILD_GID: "12003" }, { uid: 0, gid: 0 }),
    /positive decimal POSIX identifier/u
  );
  assert.throws(
    () => codexChildProcessOptions({ CODEX_CHILD_UID: "12002", CODEX_CHILD_GID: "12003" }, { uid: 12002, gid: 12003 }),
    /distinct child UID and GID/u
  );
});

test("read-only Codex workspace excludes external symlink targets", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-child-workspace-test-"));
  const workspace = path.join(root, "workspace");
  const evidence = path.join(workspace, "evidence.txt");
  const external = path.join(root, "controller-secret.txt");
  try {
    await mkdir(workspace);
    await writeFile(evidence, "review evidence", { mode: 0o600 });
    await writeFile(external, "controller secret", { mode: 0o600 });
    await symlink(external, path.join(workspace, "external-link"));
    await prepareCodexWorkspace(workspace, {
      uid: process.geteuid?.() ?? process.getuid?.() ?? 0,
      gid: process.getegid?.() ?? process.getgid?.() ?? 0
    }, { writable: false });

    assert.equal((await lstat(workspace)).mode & 0o222, 0);
    assert.equal((await lstat(evidence)).mode & 0o222, 0);
    assert.equal((await lstat(external)).mode & 0o777, 0o600);
    assert.equal(await readFile(external, "utf8"), "controller secret");
  } finally {
    await chmod(workspace, 0o700).catch(() => undefined);
    await chmod(evidence, 0o600).catch(() => undefined);
    await rm(root, { recursive: true, force: true });
  }
});
