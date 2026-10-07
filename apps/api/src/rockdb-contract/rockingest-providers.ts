import { z } from "zod";
import { CatalogMediaCopyReceiptV1Schema, CatalogMediaCopyRequestV1Schema } from "./catalog.js";
import { IsoDateTimeSchema, NonEmptyIdentifierSchema, Sha256Schema, UuidSchema } from "./common.js";
import { CatalogRockingestRasterCopySourceSchema, CatalogSourceReviewV2Schema } from "./source-evidence-v2.js";

export const ROCKINGEST_CATALOG_EVIDENCE_CONTRACT = "topomare.rockingest.catalog-evidence.v1" as const;
export const ROCKINGEST_CATALOG_SOURCE_CONTRACT = "topomare.rockingest.catalog-source.v1" as const;

export const RockingestCatalogEvidenceRequestV1Schema = z.object({
  schemaVersion: z.literal(1), contract: z.literal(ROCKINGEST_CATALOG_EVIDENCE_CONTRACT),
  requestId: UuidSchema, proposalId: UuidSchema, proposalPayloadSha256: Sha256Schema,
  sourceRecordId: NonEmptyIdentifierSchema, sourceVersion: NonEmptyIdentifierSchema,
  localRef: NonEmptyIdentifierSchema,
}).strict();
export type RockingestCatalogEvidenceRequestV1 = z.infer<typeof RockingestCatalogEvidenceRequestV1Schema>;

export const RockingestCatalogEvidenceResponseV1Schema = z.object({
  schemaVersion: z.literal(1), contract: z.literal(ROCKINGEST_CATALOG_EVIDENCE_CONTRACT),
  requestId: UuidSchema, proposalId: UuidSchema, proposalPayloadSha256: Sha256Schema,
  sourceRecordId: NonEmptyIdentifierSchema, sourceVersion: NonEmptyIdentifierSchema,
  localRef: NonEmptyIdentifierSchema, snapshotId: UuidSchema,
  sealedEvidenceSha256: Sha256Schema, review: CatalogSourceReviewV2Schema,
  rasterSource: CatalogRockingestRasterCopySourceSchema.optional(),
  generatedAt: IsoDateTimeSchema, expiresAt: IsoDateTimeSchema, evidenceSha256: Sha256Schema,
}).strict().superRefine((value, context) => {
  if (Date.parse(value.expiresAt) <= Date.parse(value.generatedAt) ||
      Date.parse(value.expiresAt) - Date.parse(value.generatedAt) > 300_000) {
    context.addIssue({ code: "custom", message: "Rockingest evidence must have a bounded, positive lifetime" });
  }
  const source = value.rasterSource;
  if (value.localRef !== `subject:${value.review.subjectId}` || (source && (
      source.snapshotId !== value.snapshotId || source.subjectId !== value.review.subjectId ||
      source.interpretationStampId !== value.review.finalStampId ||
      source.sealedEvidenceSha256 !== value.sealedEvidenceSha256 ||
      source.proposalPayloadSha256 !== value.proposalPayloadSha256 ||
      source.objectKey !== `source-assets/${source.assetId}/${source.sha256}`))) {
    context.addIssue({ code: "custom", message: "Rockingest provider evidence must bind its exact sealed subject and source" });
  }
});
export type RockingestCatalogEvidenceResponseV1 = z.infer<typeof RockingestCatalogEvidenceResponseV1Schema>;

export const RockingestCatalogSourceRequestV1Schema = z.object({
  schemaVersion: z.literal(1), contract: z.literal(ROCKINGEST_CATALOG_SOURCE_CONTRACT),
  copyRequest: CatalogMediaCopyRequestV1Schema,
}).strict().refine(value => value.copyRequest.source.kind === "ROCKINGEST_RASTER", {
  message: "Rockingest provider serves only Rockingest source rasters",
});
export const RockingestCatalogSourceReceiptV1Schema = z.object({
  schemaVersion: z.literal(1), contract: z.literal(ROCKINGEST_CATALOG_SOURCE_CONTRACT),
  requestId: UuidSchema, copyRequestSha256: Sha256Schema,
  snapshotId: UuidSchema, subjectId: UuidSchema, assetId: UuidSchema,
  assetStampId: UuidSchema, interpretationStampId: UuidSchema,
  proposalId: UuidSchema, proposalPayloadSha256: Sha256Schema, sealedEvidenceSha256: Sha256Schema,
  sourceObjectKey: z.string().min(1).max(255), sha256: Sha256Schema,
  byteSize: z.number().int().positive().max(67_108_864),
  mimeType: z.enum(["image/png", "image/jpeg", "image/webp"]),
  width: z.number().int().positive().max(100_000), height: z.number().int().positive().max(100_000),
  canonicalPixelSha256: Sha256Schema, pixelDecoderSha256: Sha256Schema,
  servedAt: IsoDateTimeSchema, receiptSha256: Sha256Schema,
}).strict();
export type RockingestCatalogSourceReceiptV1 = z.infer<typeof RockingestCatalogSourceReceiptV1Schema>;

/** The media checkpoint records a machine identity; it never invents a human actor. */
export const CatalogRockingestMediaCheckpointV1Schema = z.object({
  schemaVersion: z.literal(1), contract: z.literal("topomare.rockdb.source-media-checkpoint.v1"),
  checkpointId: UuidSchema, proposalId: UuidSchema, localRef: NonEmptyIdentifierSchema,
  assetId: UuidSchema, sourceEvidenceSha256: Sha256Schema,
  copyReceipt: CatalogMediaCopyReceiptV1Schema,
  copiedByService: z.literal("rockdb-media"), copiedAt: IsoDateTimeSchema,
  checkpointSha256: Sha256Schema,
}).strict();
export type CatalogRockingestMediaCheckpointV1 = z.infer<typeof CatalogRockingestMediaCheckpointV1Schema>;
