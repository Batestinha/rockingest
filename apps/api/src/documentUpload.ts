import { createHash, randomUUID } from "node:crypto";
import { constants, type Stats } from "node:fs";
import {
  link,
  lstat,
  mkdir,
  open,
  readdir,
  realpath,
  stat,
  unlink,
  type FileHandle
} from "node:fs/promises";
import path from "node:path";
import { MAX_SOURCE_UPLOAD_BYTES } from "@topomare/rockingest-core";

export const MAX_UPLOAD_BYTES = MAX_SOURCE_UPLOAD_BYTES;
export const ABANDONED_UPLOAD_AGE_MS = 24 * 60 * 60 * 1_000;
const HEADER_BYTES = 16;
const STAGING_DIRECTORY = ".upload-staging";
const ORIGINALS_DIRECTORY = "originals";
const STAGING_FILE_PATTERN = /^upload-[0-9a-f-]{36}\.part$/u;

export interface MultipartUpload {
  filename: string;
  mimetype?: string;
  file: AsyncIterable<Uint8Array> & { truncated?: boolean; destroy?: (error?: Error) => void };
}

export interface StagedDocumentUpload {
  originalFilename: string;
  mediaType: SupportedUploadMediaType;
  sha256: string;
  sizeBytes: number;
  stagingPath: string;
  storagePath: string;
}

export type SupportedUploadMediaType =
  | "application/pdf"
  | "image/png"
  | "image/jpeg"
  | "image/webp"
  | "image/tiff"
  | "image/bmp"
  | "application/zip"
  | "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

export class DocumentUploadError extends Error {
  constructor(
    readonly code:
      | "empty_upload"
      | "upload_too_large"
      | "truncated_upload"
      | "invalid_multipart"
      | "unsupported_format"
      | "media_type_mismatch"
      | "extension_mismatch"
      | "unsafe_storage",
    message: string,
    readonly statusCode: number
  ) {
    super(message);
    this.name = "DocumentUploadError";
  }
}

export function normalizeMultipartUploadError(error: unknown): DocumentUploadError | null {
  if (error instanceof DocumentUploadError) return error;
  const code = typeof error === "object" && error !== null && "code" in error
    ? String((error as { code?: unknown }).code ?? "")
    : "";
  if (code === "FST_REQ_FILE_TOO_LARGE") {
    return new DocumentUploadError(
      "upload_too_large",
      `Source uploads may not exceed ${MAX_UPLOAD_BYTES} bytes.`,
      413
    );
  }
  if (["FST_FILES_LIMIT", "FST_FIELDS_LIMIT", "FST_PARTS_LIMIT", "FST_INVALID_MULTIPART_CONTENT_TYPE"].includes(code)) {
    return new DocumentUploadError(
      "invalid_multipart",
      "The upload must contain exactly one file part and no form fields.",
      400
    );
  }
  const message = error instanceof Error ? error.message : String(error);
  if (/unexpected end of (?:form|multipart data)|premature close/iu.test(message)) {
    return new DocumentUploadError(
      "truncated_upload",
      "The multipart upload ended before the complete source file was received.",
      400
    );
  }
  return null;
}

export function safeUploadFilename(filename: string): string {
  const basename = path.basename(filename).replace(/[^a-zA-Z0-9._-]+/gu, "_");
  return basename.slice(0, 180) || "source";
}

export function detectUploadMediaType(header: Uint8Array, filename = ""): SupportedUploadMediaType | null {
  const bytes = Buffer.from(header);
  if (bytes.length >= 4 && bytes[0] === 0x50 && bytes[1] === 0x4b
      && ((bytes[2] === 3 && bytes[3] === 4) || (bytes[2] === 5 && bytes[3] === 6))) {
    // Container contents are validated offline before any source is promoted.
    return path.extname(filename).toLowerCase() === '.docx'
      ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' : 'application/zip';
  }
  if (bytes.length >= 5 && bytes.subarray(0, 5).equals(Buffer.from("%PDF-", "ascii"))) {
    return "application/pdf";
  }
  if (bytes.length >= 8 && bytes.subarray(0, 8).equals(
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
  )) {
    return "image/png";
  }
  if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return "image/jpeg";
  }
  if (
    bytes.length >= 12
    && bytes.subarray(0, 4).toString("ascii") === "RIFF"
    && bytes.subarray(8, 12).toString("ascii") === "WEBP"
  ) {
    return "image/webp";
  }
  if (
    bytes.length >= 4
    && (
      bytes.subarray(0, 4).equals(Buffer.from([0x49, 0x49, 0x2a, 0x00]))
      || bytes.subarray(0, 4).equals(Buffer.from([0x4d, 0x4d, 0x00, 0x2a]))
    )
  ) {
    return "image/tiff";
  }
  if (bytes.length >= 2 && bytes[0] === 0x42 && bytes[1] === 0x4d) {
    return "image/bmp";
  }
  return null;
}

export function allowedExtensions(mediaType: SupportedUploadMediaType): readonly string[] {
  switch (mediaType) {
    case "application/pdf": return [".pdf"];
    case "application/zip": return [".zip"];
    case "application/vnd.openxmlformats-officedocument.wordprocessingml.document": return [".docx"];
    case "image/png": return [".png"];
    case "image/jpeg": return [".jpg", ".jpeg"];
    case "image/webp": return [".webp"];
    case "image/tiff": return [".tif", ".tiff"];
    case "image/bmp": return [".bmp"];
  }
}

async function requireSafeDirectory(directory: string): Promise<void> {
  const lexical = path.resolve(directory);
  const [canonical, metadata] = await Promise.all([realpath(directory), lstat(directory)]);
  if (!metadata.isDirectory() || metadata.isSymbolicLink() || canonical !== lexical) {
    throw new DocumentUploadError(
      "unsafe_storage",
      "Upload storage must be a canonical directory without symbolic links.",
      500
    );
  }
}

export async function prepareUploadDirectories(storageRoot: string): Promise<{
  stagingDirectory: string;
  originalsDirectory: string;
}> {
  const root = path.resolve(storageRoot);
  await mkdir(root, { recursive: true, mode: 0o700 });
  await requireSafeDirectory(root);
  const stagingDirectory = path.join(root, STAGING_DIRECTORY);
  const originalsDirectory = path.join(root, ORIGINALS_DIRECTORY);
  await Promise.all([
    mkdir(stagingDirectory, { recursive: true, mode: 0o700 }),
    mkdir(originalsDirectory, { recursive: true, mode: 0o700 })
  ]);
  await Promise.all([
    requireSafeDirectory(stagingDirectory),
    requireSafeDirectory(originalsDirectory)
  ]);
  const [stagingStat, originalsStat] = await Promise.all([
    stat(stagingDirectory),
    stat(originalsDirectory)
  ]);
  if (stagingStat.dev !== originalsStat.dev) {
    throw new DocumentUploadError(
      "unsafe_storage",
      "Upload staging and immutable originals must use the same filesystem.",
      500
    );
  }
  return { stagingDirectory, originalsDirectory };
}

async function writeAll(handle: FileHandle, chunk: Uint8Array): Promise<void> {
  const buffer = Buffer.from(chunk.buffer, chunk.byteOffset, chunk.byteLength);
  let offset = 0;
  while (offset < buffer.byteLength) {
    const { bytesWritten } = await handle.write(buffer, offset, buffer.byteLength - offset, null);
    if (bytesWritten <= 0) throw new Error("Upload staging write made no progress.");
    offset += bytesWritten;
  }
}

async function syncDirectory(directory: string): Promise<void> {
  const handle = await open(directory, constants.O_RDONLY | constants.O_DIRECTORY);
  try {
    await handle.sync();
  } finally {
    await handle.close();
  }
}

export async function stageDocumentUpload(
  storageRoot: string,
  upload: MultipartUpload,
  maxBytes = MAX_UPLOAD_BYTES
): Promise<StagedDocumentUpload> {
  const { stagingDirectory, originalsDirectory } = await prepareUploadDirectories(storageRoot);
  const stagingPath = path.join(stagingDirectory, `upload-${randomUUID()}.part`);
  const handle = await open(stagingPath, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
  const hash = createHash("sha256");
  let sizeBytes = 0;
  let header = Buffer.alloc(0);
  let completed = false;
  try {
    for await (const rawChunk of upload.file) {
      const chunk = Buffer.from(rawChunk);
      if (chunk.byteLength === 0) continue;
      sizeBytes += chunk.byteLength;
      if (sizeBytes > maxBytes) {
        upload.file.destroy?.();
        throw new DocumentUploadError(
          "upload_too_large",
          `Source uploads may not exceed ${maxBytes} bytes.`,
          413
        );
      }
      if (header.byteLength < HEADER_BYTES) {
        header = Buffer.concat([
          header,
          chunk.subarray(0, HEADER_BYTES - header.byteLength)
        ]);
      }
      hash.update(chunk);
      await writeAll(handle, chunk);
    }
    if (upload.file.truncated) {
      throw new DocumentUploadError(
        "upload_too_large",
        `Source uploads may not exceed ${maxBytes} bytes.`,
        413
      );
    }
    if (sizeBytes === 0) {
      throw new DocumentUploadError("empty_upload", "Source uploads may not be empty.", 400);
    }
    const mediaType = detectUploadMediaType(header, upload.filename);
    if (!mediaType) {
      throw new DocumentUploadError(
        "unsupported_format",
        "Only PDF, DOCX, ZIP, PNG, JPEG, WebP, TIFF, and BMP source files are supported.",
        415
      );
    }
    const declaredMediaType = upload.mimetype?.trim().toLowerCase();
    if (
      declaredMediaType
      && declaredMediaType !== "application/octet-stream"
      && declaredMediaType !== mediaType
    ) {
      throw new DocumentUploadError(
        "media_type_mismatch",
        "The declared upload media type does not match its validated file signature.",
        415
      );
    }
    const extension = path.extname(upload.filename).toLowerCase();
    if (!allowedExtensions(mediaType).includes(extension)) {
      throw new DocumentUploadError(
        "extension_mismatch",
        "The source filename extension does not match its validated file signature.",
        415
      );
    }
    // The inode is read-only before it can become reachable from the
    // immutable originals directory.
    await handle.chmod(0o400);
    await handle.sync();
    const sha256 = hash.digest("hex");
    const storagePath = path.join(
      originalsDirectory,
      `${sha256}-${safeUploadFilename(upload.filename)}`
    );
    completed = true;
    return {
      originalFilename: upload.filename,
      mediaType,
      sha256,
      sizeBytes,
      stagingPath,
      storagePath
    };
  } catch (error) {
    throw normalizeMultipartUploadError(error) ?? error;
  } finally {
    await handle.close().catch(() => undefined);
    if (!completed) {
      const removed = await unlink(stagingPath).then(() => true).catch(() => false);
      if (removed) await syncDirectory(stagingDirectory);
    }
  }
}

function isSafeImmutableUploadMetadata(
  metadata: Stats,
  expectedOwner: { uid: number; gid: number }
): boolean {
  return metadata.isFile()
    && (metadata.mode & 0o7777) === 0o400
    && metadata.uid === expectedOwner.uid
    && metadata.gid === expectedOwner.gid
    && metadata.nlink >= 1
    && metadata.nlink <= 2;
}

async function sha256PublishedFile(
  filePath: string,
  expectedOwner: { uid: number; gid: number }
): Promise<{ sha256: string; sizeBytes: number }> {
  const handle = await open(filePath, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const metadata = await handle.stat();
    // A no-overwrite publication briefly has two links: the private staging
    // name and the immutable original name. Accept exactly that recoverable
    // state while rejecting an unexpectedly multiply-linked target.
    if (!isSafeImmutableUploadMetadata(metadata, expectedOwner)) {
      throw new DocumentUploadError("unsafe_storage", "Immutable upload target is unsafe.", 500);
    }
    const hash = createHash("sha256");
    let sizeBytes = 0;
    for await (const chunk of handle.createReadStream({ autoClose: false })) {
      hash.update(chunk);
      sizeBytes += chunk.byteLength;
    }
    const current = await lstat(filePath);
    if (
      !isSafeImmutableUploadMetadata(current, expectedOwner)
      || current.isSymbolicLink()
      || current.dev !== metadata.dev
      || current.ino !== metadata.ino
      || current.size !== metadata.size
      || sizeBytes !== metadata.size
    ) {
      throw new DocumentUploadError("unsafe_storage", "Immutable upload target changed while being verified.", 500);
    }
    return { sha256: hash.digest("hex"), sizeBytes };
  } finally {
    await handle.close();
  }
}

export async function publishStagedDocumentUpload(
  upload: StagedDocumentUpload,
  options: { retainStaging?: boolean } = {}
): Promise<void> {
  const stagedMetadata = await lstat(upload.stagingPath);
  // A resumable completion retains its staging name until the DB commit. A
  // crashed completion can therefore replay the exact already-published inode.
  const previousTarget = options.retainStaging && stagedMetadata.nlink === 2
    ? await lstat(upload.storagePath).catch(() => null) : null;
  const replayLink = previousTarget?.isFile() && !previousTarget.isSymbolicLink()
    && previousTarget.dev === stagedMetadata.dev && previousTarget.ino === stagedMetadata.ino;
  if (
    !stagedMetadata.isFile()
    || stagedMetadata.isSymbolicLink()
    || (stagedMetadata.mode & 0o7777) !== 0o400
    || (stagedMetadata.nlink !== 1 && !replayLink)
    || stagedMetadata.size !== upload.sizeBytes
  ) {
    throw new DocumentUploadError("unsafe_storage", "Upload staging file is unsafe.", 500);
  }
  let published = false;
  try {
    // link(2) publishes a same-filesystem staged inode atomically and fails
    // with EEXIST instead of replacing immutable evidence.
    await link(upload.stagingPath, upload.storagePath);
    published = true;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
    const existing = await sha256PublishedFile(upload.storagePath, {
      uid: stagedMetadata.uid,
      gid: stagedMetadata.gid
    });
    if (existing.sha256 !== upload.sha256 || existing.sizeBytes !== upload.sizeBytes) {
      throw new Error("Immutable upload target already exists with different bytes.");
    }
  }
  if (published) {
    await syncDirectory(path.dirname(upload.storagePath));
  }
  if (options.retainStaging) return;
  await unlink(upload.stagingPath);
  await syncDirectory(path.dirname(upload.stagingPath));
}

export async function discardStagedDocumentUpload(upload: StagedDocumentUpload): Promise<void> {
  const removed = await unlink(upload.stagingPath).then(() => true).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== "ENOENT") throw error;
    return false;
  });
  if (removed) await syncDirectory(path.dirname(upload.stagingPath));
}

export async function cleanupAbandonedDocumentUploads(
  storageRoot: string,
  input: { now?: number; minimumAgeMs?: number } = {}
): Promise<string[]> {
  const { stagingDirectory } = await prepareUploadDirectories(storageRoot);
  const now = input.now ?? Date.now();
  const minimumAgeMs = input.minimumAgeMs ?? ABANDONED_UPLOAD_AGE_MS;
  const removed: string[] = [];
  for (const entry of await readdir(stagingDirectory, { withFileTypes: true })) {
    if (!STAGING_FILE_PATTERN.test(entry.name) || !entry.isFile() || entry.isSymbolicLink()) continue;
    const candidate = path.join(stagingDirectory, entry.name);
    const metadata = await lstat(candidate);
    if (!metadata.isFile() || metadata.isSymbolicLink()) continue;
    if (now - metadata.mtimeMs < minimumAgeMs) continue;
    // A controller crash can leave the staging name hard-linked to an already
    // published original. Removing only the old private staging directory
    // entry is safe and restores the final original to a single link.
    await unlink(candidate);
    removed.push(candidate);
  }
  if (removed.length > 0) await syncDirectory(stagingDirectory);
  return removed;
}
