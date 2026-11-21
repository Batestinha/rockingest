import { z } from "zod";

/** Decimal 10 GB, shared by capture, browser preflight and persisted sessions. */
export const MAX_SOURCE_UPLOAD_BYTES = 10_000_000_000;
export const SOURCE_UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024;
export const UPLOAD_MEDIA_TYPES = ["application/pdf", "image/png", "image/jpeg", "image/webp", "image/tiff", "image/bmp", "application/zip", "application/x-7z-compressed", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"] as const;
const Sha256 = z.string().regex(/^[a-f0-9]{64}$/u);

// Ordered per-chunk commitments allow bounded WebCrypto hashing without ever
// holding a complete guidebook in browser memory. Completion also calculates the
// canonical SHA-256 over all bytes on the server.
export const SourceUploadManifestSchema = z.object({
  fileName: z.string().min(1).max(255).refine((value) => !/[\x00-\x1f\x7f]/u.test(value)),
  mediaType: z.enum(UPLOAD_MEDIA_TYPES),
  sizeBytes: z.number().int().positive().max(MAX_SOURCE_UPLOAD_BYTES),
  chunkSizeBytes: z.literal(SOURCE_UPLOAD_CHUNK_BYTES),
  chunkSha256s: z.array(Sha256).min(1).max(Math.ceil(MAX_SOURCE_UPLOAD_BYTES / SOURCE_UPLOAD_CHUNK_BYTES)),
  expectedSha256: Sha256.optional()
}).strict().superRefine((value, context) => {
  if (value.chunkSha256s.length !== Math.ceil(value.sizeBytes / value.chunkSizeBytes)) {
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["chunkSha256s"], message: "One digest is required for every ordered chunk." });
  }
});
export type SourceUploadManifest = z.infer<typeof SourceUploadManifestSchema>;

export const CreateSourceUploadSchema = z.object({
  requestId: z.string().uuid(),
  manifest: SourceUploadManifestSchema,
  batchId: z.string().uuid().optional(),
  contentHint: z.enum(["auto", "guidebook", "topo", "general"]).default("auto")
}).strict();

export const SourceUploadStatusSchema = z.object({
  uploadId: z.string().uuid(),
  requestId: z.string().uuid(),
  manifestSha256: Sha256,
  sizeBytes: z.number().int().positive().max(MAX_SOURCE_UPLOAD_BYTES),
  chunkSizeBytes: z.literal(SOURCE_UPLOAD_CHUNK_BYTES),
  committedBytes: z.number().int().nonnegative().max(MAX_SOURCE_UPLOAD_BYTES),
  status: z.enum(["active", "completed", "cancelled", "expired"]),
  expiresAt: z.string().datetime({ offset: true })
}).strict();
export type SourceUploadStatus = z.infer<typeof SourceUploadStatusSchema>;

export function canonicalUploadManifest(manifest: SourceUploadManifest): string {
  return JSON.stringify({
    fileName: manifest.fileName,
    mediaType: manifest.mediaType,
    sizeBytes: manifest.sizeBytes,
    chunkSizeBytes: manifest.chunkSizeBytes,
    chunkSha256s: manifest.chunkSha256s,
    ...(manifest.expectedSha256 ? { expectedSha256: manifest.expectedSha256 } : {})
  });
}
