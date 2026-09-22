import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, mkdir, open, opendir, realpath, stat, unlink, type FileHandle } from "node:fs/promises";
import path from "node:path";
import { SourceUploadManifestSchema, type SourceUploadManifest } from "@topomare/rockingest-core";
import {
  allowedExtensions, detectUploadMediaType, prepareUploadDirectories,
  safeUploadFilename, type StagedDocumentUpload
} from "./documentUpload.js";

export class ResumableUploadError extends Error {
  constructor(readonly code: string, message: string, readonly statusCode = 409) {
    super(message);
  }
}

export async function resumableUploadPath(storageRoot: string, uploadId: string): Promise<string> {
  if (!/^[a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/u.test(uploadId)) {
    throw new ResumableUploadError("invalid_upload_id", "Invalid upload identity.", 400);
  }
  const { originalsDirectory } = await prepareUploadDirectories(storageRoot);
  const directory = path.join(path.resolve(storageRoot), ".resumable-uploads");
  await mkdir(directory, { recursive: true, mode: 0o700 });
  const [metadata, canonical, originals] = await Promise.all([lstat(directory), realpath(directory), stat(originalsDirectory)]);
  if (!metadata.isDirectory() || metadata.isSymbolicLink() || canonical !== directory || metadata.dev !== originals.dev
    || metadata.uid !== process.getuid?.() || (metadata.mode & 0o077) !== 0) {
    throw new ResumableUploadError("unsafe_upload_storage", "Upload staging must be private and on the original's filesystem.", 500);
  }
  return path.join(directory, `${uploadId}.part`);
}

async function checkedHandle(filename: string, writable: boolean): Promise<FileHandle> {
  const handle = await open(filename, (writable ? constants.O_RDWR : constants.O_RDONLY) | constants.O_NOFOLLOW);
  try {
    const info = await handle.stat();
    if (!info.isFile() || info.uid !== process.getuid?.() || info.gid !== process.getgid?.()
      || (writable ? (info.mode & 0o7777) !== 0o600 || info.nlink !== 1
        : ![0o400, 0o600].includes(info.mode & 0o7777) || info.nlink < 1 || info.nlink > 2)
      || await realpath(`/proc/self/fd/${handle.fd}`) !== filename) {
      throw new ResumableUploadError("unsafe_upload_storage", "Upload staging metadata changed.", 500);
    }
    return handle;
  } catch (error) {
    await handle.close();
    throw error;
  }
}

export async function createResumableUploadFile(storageRoot: string, uploadId: string): Promise<void> {
  const filename = await resumableUploadPath(storageRoot, uploadId);
  const handle = await open(filename, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
  try { await handle.sync(); } finally { await handle.close(); }
  const directory = await open(path.dirname(filename), constants.O_RDONLY | constants.O_DIRECTORY);
  try { await directory.sync(); } finally { await directory.close(); }
}

export async function removeResumableUploadFile(storageRoot: string, uploadId: string): Promise<void> {
  const filename = await resumableUploadPath(storageRoot, uploadId);
  try { await unlink(filename); } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return;
  }
  const directory = await open(path.dirname(filename), constants.O_RDONLY | constants.O_DIRECTORY);
  try { await directory.sync(); } finally { await directory.close(); }
}

/** Recover abandoned staging created before a session transaction committed. */
export async function cleanupOrphanUploadFiles(storageRoot: string, exists: (uploadId: string) => Promise<boolean>,
  now = Date.now()): Promise<number> {
  const example = await resumableUploadPath(storageRoot, "00000000-0000-4000-8000-000000000000");
  const directory = await opendir(path.dirname(example));
  let scanned = 0;
  let removed = 0;
  for await (const entry of directory) {
    if (++scanned > 1000) break;
    const match = /^([a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})\.part$/u.exec(entry.name);
    if (!match || !entry.isFile() || entry.isSymbolicLink()) continue;
    const info = await lstat(path.join(path.dirname(example), entry.name));
    if (info.uid !== process.getuid?.() || now - info.mtimeMs < 24 * 60 * 60 * 1000 || await exists(match[1]!)) continue;
    await removeResumableUploadFile(storageRoot, match[1]!);
    removed++;
  }
  return removed;
}

/** Call under the session's DB row lock; committedBytes is the durable checkpoint. */
export async function writeResumableUploadChunk(input: {
  storageRoot: string; uploadId: string; manifest: SourceUploadManifest; committedBytes: number;
  offset: number; declaredSha256: string; body: AsyncIterable<Uint8Array>;
}): Promise<number> {
  const manifest = SourceUploadManifestSchema.parse(input.manifest);
  const { offset, committedBytes } = input;
  const expectedLength = Math.min(manifest.chunkSizeBytes, manifest.sizeBytes - offset);
  const chunkIndex = offset / manifest.chunkSizeBytes;
  if (!Number.isSafeInteger(offset) || offset < 0 || offset > committedBytes || offset >= manifest.sizeBytes
    || !Number.isInteger(chunkIndex) || manifest.chunkSha256s[chunkIndex] !== input.declaredSha256) {
    throw new ResumableUploadError("chunk_manifest_mismatch", "Chunk position or digest does not match the upload manifest.");
  }
  const retry = offset < committedBytes;
  if (retry && offset + expectedLength > committedBytes) throw new ResumableUploadError("invalid_chunk_checkpoint", "Invalid committed chunk boundary.");
  const filename = await resumableUploadPath(input.storageRoot, input.uploadId);
  const handle = await checkedHandle(filename, !retry);
  let length = 0;
  let mayTruncate = false;
  const hash = createHash("sha256");
  try {
    const actual = await handle.stat();
    if (actual.size < committedBytes) throw new ResumableUploadError("upload_bytes_missing", "Previously committed upload bytes are missing.");
    mayTruncate = !retry;
    // A previous process may have written a partial chunk before its DB commit.
    // Never discard committed bytes; trim only that uncommitted tail.
    if (!retry && actual.size > committedBytes) await handle.truncate(committedBytes);
    for await (const bytes of input.body) {
      const buffer = Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      if (length + buffer.length > expectedLength) throw new ResumableUploadError("chunk_too_large", "Chunk exceeds its declared length.", 413);
      hash.update(buffer);
      if (!retry) {
        let written = 0;
        while (written < buffer.length) {
          const result = await handle.write(buffer, written, buffer.length - written, offset + length + written);
          if (!result.bytesWritten) throw new Error("Upload write made no progress.");
          written += result.bytesWritten;
        }
      }
      length += buffer.length;
    }
    if (length !== expectedLength) throw new ResumableUploadError("chunk_incomplete", "Chunk ended before its declared length.", 400);
    if (hash.digest("hex") !== input.declaredSha256) throw new ResumableUploadError("chunk_checksum_mismatch", "Chunk checksum failed; retry the same chunk.");
    if (!retry) await handle.sync();
    return retry ? committedBytes : offset + length;
  } catch (error) {
    if (mayTruncate) { await handle.truncate(committedBytes); await handle.sync(); }
    throw error;
  } finally {
    await handle.close();
  }
}

/** Re-read all chunk commitments before sealing the exact whole-file digest. */
export async function verifyResumableUpload(input: {
  storageRoot: string; uploadId: string; manifest: SourceUploadManifest;
}): Promise<StagedDocumentUpload> {
  const manifest = SourceUploadManifestSchema.parse(input.manifest);
  const stagingPath = await resumableUploadPath(input.storageRoot, input.uploadId);
  const handle = await checkedHandle(stagingPath, false);
  const hash = createHash("sha256");
  let chunkHash = createHash("sha256");
  let bytesInChunk = 0;
  let chunkIndex = 0;
  let sizeBytes = 0;
  let header = Buffer.alloc(0);
  try {
    const before = await handle.stat();
    if (before.size !== manifest.sizeBytes) throw new ResumableUploadError("upload_incomplete", "Source size does not match its manifest.");
    for await (const raw of handle.createReadStream({ autoClose: false, highWaterMark: 64 * 1024 })) {
      const bytes = Buffer.from(raw);
      if (header.length < 16) header = Buffer.concat([header, bytes.subarray(0, 16 - header.length)]);
      hash.update(bytes);
      sizeBytes += bytes.length;
      if (sizeBytes > manifest.sizeBytes) throw new ResumableUploadError("upload_size_changed", "Source changed during verification.");
      let offset = 0;
      while (offset < bytes.length) {
        const amount = Math.min(manifest.chunkSizeBytes - bytesInChunk, bytes.length - offset);
        chunkHash.update(bytes.subarray(offset, offset + amount));
        bytesInChunk += amount;
        offset += amount;
        if (bytesInChunk === manifest.chunkSizeBytes) {
          if (chunkHash.digest("hex") !== manifest.chunkSha256s[chunkIndex++]) {
            throw new ResumableUploadError("source_checksum_mismatch", "A stored chunk no longer matches the source manifest.");
          }
          bytesInChunk = 0;
          chunkHash = createHash("sha256");
        }
      }
    }
    if (bytesInChunk && chunkHash.digest("hex") !== manifest.chunkSha256s[chunkIndex++]) {
      throw new ResumableUploadError("source_checksum_mismatch", "The final stored chunk no longer matches the source manifest.");
    }
    const after = await handle.stat();
    if (sizeBytes !== manifest.sizeBytes || chunkIndex !== manifest.chunkSha256s.length
      || before.size !== after.size || before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs) {
      throw new ResumableUploadError("upload_size_changed", "Source changed during verification.");
    }
    const sha256 = hash.digest("hex");
    if (manifest.expectedSha256 && manifest.expectedSha256 !== sha256) {
      throw new ResumableUploadError("source_checksum_mismatch", "Whole-file checksum does not match the expected source.");
    }
    const mediaType = detectUploadMediaType(header, manifest.fileName);
    if (!mediaType || mediaType !== manifest.mediaType || !allowedExtensions(mediaType).includes(path.extname(manifest.fileName).toLowerCase())) {
      throw new ResumableUploadError("source_format_mismatch", "Source signature, media type and filename extension must agree.", 415);
    }
    await handle.chmod(0o400);
    await handle.sync();
    return { originalFilename: manifest.fileName, mediaType, sha256, sizeBytes, stagingPath,
      storagePath: path.join(path.resolve(input.storageRoot), "originals", `${sha256}-${safeUploadFilename(manifest.fileName)}`) };
  } finally { await handle.close(); }
}
