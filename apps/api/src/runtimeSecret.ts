import { constants, type Stats } from "node:fs";
import { lstat, open } from "node:fs/promises";

export function hasPrivateRuntimeFilePermissions(
  metadata: Pick<Stats, "uid" | "gid" | "mode">,
  effectiveUid = process.geteuid?.() ?? -1,
  effectiveGid = process.getegid?.() ?? -1
): boolean {
  const mode = metadata.mode & 0o777;
  const processOwned = metadata.uid === effectiveUid && (mode === 0o400 || mode === 0o600);
  const productionGroupReadable = metadata.uid === 0 && metadata.gid === effectiveGid && mode === 0o440;
  return processOwned || productionGroupReadable;
}

export async function readPrivateRuntimeFile(path: string, maxBytes: number): Promise<Buffer> {
  const metadata = await lstat(path);
  if (!metadata.isFile() || metadata.isSymbolicLink() || metadata.nlink !== 1 || metadata.size < 1 || metadata.size > maxBytes) {
    throw new Error("Private runtime file has an invalid type or size.");
  }
  if (!hasPrivateRuntimeFilePermissions(metadata)) {
    throw new Error("Private runtime file permissions do not match the runtime identity.");
  }
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  const bytes = Buffer.alloc(maxBytes + 1);
  const stable = (left: Stats, right: Stats) => ["dev", "ino", "mode", "uid", "gid", "size", "mtimeMs", "ctimeMs", "nlink"].every(key => left[key as keyof Stats] === right[key as keyof Stats]);
  try {
    const before = await handle.stat();
    if (!stable(metadata, before)) throw new Error("Private runtime file changed before reading.");
    let count = 0;
    while (count < bytes.length) {
      const result = await handle.read(bytes, count, bytes.length - count, count);
      if (!result.bytesRead) break;
      count += result.bytesRead;
    }
    if (count !== before.size || count > maxBytes || !stable(before, await handle.stat())) throw new Error("Private runtime file changed while reading.");
    return Buffer.from(bytes.subarray(0, count));
  } finally { bytes.fill(0); await handle.close(); }
}

export async function readRuntimeToken(path: string): Promise<string> {
  const bytes = await readPrivateRuntimeFile(path, 4_096);
  try {
    const token = bytes.toString("utf8").trim();
    if (token.length < 32 || token.length > 512 || /\s/u.test(token)) {
      throw new Error("Runtime token has an invalid shape.");
    }
    return token;
  } finally {
    bytes.fill(0);
  }
}
