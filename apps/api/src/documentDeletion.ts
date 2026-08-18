import { unlink } from "node:fs/promises";
import path from "node:path";

export type DocumentDeletionMode = "original_only" | "document_and_ingestion_data";

export interface StoredFileDeletionFailure {
  path: string;
  message: string;
}

export interface StoredFileDeletionResult {
  deletedPaths: string[];
  missingPaths: string[];
  skippedUnsafePaths: string[];
  failedPaths: StoredFileDeletionFailure[];
}

export function documentOriginalDeletedAt(metadata: unknown): string | null {
  if (!metadata || typeof metadata !== "object" || Array.isArray(metadata)) {
    return null;
  }
  const value = (metadata as Record<string, unknown>).originalDeletedAt;
  return typeof value === "string" && value.trim() ? value : null;
}

export function documentOriginalAvailable(metadata: unknown): boolean {
  return !metadata
    || typeof metadata !== "object"
    || Array.isArray(metadata)
    || !Object.hasOwn(metadata, "originalDeletedAt");
}

export function uniqueStoragePaths(paths: readonly unknown[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const value of paths) {
    if (typeof value !== "string" || !value.trim()) {
      continue;
    }
    if (seen.has(value)) {
      continue;
    }
    seen.add(value);
    result.push(value);
  }
  return result;
}

export function isStoragePathInsideRoot(storageDir: string, storagePath: string): boolean {
  const relativePath = path.relative(storageDir, storagePath);
  return relativePath !== "" && !relativePath.startsWith("..") && !path.isAbsolute(relativePath);
}

export async function deleteStoredFiles(storageDir: string, paths: readonly string[]): Promise<StoredFileDeletionResult> {
  const result: StoredFileDeletionResult = {
    deletedPaths: [],
    missingPaths: [],
    skippedUnsafePaths: [],
    failedPaths: []
  };

  for (const storagePath of uniqueStoragePaths(paths)) {
    if (!isStoragePathInsideRoot(storageDir, storagePath)) {
      result.skippedUnsafePaths.push(storagePath);
      continue;
    }

    try {
      await unlink(storagePath);
      result.deletedPaths.push(storagePath);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ENOENT") {
        result.missingPaths.push(storagePath);
      } else {
        result.failedPaths.push({
          path: storagePath,
          message: error instanceof Error ? error.message : "Could not delete file"
        });
      }
    }
  }

  return result;
}
