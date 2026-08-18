import { chmod, chown, lstat, readdir } from "node:fs/promises";
import path from "node:path";

const DEFAULT_CODEX_CHILD_UID = 10002;
const DEFAULT_CODEX_CHILD_GID = 10002;
const MAX_POSIX_ID = 2_147_483_647;

export const CODEX_REVIEW_SANDBOX = "read-only" as const;

export const CODEX_CHILD_ENVIRONMENT_KEYS = [
  "PATH",
  "HOME",
  "CODEX_HOME",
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
  "LC_TIME",
  "HTTP_PROXY",
  "HTTPS_PROXY",
  "ALL_PROXY",
  "NO_PROXY",
  "http_proxy",
  "https_proxy",
  "all_proxy",
  "no_proxy"
] as const;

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
  return { uid, gid, env: codexChildEnvironment(source) };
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

  const prepare = async (target: string): Promise<void> => {
    const targetStat = await lstat(target);
    if (targetStat.isSymbolicLink()) {
      return;
    }
    if (targetStat.isDirectory()) {
      for (const entry of await readdir(target, { withFileTypes: true })) {
        await prepare(path.join(target, entry.name));
      }
    } else if (!targetStat.isFile()) {
      throw new Error(`Unsupported node in Codex workspace: ${target}`);
    }

    await chown(target, child.uid, child.gid);
    const currentMode = targetStat.mode & 0o777;
    const withoutSharedWrites = currentMode & ~0o022;
    const mode = targetStat.isDirectory()
      ? input.writable
        ? withoutSharedWrites | 0o700
        : (withoutSharedWrites & ~0o200) | 0o500
      : input.writable
        ? withoutSharedWrites | 0o600
        : (withoutSharedWrites & ~0o200) | 0o400;
    await chmod(target, mode);
  };

  await prepare(workspace);
}
