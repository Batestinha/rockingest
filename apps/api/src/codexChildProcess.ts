import { constants } from "node:fs";
import type { Stats } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { chmod, chown, lstat, mkdir, open, readFile, readdir, realpath, rename, unlink, writeFile } from "node:fs/promises";
import path from "node:path";

const DEFAULT_CODEX_CHILD_UID = 62010;
const DEFAULT_CODEX_CHILD_GID = 62010;
const MAX_POSIX_ID = 2_147_483_647;
export const MAX_CODEX_OUTPUT_BYTES = 16 * 1024 * 1024;
export const MAX_CODEX_AUTH_BYTES = 1024 * 1024;
export const CANONICAL_CODEX_AUTH_FILE = "/etc/topomare/rockingest/secrets/codex-subscription/auth.json" as const;

export const CODEX_REVIEW_PERMISSION_PROFILE = "rockingest-read-only-review" as const;

export const CODEX_CHILD_ENVIRONMENT_KEYS = [
  "PATH",
  "HOME",
  "TMP",
  "TEMP",
  "TMPDIR",
  "SSL_CERT_FILE",
  "SSL_CERT_DIR",
  "NODE_EXTRA_CA_CERTS",
  "REQUESTS_CA_BUNDLE",
  "CURL_CA_BUNDLE",
  "LANG",
  "LANGUAGE",
  "LC_ALL",
  "LC_CTYPE",
  "LC_COLLATE",
  "LC_MESSAGES",
  "LC_MONETARY",
  "LC_NUMERIC",
  "LC_TIME"
] as const;

interface ValidatedCodexAuth {
  payload: Buffer;
  accountId: string;
  sha256: string;
}

interface StagedAuthBaseline {
  accountId: string;
  sha256: string;
  canonicalAuthPath: string;
  canonicalUid: number;
  canonicalGid: number;
}

const stagedAuthBaselines = new Map<string, StagedAuthBaseline>();

export interface CodexChildProcessOptions {
  uid: number;
  gid: number;
  env: NodeJS.ProcessEnv;
}

interface PosixIdentity {
  uid: number;
  gid: number;
}

function positivePosixId(name: string, value: string | undefined, fallback: number): number {
  const raw = value ?? String(fallback);
  if (!/^[1-9][0-9]*$/u.test(raw)) {
    throw new Error(`${name} must be one positive decimal POSIX identifier.`);
  }
  const parsed = Number(raw);
  if (!Number.isSafeInteger(parsed) || parsed > MAX_POSIX_ID) {
    throw new Error(`${name} must be between 1 and ${MAX_POSIX_ID}.`);
  }
  return parsed;
}

export function codexChildEnvironment(source: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  const child: NodeJS.ProcessEnv = {};
  for (const name of CODEX_CHILD_ENVIRONMENT_KEYS) {
    const value = source[name];
    if (value !== undefined) {
      child[name] = value;
    }
  }
  return child;
}

export function codexChildProcessOptions(
  source: NodeJS.ProcessEnv = process.env,
  parent: PosixIdentity = {
    uid: process.geteuid?.() ?? process.getuid?.() ?? -1,
    gid: process.getegid?.() ?? process.getgid?.() ?? -1
  }
): CodexChildProcessOptions {
  const uid = positivePosixId("CODEX_CHILD_UID", source.CODEX_CHILD_UID, DEFAULT_CODEX_CHILD_UID);
  const gid = positivePosixId("CODEX_CHILD_GID", source.CODEX_CHILD_GID, DEFAULT_CODEX_CHILD_GID);
  if (uid === parent.uid || gid === parent.gid) {
    throw new Error("Codex must run as a distinct child UID and GID.");
  }
  if (parent.uid !== 0) {
    throw new Error("The Codex controller must run as root before dropping to the child UID/GID.");
  }
  return { uid, gid, env: codexChildEnvironment(source) };
}

export async function stageCodexHome(
  child: CodexChildProcessOptions,
  runtimeRoot: string,
  input: {
    canonicalAuthPath?: string;
    expectedAuthUid?: number;
    expectedAuthGid?: number;
  } = {}
): Promise<NodeJS.ProcessEnv> {
  const canonicalAuthPath = input.canonicalAuthPath ?? process.env.CODEX_SUBSCRIPTION_AUTH_FILE;
  if (!canonicalAuthPath) throw new Error("CODEX_SUBSCRIPTION_AUTH_FILE is required for Codex.");
  if (input.canonicalAuthPath === undefined && canonicalAuthPath !== CANONICAL_CODEX_AUTH_FILE) {
    throw new Error("CODEX_SUBSCRIPTION_AUTH_FILE must be the fixed reviewed path.");
  }
  const expectedAuthUid = input.expectedAuthUid ?? 0;
  const expectedAuthGid = input.expectedAuthGid ?? 0;
  const validated = await validateCodexAuthFile(canonicalAuthPath, {
    expectedUid: expectedAuthUid,
    expectedGid: expectedAuthGid
  });

  const childHome = path.join(runtimeRoot, "home");
  const childCodexHome = path.join(childHome, ".codex");
  const childTmp = path.join(runtimeRoot, "tmp");
  await mkdir(runtimeRoot, { mode: 0o711 });
  await mkdir(childHome, { mode: 0o711 });
  await mkdir(childCodexHome, { mode: 0o700 });
  await mkdir(childTmp, { mode: 0o700 });
  const stagedAuthPath = path.join(childCodexHome, "auth.json");
  const handle = await open(
    stagedAuthPath,
    constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW,
    0o600
  );
  try {
    let offset = 0;
    while (offset < validated.payload.byteLength) {
      const { bytesWritten } = await handle.write(
        validated.payload,
        offset,
        validated.payload.byteLength - offset,
        offset
      );
      if (bytesWritten <= 0) throw new Error("Codex auth copy made no progress.");
      offset += bytesWritten;
    }
    await handle.sync();
    await handle.chmod(0o600);
    await handle.chown(child.uid, child.gid);
  } finally {
    await handle.close();
  }
  await chown(childCodexHome, child.uid, child.gid);
  await chown(childTmp, child.uid, child.gid);
  stagedAuthBaselines.set(childCodexHome, {
    accountId: validated.accountId,
    sha256: validated.sha256,
    canonicalAuthPath,
    canonicalUid: expectedAuthUid,
    canonicalGid: expectedAuthGid
  });

  return {
    ...child.env,
    HOME: childHome,
    CODEX_HOME: childCodexHome,
    TMP: childTmp,
    TEMP: childTmp,
    TMPDIR: childTmp
  };
}

export async function validateCodexAuthFile(
  authPath: string,
  input: { expectedUid?: number; expectedGid?: number; expectedMode?: number } = {}
): Promise<ValidatedCodexAuth> {
  const lexicalPath = path.resolve(authPath);
  let canonicalPath: string;
  try {
    canonicalPath = await realpath(authPath);
  } catch (error) {
    throw new Error("Codex subscription auth is unavailable.", { cause: error });
  }
  if (canonicalPath !== lexicalPath) {
    throw new Error("Codex subscription auth path must be canonical and symlink-free.");
  }
  const before = await lstat(authPath);
  const expectedUid = input.expectedUid ?? 0;
  const expectedGid = input.expectedGid ?? 0;
  const expectedMode = input.expectedMode ?? 0o400;
  if (!before.isFile() || before.isSymbolicLink()) {
    throw new Error("Codex auth must be a regular non-symlink file.");
  }
  if (before.uid !== expectedUid || before.gid !== expectedGid) {
    throw new Error("Codex subscription auth has an unexpected owner.");
  }
  if ((before.mode & 0o777) !== expectedMode || before.nlink !== 1) {
    throw new Error("Codex subscription auth must have one link and the exact private mode.");
  }
  if (before.size <= 0 || before.size > MAX_CODEX_AUTH_BYTES) {
    throw new Error("Codex subscription auth has an invalid size.");
  }
  const handle = await open(authPath, constants.O_RDONLY | constants.O_NOFOLLOW);
  let payload: Buffer;
  try {
    const opened = await handle.stat();
    if (opened.dev !== before.dev || opened.ino !== before.ino) {
      throw new Error("Codex subscription auth changed before it was opened.");
    }
    payload = await handle.readFile();
    const after = await handle.stat();
    if (
      payload.byteLength !== before.size
      || after.size !== before.size
      || after.dev !== before.dev
      || after.ino !== before.ino
    ) {
      throw new Error("Codex subscription auth changed while it was read.");
    }
  } finally {
    await handle.close();
  }
  let document: unknown;
  try {
    document = JSON.parse(payload.toString("utf8")) as unknown;
  } catch (error) {
    throw new Error("Codex subscription auth is malformed.", { cause: error });
  }
  if (!document || typeof document !== "object" || Array.isArray(document)) {
    throw new Error("Codex subscription auth is malformed.");
  }
  const record = document as Record<string, unknown>;
  if (record.auth_mode !== "chatgpt") {
    throw new Error("Codex subscription auth must use ChatGPT login.");
  }
  if (record.OPENAI_API_KEY !== undefined && record.OPENAI_API_KEY !== null && record.OPENAI_API_KEY !== "") {
    throw new Error("OpenAI API-key authentication is forbidden.");
  }
  const tokens = record.tokens;
  const accountId = tokens && typeof tokens === "object" && !Array.isArray(tokens)
    ? (tokens as Record<string, unknown>).account_id
    : undefined;
  if (
    typeof accountId !== "string"
    || accountId.length < 1
    || accountId.length > 200
    || !/^[\x21-\x7e]+$/u.test(accountId)
  ) {
    throw new Error("Codex subscription auth has no stable account identity.");
  }
  return {
    payload,
    accountId,
    sha256: createHash("sha256").update(payload).digest("hex")
  };
}

export async function synchronizeRefreshedCodexAuth(
  environment: NodeJS.ProcessEnv,
  child: Pick<CodexChildProcessOptions, "uid" | "gid">
): Promise<boolean> {
  const codexHome = environment.CODEX_HOME;
  if (!codexHome) throw new Error("Disposable CODEX_HOME is missing.");
  const baseline = stagedAuthBaselines.get(codexHome);
  stagedAuthBaselines.delete(codexHome);
  if (!baseline) throw new Error("Codex auth synchronization has no staged baseline.");
  const homeMetadata = await lstat(codexHome);
  if (
    !homeMetadata.isDirectory()
    || homeMetadata.isSymbolicLink()
    || homeMetadata.uid !== child.uid
    || homeMetadata.gid !== child.gid
  ) {
    throw new Error("Disposable CODEX_HOME was replaced or changed owner.");
  }
  const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? -1;
  const controllerGid = process.getegid?.() ?? process.getgid?.() ?? -1;
  await chown(codexHome, controllerUid, controllerGid);
  await chmod(codexHome, 0o700);
  // Current Codex releases create disposable SQLite state, skills, logs, and
  // shell snapshot entries even with --ephemeral. reclaimCodexTree removes
  // them after the child is reaped; only auth.json may cross this boundary.
  const refreshedPath = path.join(codexHome, "auth.json");
  const refreshedMetadata = await lstat(refreshedPath);
  if (
    !refreshedMetadata.isFile()
    || refreshedMetadata.isSymbolicLink()
    || refreshedMetadata.uid !== child.uid
    || refreshedMetadata.gid !== child.gid
    || refreshedMetadata.nlink !== 1
  ) {
    throw new Error("Refreshed Codex auth cache is unsafe.");
  }
  await chown(refreshedPath, controllerUid, controllerGid);
  await chmod(refreshedPath, 0o400);
  const refreshed = await validateCodexAuthFile(refreshedPath, {
    expectedUid: controllerUid,
    expectedGid: controllerGid
  });
  const current = await validateCodexAuthFile(baseline.canonicalAuthPath, {
    expectedUid: baseline.canonicalUid,
    expectedGid: baseline.canonicalGid
  });
  if (current.accountId !== baseline.accountId || current.sha256 !== baseline.sha256) {
    throw new Error("Canonical Codex auth changed during the invocation.");
  }
  if (refreshed.accountId !== baseline.accountId) {
    throw new Error("Refreshed Codex auth changed account identity.");
  }
  if (refreshed.sha256 === current.sha256) return false;

  const parent = path.dirname(baseline.canonicalAuthPath);
  const temporary = path.join(parent, `.auth-refresh-${randomUUID()}`);
  const handle = await open(
    temporary,
    constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW,
    0o400
  );
  let closed = false;
  try {
    await handle.writeFile(refreshed.payload);
    await handle.sync();
    await handle.chmod(0o400);
    await handle.chown(baseline.canonicalUid, baseline.canonicalGid);
    await handle.close();
    closed = true;
    await rename(temporary, baseline.canonicalAuthPath);
    const directory = await open(parent, constants.O_RDONLY | constants.O_DIRECTORY);
    try {
      await directory.sync();
    } finally {
      await directory.close();
    }
  } finally {
    if (!closed) await handle.close().catch(() => undefined);
    await unlink(temporary).catch((error) => {
      if (!isErrno(error, "ENOENT")) throw error;
    });
  }
  await validateCodexAuthFile(baseline.canonicalAuthPath, {
    expectedUid: baseline.canonicalUid,
    expectedGid: baseline.canonicalGid
  });
  return true;
}

export async function createCodexHandoffFile(
  outputPath: string,
  child: Pick<CodexChildProcessOptions, "uid" | "gid">
): Promise<void> {
  await writeFile(outputPath, "", { encoding: "utf-8", flag: "wx", mode: 0o600 });
  // The controller has CAP_CHOWN but deliberately lacks CAP_FOWNER.
  // Apply the final mode while it still owns the file.
  await chmod(outputPath, 0o600);
  await chown(outputPath, child.uid, child.gid);
}

export async function readCodexHandoffFile(
  outputPath: string,
  child: Pick<CodexChildProcessOptions, "uid" | "gid">,
  maxBytes = MAX_CODEX_OUTPUT_BYTES
): Promise<string> {
  const before = await lstat(outputPath);
  if (!before.isFile() || before.isSymbolicLink()) {
    throw new Error("Codex output handoff is not a regular file.");
  }
  if (before.uid !== child.uid || before.gid !== child.gid) {
    throw new Error("Codex output handoff has an unexpected owner.");
  }
  if (before.nlink !== 1 || (before.mode & 0o077) !== 0) {
    throw new Error("Codex output handoff is accessible outside the child owner.");
  }
  if (before.size <= 0 || before.size > maxBytes) {
    throw new Error("Codex output handoff has an invalid size.");
  }
  const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? -1;
  const controllerGid = process.getegid?.() ?? process.getgid?.() ?? -1;
  if (controllerUid !== 0 || controllerGid < 0) {
    throw new Error("Only the root Codex controller may reclaim the output handoff.");
  }
  await chown(outputPath, controllerUid, controllerGid);
  await chmod(outputPath, 0o600);
  const payload = await readFile(outputPath);
  const after = await lstat(outputPath);
  if (
    payload.byteLength !== before.size
    || after.size !== before.size
    || after.dev !== before.dev
    || after.ino !== before.ino
  ) {
    throw new Error("Codex output handoff changed while it was read.");
  }
  return payload.toString("utf-8");
}

export function codexReviewPermissionProfileOverride(
  codexHome: string,
  canonicalAuthPath: string = CANONICAL_CODEX_AUTH_FILE
): string {
  const isolatedAuthRoot = path.dirname(path.dirname(path.dirname(path.resolve(codexHome))));
  return `permissions.${CODEX_REVIEW_PERMISSION_PROFILE}={ extends=\":read-only\", filesystem={ ${JSON.stringify(isolatedAuthRoot)}=\"deny\", ${JSON.stringify(path.resolve(path.dirname(canonicalAuthPath)))}=\"deny\" }, network={ enabled=false } }`;
}

export function codexReviewExecCommand(input: {
  command: string[];
  cwd: string;
  outputPath: string;
  codexHome: string;
  model: "gpt-5.6-luna";
  canonicalAuthPath?: string;
}): { executable: string; args: string[] } {
  const executable = input.command[0] ?? "codex";
  const args = [
    ...input.command.slice(1),
    "--ask-for-approval",
    "never",
    "exec",
    "--ignore-user-config",
    "--strict-config",
    "--json",
    "-c",
    'forced_login_method="chatgpt"',
    "-c",
    'shell_environment_policy={ inherit="all" }',
    "-c",
    `default_permissions=\"${CODEX_REVIEW_PERMISSION_PROFILE}\"`,
    "-c",
    codexReviewPermissionProfileOverride(input.codexHome, input.canonicalAuthPath),
    "--ephemeral",
    "--skip-git-repo-check",
    "-C",
    input.cwd,
    "--output-last-message",
    input.outputPath
  ];
  args.push("-m", input.model);
  args.push("-");
  return { executable, args };
}

function isErrno(error: unknown, code: string): error is NodeJS.ErrnoException {
  return error instanceof Error && "code" in error && error.code === code;
}

export async function childUidProcessIds(uid: number, procRoot = "/proc"): Promise<number[]> {
  const processIds: number[] = [];
  for (const entry of await readdir(procRoot, { withFileTypes: true })) {
    if (!/^[0-9]+$/u.test(entry.name)) {
      continue;
    }
    let statusText: string;
    try {
      statusText = await readFile(path.join(procRoot, entry.name, "status"), "utf-8");
    } catch (error) {
      if (isErrno(error, "ENOENT") || isErrno(error, "ESRCH")) {
        continue;
      }
      if (isErrno(error, "EACCES") || isErrno(error, "EPERM")) {
        throw new Error(`Cannot inspect process ${entry.name} while enforcing the child-UID boundary.`, { cause: error });
      }
      throw error;
    }
    const uidLine = statusText.split("\n").find((line) => line.startsWith("Uid:"));
    const stateLine = statusText.split("\n").find((line) => line.startsWith("State:"));
    const processUids = new Set(
      (uidLine?.slice(4).match(/[0-9]+/gu) ?? []).map((value) => Number.parseInt(value, 10))
    );
    const state = stateLine?.slice(6).trim().slice(0, 1) ?? "";
    if (processUids.has(uid) && state !== "Z") {
      processIds.push(Number.parseInt(entry.name, 10));
    }
  }
  return processIds.sort((left, right) => left - right);
}

export async function reapChildUidProcesses(
  uid: number,
  input: {
    timeoutMs?: number;
    procRoot?: string;
    killProcess?: (pid: number, signal: NodeJS.Signals) => void;
    pause?: (milliseconds: number) => Promise<void>;
  } = {}
): Promise<boolean> {
  const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? -1;
  if (uid <= 0 || uid === controllerUid) {
    throw new Error("The reaped child UID must be positive and distinct from the controller UID.");
  }
  const procRoot = input.procRoot ?? "/proc";
  const killProcess = input.killProcess ?? ((pid: number, signal: NodeJS.Signals) => process.kill(pid, signal));
  const pause = input.pause ?? ((milliseconds: number) => new Promise<void>((resolve) => setTimeout(resolve, milliseconds)));
  const deadline = Date.now() + (input.timeoutMs ?? 3000);
  while (true) {
    const processIds = await childUidProcessIds(uid, procRoot);
    if (processIds.length === 0) {
      return true;
    }
    for (const processId of processIds) {
      try {
        killProcess(processId, "SIGSTOP");
      } catch (error) {
        if (!isErrno(error, "ESRCH") && !isErrno(error, "EPERM")) {
          throw error;
        }
      }
    }
    for (const processId of await childUidProcessIds(uid, procRoot)) {
      try {
        killProcess(processId, "SIGKILL");
      } catch (error) {
        if (!isErrno(error, "ESRCH") && !isErrno(error, "EPERM")) {
          throw error;
        }
      }
    }
    if (Date.now() >= deadline) {
      return (await childUidProcessIds(uid, procRoot)).length === 0;
    }
    await pause(20);
  }
}

export async function requireChildUidReaped(child: Pick<CodexChildProcessOptions, "uid">): Promise<void> {
  let detail: string;
  try {
    if (await reapChildUidProcesses(child.uid)) {
      return;
    }
    detail = `UID ${child.uid} survived process-group and UID cleanup.`;
  } catch (error) {
    detail = `UID ${child.uid} cleanup could not be proven: ${error instanceof Error ? error.message : String(error)}`;
  }
  console.error(`Security boundary failure: ${detail}`);
  process.exit(70);
}

export async function runWithCodexChildBoundary<T>(
  child: Pick<CodexChildProcessOptions, "uid">,
  invocation: () => Promise<T>,
  reaper: (target: Pick<CodexChildProcessOptions, "uid">) => Promise<void> = requireChildUidReaped
): Promise<T> {
  try {
    return await invocation();
  } finally {
    // Reaping before the invocation settles would kill Codex's own bwrap and
    // unshare helpers. The dedicated UID sweep is strictly post-invocation.
    await reaper(child);
  }
}

export async function reclaimCodexTree(root: string): Promise<void> {
  let rootStat: Stats;
  try {
    rootStat = await lstat(root);
  } catch (error) {
    if (isErrno(error, "ENOENT")) {
      return;
    }
    throw error;
  }
  if (rootStat.isSymbolicLink()) {
    return;
  }
  const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? -1;
  const controllerGid = process.getegid?.() ?? process.getgid?.() ?? -1;
  if (controllerUid !== 0 || controllerGid < 0) {
    throw new Error("Only the root Codex controller may reclaim the disposable child tree.");
  }
  await chown(root, controllerUid, controllerGid);
  if (rootStat.isDirectory()) {
    await chmod(root, 0o700);
    for (const entry of await readdir(root, { withFileTypes: true })) {
      await reclaimCodexTree(path.join(root, entry.name));
    }
    return;
  }
  if (rootStat.isFile()) {
    await chmod(root, 0o600);
    return;
  }
  throw new Error(`Unsupported node in disposable Codex tree: ${root}`);
}

export async function copyStorageFileIntoWorkspace(
  storageRoot: string,
  storagePath: string,
  destination: string
): Promise<void> {
  const lexicalRoot = path.resolve(storageRoot);
  const canonicalRoot = await realpath(storageRoot);
  if (canonicalRoot !== lexicalRoot || !(await lstat(canonicalRoot)).isDirectory()) {
    throw new Error("STORAGE_DIR must be a canonical real directory.");
  }

  const source = await open(storagePath, constants.O_RDONLY | constants.O_NOFOLLOW);
  let target: Awaited<ReturnType<typeof open>> | undefined;
  let targetCreated = false;
  try {
    const [sourceStat, canonicalSource] = await Promise.all([
      source.stat(),
      realpath(`/proc/self/fd/${source.fd}`)
    ]);
    const relativeSource = path.relative(canonicalRoot, canonicalSource);
    if (
      relativeSource === ""
      || relativeSource === ".."
      || relativeSource.startsWith(`..${path.sep}`)
      || path.isAbsolute(relativeSource)
    ) {
      throw new Error("Storage evidence resolved outside STORAGE_DIR.");
    }
    if (canonicalSource !== path.resolve(storagePath)) {
      throw new Error("Storage evidence must not traverse symbolic links.");
    }
    if (!sourceStat.isFile()) {
      throw new Error("Storage evidence must be a regular file.");
    }

    target = await open(
      destination,
      constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW,
      0o600
    );
    targetCreated = true;
    const buffer = Buffer.allocUnsafe(1024 * 1024);
    let sourcePosition = 0;
    let destinationPosition = 0;
    while (true) {
      const { bytesRead } = await source.read(buffer, 0, buffer.byteLength, sourcePosition);
      if (bytesRead === 0) {
        break;
      }
      sourcePosition += bytesRead;
      let offset = 0;
      while (offset < bytesRead) {
        const { bytesWritten } = await target.write(
          buffer,
          offset,
          bytesRead - offset,
          destinationPosition
        );
        if (bytesWritten <= 0) {
          throw new Error("Could not finish the bounded storage evidence copy.");
        }
        offset += bytesWritten;
        destinationPosition += bytesWritten;
      }
    }
    await target.chmod(0o600);
  } catch (error) {
    await target?.close().catch(() => undefined);
    target = undefined;
    if (targetCreated) {
      await unlink(destination).catch((unlinkError) => {
        if (!isErrno(unlinkError, "ENOENT")) {
          throw unlinkError;
        }
      });
    }
    throw error;
  } finally {
    await target?.close();
    await source.close();
  }
}

export async function prepareCodexWorkspace(
  workspace: string,
  child: Pick<CodexChildProcessOptions, "uid" | "gid">,
  input: { writable: boolean }
): Promise<void> {
  const rootStat = await lstat(workspace);
  if (!rootStat.isDirectory() || rootStat.isSymbolicLink()) {
    throw new Error(`Codex workspace must be a real directory: ${workspace}`);
  }

  const controllerUid = process.geteuid?.() ?? process.getuid?.() ?? -1;
  const preparedPaths: Array<{ target: string; targetStat: Stats }> = [];
  const collect = async (target: string): Promise<void> => {
    const targetStat = await lstat(target);
    if (targetStat.isSymbolicLink()) {
      return;
    }
    if (targetStat.isDirectory()) {
      for (const entry of await readdir(target, { withFileTypes: true })) {
        await collect(path.join(target, entry.name));
      }
    } else if (!targetStat.isFile()) {
      throw new Error(`Unsupported node in Codex workspace: ${target}`);
    }
    if (targetStat.uid !== controllerUid) {
      throw new Error(`Codex workspace must be controller-owned before handoff: ${target}`);
    }
    preparedPaths.push({ target, targetStat });
  };

  await collect(workspace);
  for (const { target, targetStat } of preparedPaths) {
    const mode = targetStat.isDirectory()
      ? input.writable
        ? 0o701
        : 0o501
      : input.writable
        ? 0o600 | (targetStat.mode & 0o100)
        : 0o400 | (targetStat.mode & 0o100);

    // The controller intentionally has CAP_CHOWN but not CAP_FOWNER. Set the
    // final mode while it still owns the node, then transfer ownership.
    await chmod(target, mode);
    await chown(target, child.uid, child.gid);
  }
}
