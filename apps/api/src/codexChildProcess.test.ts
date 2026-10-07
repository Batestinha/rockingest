import assert from "node:assert/strict";
import { unlinkSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { chmod, link, lstat, mkdir, mkdtemp, readFile, rm, symlink, truncate, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  CODEX_REVIEW_PERMISSION_PROFILE,
  MAX_CODEX_AUTH_BYTES,
  childUidProcessIds,
  codexChildProcessOptions,
  codexReviewExecCommand,
  codexReviewPermissionProfileOverride,
  copyStorageFileIntoWorkspace,
  prepareCodexWorkspace,
  reapChildUidProcesses,
  runWithCodexChildBoundary,
  stageCodexHome,
  synchronizeRefreshedCodexAuth,
  validateCodexAuthFile
} from "./codexChildProcess.js";

function subscriptionAuth(accountId: string, refreshToken = "refresh-one"): string {
  return JSON.stringify({
    auth_mode: "chatgpt",
    OPENAI_API_KEY: null,
    tokens: {
      account_id: accountId,
      access_token: "access",
      refresh_token: refreshToken,
      id_token: "identity"
    }
  });
}

async function writeSubscriptionAuth(root: string, accountId = "account-stable"): Promise<string> {
  const authPath = path.join(root, "auth.json");
  await writeFile(authPath, subscriptionAuth(accountId), { mode: 0o400 });
  await chmod(authPath, 0o400);
  return authPath;
}

test("Codex child gets only runtime essentials under a distinct UID/GID", () => {
  const child = codexChildProcessOptions({
    PATH: "/usr/local/bin:/usr/bin:/bin",
    HOME: "/home/codex-child",
    CODEX_HOME: "/home/codex-child/.codex",
    TMPDIR: "/tmp/codex-child",
    SSL_CERT_DIR: "/etc/ssl/certs",
    LANG: "C.UTF-8",
    CODEX_CHILD_UID: "12002",
    CODEX_CHILD_GID: "12003",
    DATABASE_URL: "postgres://controller-secret",
    GH_TOKEN: "github-controller-secret",
    POSTGRES_PASSWORD: "database-controller-secret",
    PLATFORM_API_ORIGIN: "https://platform-controller.invalid",
    ROCKDB_API_ORIGIN: "https://rockdb-controller.invalid",
    CONTROLLER_SECRET: "must-not-leak",
    OPENAI_API_KEY: "must-not-leak",
    ROCKINGEST_MODEL_PROXY_TOKEN: "must-not-leak"
  }, { uid: 0, gid: 0 });

  assert.equal(child.uid, 12002);
  assert.equal(child.gid, 12003);
  for (const secret of [
    "DATABASE_URL",
    "GH_TOKEN",
    "POSTGRES_PASSWORD",
    "PLATFORM_API_ORIGIN",
    "ROCKDB_API_ORIGIN",
    "CONTROLLER_SECRET"
  ]) {
    assert.equal(child.env[secret], undefined);
  }
  assert.deepEqual(child.env, {
    PATH: "/usr/local/bin:/usr/bin:/bin",
    HOME: "/home/codex-child",
    TMPDIR: "/tmp/codex-child",
    SSL_CERT_DIR: "/etc/ssl/certs",
    LANG: "C.UTF-8"
  });
  assert.equal(CODEX_REVIEW_PERMISSION_PROFILE, "rockingest-read-only-review");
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
  assert.throws(
    () => codexChildProcessOptions({ CODEX_CHILD_UID: "12002", CODEX_CHILD_GID: "12003" }, { uid: 1000, gid: 1000 }),
    /controller must run as root/u
  );
});

test("review argv uses an exact strict read-only profile with recursive auth denial and no tool network", () => {
  const authRoot = path.join("/tmp", "codex-review-auth");
  const codexHome = path.join(authRoot, "runtime", "home", ".codex");
  const invocation = codexReviewExecCommand({
    command: ["codex-wrapper", "--wrapper-flag"],
    cwd: "/evidence",
    outputPath: "/handoff/output.txt",
    codexHome,
    model: "gpt-5.6-luna"
  });

  assert.equal(invocation.executable, "codex-wrapper");
  assert.deepEqual(invocation.args.slice(0, 4), ["--wrapper-flag", "--ask-for-approval", "never", "exec"]);
  assert.equal(invocation.args.includes("--sandbox"), false);
  assert.equal(invocation.args.includes("--ignore-user-config"), true);
  assert.equal(invocation.args.includes("--strict-config"), true);
  assert.equal(invocation.args.includes("--json"), true);
  assert.equal(invocation.args.includes('forced_login_method="chatgpt"'), true);
  assert.equal(invocation.args.some((value) => value.includes("model_provider")), false);
  assert.equal(invocation.args.some((value) => value.includes("API_KEY")), false);
  assert.equal(invocation.args.includes(`default_permissions=\"${CODEX_REVIEW_PERMISSION_PROFILE}\"`), true);
  const profile = invocation.args.find((value) => value.startsWith(`permissions.${CODEX_REVIEW_PERMISSION_PROFILE}=`));
  assert.ok(profile);
  assert.match(profile, /extends=":read-only"/u);
  assert.ok(profile.includes(`${JSON.stringify(authRoot)}=\"deny\"`));
  assert.match(profile, /network=\{ enabled=false \}/u);
  assert.equal(invocation.args.includes("--ephemeral"), true);
  assert.deepEqual(invocation.args.slice(-3), ["-m", "gpt-5.6-luna", "-"]);
});

test("Codex gets one validated ChatGPT cache in its disposable home", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-auth-stage-test-"));
  const runtimeRoot = path.join(root, "runtime");
  try {
    const authPath = await writeSubscriptionAuth(root);
    const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? 1000;
    const controllerGid = process.getegid?.() ?? process.getgid?.() ?? 1000;
    const child = {
      uid: controllerUid,
      gid: controllerGid,
      env: { PATH: "/usr/bin:/bin", HOME: "/root" }
    };

    const environment = await stageCodexHome(child, runtimeRoot, {
      canonicalAuthPath: authPath,
      expectedAuthUid: controllerUid,
      expectedAuthGid: controllerGid
    });
    const stagedHome = environment.CODEX_HOME;
    assert.ok(stagedHome);
    assert.equal(path.dirname(stagedHome), environment.HOME);
    assert.deepEqual(await (await import("node:fs/promises")).readdir(stagedHome), ["auth.json"]);
    assert.equal(environment.OPENAI_API_KEY, undefined);
    await assert.rejects(readFile(path.join(stagedHome, "config.toml"), "utf-8"), /ENOENT/u);
    assert.deepEqual(JSON.parse(await readFile(path.join(stagedHome, "auth.json"), "utf8")), JSON.parse(subscriptionAuth("account-stable")));
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("auth validation rejects symlinks, wrong ownership or mode, links, oversized and malformed caches", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-auth-owner-test-"));
  try {
    const uid = process.geteuid?.() ?? process.getuid?.() ?? 1000;
    const gid = process.getegid?.() ?? process.getgid?.() ?? 1000;
    const authPath = await writeSubscriptionAuth(root);
    assert.equal((await validateCodexAuthFile(authPath, { expectedUid: uid, expectedGid: gid })).accountId, "account-stable");
    const symlinked = path.join(root, "symlinked-auth.json");
    await symlink(authPath, symlinked);
    await assert.rejects(
      validateCodexAuthFile(symlinked, { expectedUid: uid, expectedGid: gid }),
      /canonical|symlink/iu
    );
    await assert.rejects(
      validateCodexAuthFile(authPath, { expectedUid: uid + 1, expectedGid: gid }),
      /unexpected owner/u
    );
    await chmod(authPath, 0o600);
    await assert.rejects(validateCodexAuthFile(authPath, { expectedUid: uid, expectedGid: gid }), /exact private mode/u);
    await chmod(authPath, 0o400);
    const linked = path.join(root, "linked-auth.json");
    await link(authPath, linked);
    await assert.rejects(validateCodexAuthFile(authPath, { expectedUid: uid, expectedGid: gid }), /one link/u);
    await rm(linked);

    for (const [value, expected] of [
      ["not-json", /malformed/u],
      [JSON.stringify({ auth_mode: "apikey", tokens: { account_id: "account-stable" } }), /ChatGPT/u],
      [JSON.stringify({ auth_mode: "chatgpt", OPENAI_API_KEY: "sk-forbidden", tokens: { account_id: "account-stable" } }), /API-key/u],
      [JSON.stringify({ auth_mode: "chatgpt", tokens: {} }), /stable account/u]
    ] as const) {
      await chmod(authPath, 0o600);
      await writeFile(authPath, value);
      await chmod(authPath, 0o400);
      await assert.rejects(validateCodexAuthFile(authPath, { expectedUid: uid, expectedGid: gid }), expected);
    }
    await chmod(authPath, 0o600);
    await writeFile(authPath, subscriptionAuth("account-stable"));
    await truncate(authPath, MAX_CODEX_AUTH_BYTES + 1);
    await chmod(authPath, 0o400);
    await assert.rejects(
      validateCodexAuthFile(authPath, { expectedUid: uid, expectedGid: gid }),
      /invalid size/u
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("refresh synchronization is atomic, account-bound, and race-safe", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-auth-refresh-test-"));
  const uid = process.geteuid?.() ?? process.getuid?.() ?? 1000;
  const gid = process.getegid?.() ?? process.getgid?.() ?? 1000;
  const child = { uid, gid, env: { PATH: "/usr/bin:/bin" } };
  try {
    const authPath = await writeSubscriptionAuth(root);
    const first = await stageCodexHome(child, path.join(root, "runtime-one"), {
      canonicalAuthPath: authPath, expectedAuthUid: uid, expectedAuthGid: gid
    });
    const staged = path.join(first.CODEX_HOME ?? "", "auth.json");
    await writeFile(staged, subscriptionAuth("account-stable", "refresh-two"));
    assert.equal(await synchronizeRefreshedCodexAuth(first, child), true);
    assert.match(await readFile(authPath, "utf8"), /refresh-two/u);
    assert.equal((await lstat(authPath)).mode & 0o777, 0o400);

    const second = await stageCodexHome(child, path.join(root, "runtime-two"), {
      canonicalAuthPath: authPath, expectedAuthUid: uid, expectedAuthGid: gid
    });
    await chmod(authPath, 0o600);
    await writeFile(authPath, subscriptionAuth("account-stable", "concurrent-refresh"));
    await chmod(authPath, 0o400);
    await assert.rejects(synchronizeRefreshedCodexAuth(second, child), /changed during/u);

    const third = await stageCodexHome(child, path.join(root, "runtime-three"), {
      canonicalAuthPath: authPath, expectedAuthUid: uid, expectedAuthGid: gid
    });
    await writeFile(path.join(third.CODEX_HOME ?? "", "auth.json"), subscriptionAuth("different-account"));
    await assert.rejects(synchronizeRefreshedCodexAuth(third, child), /account identity/u);

    const fourth = await stageCodexHome(child, path.join(root, "runtime-four"), {
      canonicalAuthPath: authPath, expectedAuthUid: uid, expectedAuthGid: gid
    });
    await writeFile(path.join(fourth.CODEX_HOME ?? "", "unexpected.json"), "{}");
    assert.equal(await synchronizeRefreshedCodexAuth(fourth, child), false);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("storage evidence copy is canonical, contained, and rejects every symlink path", async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-storage-copy-test-"));
  const storage = path.join(root, "storage");
  const nested = path.join(storage, "pages");
  const workspace = path.join(root, "workspace");
  try {
    await mkdir(nested, { recursive: true });
    await mkdir(workspace);
    const image = path.join(nested, "page.png");
    await writeFile(image, "trusted-image");

    const copied = path.join(workspace, "copied.png");
    await copyStorageFileIntoWorkspace(storage, image, copied);
    assert.equal(await readFile(copied, "utf-8"), "trusted-image");
    assert.equal((await lstat(copied)).mode & 0o777, 0o600);
    await assert.rejects(copyStorageFileIntoWorkspace(storage, image, copied), /EEXIST/u);
    assert.equal(await readFile(copied, "utf-8"), "trusted-image");

    const outside = path.join(root, "controller-auth.json");
    const outsideTarget = path.join(workspace, "outside.png");
    await writeFile(outside, "must-not-stage");
    await assert.rejects(
      copyStorageFileIntoWorkspace(storage, outside, outsideTarget),
      /outside STORAGE_DIR/u
    );
    await assert.rejects(readFile(outsideTarget), /ENOENT/u);

    const directLink = path.join(nested, "linked.png");
    const directLinkTarget = path.join(workspace, "linked.png");
    await symlink(image, directLink);
    await assert.rejects(copyStorageFileIntoWorkspace(storage, directLink, directLinkTarget));
    await assert.rejects(readFile(directLinkTarget), /ENOENT/u);

    const linkedDirectory = path.join(storage, "linked-pages");
    const linkedDirectoryTarget = path.join(workspace, "linked-directory.png");
    await symlink(nested, linkedDirectory, "dir");
    await assert.rejects(
      copyStorageFileIntoWorkspace(storage, path.join(linkedDirectory, "page.png"), linkedDirectoryTarget),
      /symbolic links/u
    );
    await assert.rejects(readFile(linkedDirectoryTarget), /ENOENT/u);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

const codexSandboxProbe = spawnSync("codex", ["--version"], { encoding: "utf-8" });
test("permission profile denies model-tool reads anywhere below CODEX_HOME", {
  skip: codexSandboxProbe.error ? "Codex sandbox executable is unavailable" : false
}, async () => {
  const root = await mkdtemp(path.join(tmpdir(), "codex-auth-denial-test-"));
  const authRoot = path.join(root, "auth");
  const codexHome = path.join(authRoot, "runtime", "home", ".codex");
  const nested = path.join(codexHome, "nested");
  const workspace = path.join(root, "workspace");
  try {
    await mkdir(nested, { recursive: true });
    await mkdir(workspace);
    await writeFile(path.join(nested, "auth-copy.json"), "must-not-be-readable-by-tools\n", { mode: 0o600 });
    const result = spawnSync("codex", [
      "sandbox",
      "-c",
      codexReviewPermissionProfileOverride(codexHome),
      "-P",
      CODEX_REVIEW_PERMISSION_PROFILE,
      "-C",
      workspace,
      "/bin/sh",
      "-c",
      'cat "$CODEX_HOME/nested/auth-copy.json"'
    ], {
      encoding: "utf-8",
      env: { PATH: process.env.PATH, HOME: root, CODEX_HOME: codexHome }
    });

    assert.notEqual(result.status, 0);
    assert.doesNotMatch(result.stdout, /must-not-be-readable-by-tools/u);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("UID reaper stops and kills every matching non-zombie process", async () => {
  const procRoot = await mkdtemp(path.join(tmpdir(), "codex-proc-test-"));
  try {
    for (const [processId, processUid, state] of [
      [31, 62010, "S"],
      [32, 62010, "R"],
      [33, 62010, "Z"],
      [34, 10003, "S"]
    ] as const) {
      const processDirectory = path.join(procRoot, String(processId));
      await mkdir(processDirectory);
      await writeFile(
        path.join(processDirectory, "status"),
        `State:\t${state} (test)\nUid:\t${processUid}\t${processUid}\t${processUid}\t${processUid}\n`
      );
    }
    const signals: Array<[number, NodeJS.Signals]> = [];
    assert.deepEqual(await childUidProcessIds(62010, procRoot), [31, 32]);
    assert.equal(await reapChildUidProcesses(62010, {
      procRoot,
      killProcess: (processId, signal) => {
        signals.push([processId, signal]);
        if (signal === "SIGKILL") {
          unlinkSync(path.join(procRoot, String(processId), "status"));
        }
      }
    }), true);
    assert.deepEqual(signals, [
      [31, "SIGSTOP"],
      [32, "SIGSTOP"],
      [31, "SIGKILL"],
      [32, "SIGKILL"]
    ]);
  } finally {
    await rm(procRoot, { recursive: true, force: true });
  }
});

test("child boundary reaps after success and failure, never while Codex is active", async () => {
  const child = { uid: 62010 };
  const successEvents: string[] = [];
  const result = await runWithCodexChildBoundary(
    child,
    async () => {
      successEvents.push("codex-active");
      await Promise.resolve();
      successEvents.push("codex-settled");
      return "ok";
    },
    async (target) => {
      assert.equal(target.uid, child.uid);
      successEvents.push("uid-reaped");
    }
  );
  assert.equal(result, "ok");
  assert.deepEqual(successEvents, ["codex-active", "codex-settled", "uid-reaped"]);

  const failureEvents: string[] = [];
  await assert.rejects(
    runWithCodexChildBoundary(
      child,
      async () => {
        failureEvents.push("codex-failed");
        throw new Error("invocation failed");
      },
      async () => {
        failureEvents.push("uid-reaped");
      }
    ),
    /invocation failed/u
  );
  assert.deepEqual(failureEvents, ["codex-failed", "uid-reaped"]);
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
    assert.notEqual((await lstat(workspace)).mode & 0o001, 0);
    assert.equal((await lstat(evidence)).mode & 0o077, 0);
    assert.equal((await lstat(external)).mode & 0o777, 0o600);
    assert.equal(await readFile(external, "utf8"), "controller secret");
  } finally {
    await chmod(workspace, 0o700).catch(() => undefined);
    await chmod(evidence, 0o600).catch(() => undefined);
    await rm(root, { recursive: true, force: true });
  }
});
