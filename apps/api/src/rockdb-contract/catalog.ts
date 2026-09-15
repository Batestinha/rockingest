import { z } from "zod";
import { CatalogRockingestRasterCopySourceSchema, CatalogSourceTopoChangeV2Schema,
  CatalogPlaceContextChangeV2Schema } from "./source-evidence-v2.js";
import { CatalogAccessFeatureChangeV2Schema, CatalogAccessMapChangeV2Schema } from "./source-geography-v2.js";
import { CatalogProposalSourceSchema, CatalogProposalStateSchema, CatalogVisibilitySchema, CatalogProvenanceSchema,
  MAX_CATALOG_PROPOSAL_CHANGES, MAX_CATALOG_PROPOSAL_PROVENANCE, MAX_CATALOG_TOPOS_PER_PROPOSAL,
  MAX_CATALOG_TOPO_LINES } from "./catalog-shared.js";
import { CatalogPlaceKindV2Schema, CatalogProposalEnvelopeV2Schema, CatalogRouteTypeSchema } from "./catalog-v2.js";
export * from "./catalog-shared.js";
import {
  GeoJsonPointSchema,
  IsoDateTimeSchema,
  NonEmptyIdentifierSchema,
  Sha256Schema,
  UuidSchema,
} from "./common.js";

// This place-kind schema belongs to retained V1 proposal evidence.
export const CatalogPlaceKindSchema = z.enum([
  "REGION",
  "AREA",
  "CRAG",
  "SECTOR",
  "BOULDER",
]);
export const CatalogReadEntityKindSchema = z.enum(["PLACE", "PROBLEM", "ROUTE", "PITCH", "TOPO", "ACCESS_FEATURE", "ACCESS_MAP", "PLACE_CONTEXT"]);

const CatalogEntityReferenceSchema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("SOURCE"), localRef: NonEmptyIdentifierSchema }).strict(),
  z.object({ kind: z.literal("CATALOG"), catalogEntityId: UuidSchema }).strict(),
]);

const PlaceChangeSchema = z
  .object({
    entityKind: z.literal("PLACE"),
    localRef: NonEmptyIdentifierSchema,
    targetCatalogEntityId: UuidSchema.optional(),
    baseCatalogVersion: z.number().int().positive().optional(),
    placeKind: CatalogPlaceKindSchema,
    parent: CatalogEntityReferenceSchema.optional(),
    name: z.string().trim().min(1).max(240),
    aliases: z.array(z.string().trim().min(1).max(240)).max(50).default([]),
    location: GeoJsonPointSchema.optional(),
    visibility: CatalogVisibilitySchema,
  })
  .strict()
  .superRefine((change, context) => {
    if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        message: "targetCatalogEntityId and baseCatalogVersion must be supplied together",
      });
    }
    if (new Set(change.aliases).size !== change.aliases.length) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["aliases"],
        message: "place aliases must be unique",
      });
    }
  });

const ProblemChangeSchema = z
  .object({
    entityKind: z.literal("PROBLEM"),
    localRef: NonEmptyIdentifierSchema,
    targetCatalogEntityId: UuidSchema.optional(),
    baseCatalogVersion: z.number().int().positive().optional(),
    boulder: CatalogEntityReferenceSchema,
    name: z.string().trim().min(1).max(240),
    gradeSystem: z.string().trim().min(1).max(50).optional(),
    gradeValue: z.string().trim().min(1).max(50).optional(),
    description: z.string().trim().max(10_000).optional(),
    visibility: CatalogVisibilitySchema,
  })
  .strict()
  .superRefine((change, context) => {
    if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        message: "targetCatalogEntityId and baseCatalogVersion must be supplied together",
      });
    }
  });

const TopoChangeSchema = z
  .object({
    entityKind: z.literal("TOPO"),
    localRef: NonEmptyIdentifierSchema,
    targetCatalogEntityId: UuidSchema.optional(),
    baseCatalogVersion: z.number().int().positive().optional(),
    photoBlobSha256: Sha256Schema,
    backgroundPixelSha256: Sha256Schema,
    exportBundleSha256: Sha256Schema,
    drawingDocumentId: UuidSchema,
    drawingExportBundleId: UuidSchema,
    visibility: CatalogVisibilitySchema,
    lines: z
      .array(
        z
          .object({
            problem: CatalogEntityReferenceSchema,
            layerId: NonEmptyIdentifierSchema,
            label: z.string().trim().min(1).max(120),
          })
          .strict(),
      )
      .min(1)
      .max(MAX_CATALOG_TOPO_LINES),
  })
  .strict()
  .superRefine((change, context) => {
    if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        message: "targetCatalogEntityId and baseCatalogVersion must be supplied together",
      });
    }
    const layerIds = new Set<string>();
    const problemReferences = new Set<string>();
    change.lines.forEach((line, index) => {
      const problemReference = line.problem.kind === "SOURCE"
        ? `SOURCE:${line.problem.localRef}`
        : `CATALOG:${line.problem.catalogEntityId.toLowerCase()}`;
      if (layerIds.has(line.layerId)) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["lines", index, "layerId"],
          message: "topo line layerId values must be unique",
        });
      }
      if (problemReferences.has(problemReference)) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["lines", index, "problem"],
          message: "a topo may reference each problem only once",
        });
      }
      layerIds.add(line.layerId);
      problemReferences.add(problemReference);
    });
  });

export const CatalogProposalChangeSchema = z.union([
  PlaceChangeSchema,
  ProblemChangeSchema,
  TopoChangeSchema,
]);

export const CatalogProposalEnvelopeV1Schema = z
  .object({
    schemaVersion: z.literal(1),
    sourceSystem: CatalogProposalSourceSchema,
    sourceRecordId: NonEmptyIdentifierSchema,
    sourceVersion: NonEmptyIdentifierSchema,
    idempotencyKey: NonEmptyIdentifierSchema,
    submittedByUserId: UuidSchema,
    changes: z.array(CatalogProposalChangeSchema).min(1).max(MAX_CATALOG_PROPOSAL_CHANGES),
    provenance: z.array(CatalogProvenanceSchema).min(1).max(MAX_CATALOG_PROPOSAL_PROVENANCE),
  })
  .strict()
  .superRefine((envelope, context) => {
    const changesByRef = new Map<string, (typeof envelope.changes)[number]>();
    const targetIds = new Set<string>();
    if (
      envelope.changes.filter((change) => change.entityKind === "TOPO").length >
      MAX_CATALOG_TOPOS_PER_PROPOSAL
    ) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["changes"],
        message: `a proposal may contain at most ${MAX_CATALOG_TOPOS_PER_PROPOSAL} topos`,
      });
    }
    envelope.changes.forEach((change, index) => {
      if (changesByRef.has(change.localRef)) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["changes", index, "localRef"],
          message: "proposal change localRef values must be unique",
        });
      }
      changesByRef.set(change.localRef, change);
      if (change.targetCatalogEntityId) {
        const targetId = change.targetCatalogEntityId.toLowerCase();
        if (targetIds.has(targetId)) {
          context.addIssue({
            code: z.ZodIssueCode.custom,
            path: ["changes", index, "targetCatalogEntityId"],
            message: "one proposal cannot target a catalog entity more than once",
          });
        }
        targetIds.add(targetId);
      }
    });
    envelope.changes.forEach((change, index) => {
      const references = change.entityKind === "PLACE"
        ? change.parent ? [{ reference: change.parent, expectedKind: "PLACE" as const }] : []
        : change.entityKind === "PROBLEM"
          ? [{ reference: change.boulder, expectedKind: "PLACE" as const }]
          : change.lines.map((line) => ({ reference: line.problem, expectedKind: "PROBLEM" as const }));
      references.forEach(({ reference, expectedKind }, referenceIndex) => {
        if (reference.kind !== "SOURCE") return;
        const target = changesByRef.get(reference.localRef);
        if (
          !target ||
          target.entityKind !== expectedKind ||
          (change.entityKind === "PROBLEM" &&
            target.entityKind === "PLACE" &&
            target.placeKind !== "BOULDER") ||
          target.localRef === change.localRef
        ) {
          context.addIssue({
            code: z.ZodIssueCode.custom,
            path: ["changes", index, "sourceReference", referenceIndex],
            message: `source reference must resolve to another proposed ${expectedKind.toLowerCase()}`,
          });
        }
      });
    });
    const provenance = new Set<string>();
    envelope.provenance.forEach((entry, index) => {
      const identity = `${entry.kind}:${entry.reference}`;
      if (provenance.has(identity)) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["provenance", index],
          message: "proposal provenance entries must be unique",
        });
      }
      provenance.add(identity);
    });
  });
export type CatalogProposalEnvelopeV1 = z.infer<typeof CatalogProposalEnvelopeV1Schema>;

export const CatalogClimbingIngestIntakeV1Schema = CatalogProposalEnvelopeV1Schema.superRefine((value, context) => {
  const change = value.changes[0];
  if (value.sourceSystem !== "CLIMBING_INGEST" || value.changes.length !== 1 ||
      !change || !["PLACE", "PROBLEM"].includes(change.entityKind) ||
      (change.entityKind === "PLACE" && change.parent?.kind === "SOURCE") ||
      (change.entityKind === "PROBLEM" && change.boulder.kind === "SOURCE")) {
    context.addIssue({ code: "custom", message: "V1 intake supports one Rockingest place/problem with explicit Catalog references" });
  }
});

// Only retained-history readers accept this union. Every writer uses V2.
export const CatalogStoredProposalEnvelopeSchema = z.union([CatalogProposalEnvelopeV2Schema, CatalogProposalEnvelopeV1Schema]);
export type CatalogStoredProposalEnvelope = z.infer<typeof CatalogStoredProposalEnvelopeSchema>;

const RightsStatementSchema = z.string().trim().min(1).max(2_000);
const CatalogObjectKeySchema = z
  .string()
  .regex(/^catalog\/sha256\/[a-f0-9]{2}\/[a-f0-9]{64}$/u);
const SourceCasObjectKeySchema = z
  .string()
  .regex(/^sha256\/[a-f0-9]{2}\/[a-f0-9]{64}$/u);
const SourceObjectKeySchema = z
  .string()
  .min(1)
  .max(1_000)
  .regex(/^[A-Za-z0-9][A-Za-z0-9._/-]*$/u)
  .refine(
    (value) => value
      .split("/")
      .every((part) => part !== "" && part !== "." && part !== ".."),
    "source object key must be a normalized opaque key",
  );
const RasterDimensionSchema = z.number().int().positive().max(2_147_483_647);
const SafeByteSizeSchema = z.number().int().positive().max(Number.MAX_SAFE_INTEGER);

export const CatalogMediaAssetKindSchema = z.enum([
  "ROCKDEV_PHOTO",
  "DRAWPILE_TOPO_PNG",
  "ROCKINGEST_RASTER",
]);
export type CatalogMediaAssetKind = z.infer<typeof CatalogMediaAssetKindSchema>;

export const CatalogMediaCopyRequestIdSchema = z.string().regex(
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/u,
  "Catalog media copy request ID must be one canonical lowercase UUID v1-v8",
);

export const CatalogRockdevPhotoSourceLocatorSchema = z.discriminatedUnion("kind", [
  z
    .object({
      kind: z.literal("DIRECT_PROTECTED_UPLOAD"),
      uploadId: UuidSchema,
    })
    .strict(),
  z
    .object({
      kind: z.literal("MERGIN_IMPORT"),
      requestId: UuidSchema,
    })
    .strict(),
]);
export type CatalogRockdevPhotoSourceLocator = z.infer<
  typeof CatalogRockdevPhotoSourceLocatorSchema
>;

export const CatalogRockdevPhotoCopySourceSchema = z
        .object({
          kind: z.literal("ROCKDEV_PHOTO"),
          protectedPhotoId: UuidSchema,
          blobId: UuidSchema,
          sourceLocator: CatalogRockdevPhotoSourceLocatorSchema,
          objectKey: SourceObjectKeySchema,
          sha256: Sha256Schema,
          byteSize: SafeByteSizeSchema,
          mimeType: z.enum(["image/jpeg", "image/png", "image/webp"]),
          width: RasterDimensionSchema,
          height: RasterDimensionSchema,
          canonicalPixelSha256: Sha256Schema,
          pixelDecoderSha256: Sha256Schema,
        })
        .strict();
export type CatalogRockdevPhotoCopySource = z.infer<
  typeof CatalogRockdevPhotoCopySourceSchema
>;

export const CatalogDrawpileTopoCopySourceSchema = z
        .object({
          kind: z.literal("DRAWPILE_TOPO_PNG"),
          drawingDocumentId: UuidSchema,
          drawingExportBundleId: UuidSchema,
          exportArtifactId: UuidSchema,
          objectKey: SourceCasObjectKeySchema,
          sha256: Sha256Schema,
          byteSize: SafeByteSizeSchema,
          mimeType: z.literal("image/png"),
          exportBundleSha256: Sha256Schema,
          exportManifestSha256: Sha256Schema,
          lineMappingSha256: Sha256Schema,
        })
        .strict();
export type CatalogDrawpileTopoCopySource = z.infer<
  typeof CatalogDrawpileTopoCopySourceSchema
>;

export const CatalogMediaCopySourceSchema = z.discriminatedUnion("kind", [
      CatalogRockdevPhotoCopySourceSchema,
      CatalogDrawpileTopoCopySourceSchema,
      CatalogRockingestRasterCopySourceSchema,
    ]);
export type CatalogMediaCopySource = z.infer<typeof CatalogMediaCopySourceSchema>;

export const CatalogMediaCopyRequestV1Schema = z
  .object({
    schemaVersion: z.literal(1),
    requestId: CatalogMediaCopyRequestIdSchema,
    proposalId: UuidSchema,
    topoLocalRef: NonEmptyIdentifierSchema,
    source: CatalogMediaCopySourceSchema,
  })
  .strict()
  .superRefine((request, context) => {
    if (request.source.kind === "ROCKINGEST_RASTER" &&
        (request.source.objectKey !== `source-assets/${request.source.assetId}/${request.source.sha256}` ||
         request.source.width * request.source.height > 25_000_000 ||
         request.topoLocalRef !== `subject:${request.source.subjectId}`)) {
      context.addIssue({ code: "custom", path: ["source"], message: "Rockingest copy request must bind one exact source raster and subject" });
    }
    if (
      request.source.kind === "DRAWPILE_TOPO_PNG" &&
      request.source.objectKey !==
        `sha256/${request.source.sha256.slice(0, 2)}/${request.source.sha256}`
    ) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["source", "objectKey"],
        message: "Drawpile PNG source object key must be derived from its byte digest",
      });
    }
  });
export type CatalogMediaCopyRequestV1 = z.infer<typeof CatalogMediaCopyRequestV1Schema>;

export const CatalogMediaCopyReceiptV1Schema = z
  .object({
    schemaVersion: z.literal(1),
    requestId: CatalogMediaCopyRequestIdSchema,
    requestSha256: Sha256Schema,
    catalogObjectKey: CatalogObjectKeySchema,
    sha256: Sha256Schema,
    byteSize: SafeByteSizeSchema,
    mimeType: z.enum(["image/jpeg", "image/png", "image/webp"]),
    width: RasterDimensionSchema,
    height: RasterDimensionSchema,
    canonicalPixelSha256: Sha256Schema,
    pixelDecoderSha256: Sha256Schema,
    verifierId: NonEmptyIdentifierSchema,
    verifiedAt: IsoDateTimeSchema,
    receiptSha256: Sha256Schema,
  })
  .strict()
  .superRefine((receipt, context) => {
    const expectedObjectKey = `catalog/sha256/${receipt.sha256.slice(0, 2)}/${receipt.sha256}`;
    if (receipt.catalogObjectKey !== expectedObjectKey) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["catalogObjectKey"],
        message: "Catalog object key must be derived from the copied byte digest",
      });
    }
  });
export type CatalogMediaCopyReceiptV1 = z.infer<typeof CatalogMediaCopyReceiptV1Schema>;

export const CatalogRockdevMediaImportRequestV1Schema = z
  .object({
    schemaVersion: z.literal(1),
    idempotencyKey: NonEmptyIdentifierSchema,
    topos: z
      .array(
        z
          .object({
            localRef: NonEmptyIdentifierSchema,
            photoRightsStatement: RightsStatementSchema,
            exportRightsStatement: RightsStatementSchema,
          })
          .strict(),
      )
      .min(1)
      .max(MAX_CATALOG_TOPOS_PER_PROPOSAL),
  })
  .strict()
  .superRefine((request, context) => {
    const refs = new Set<string>();
    request.topos.forEach((topo, index) => {
      if (refs.has(topo.localRef)) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: ["topos", index, "localRef"],
          message: "each topo localRef must have exactly one rights declaration",
        });
      }
      refs.add(topo.localRef);
    });
  });
export type CatalogRockdevMediaImportRequestV1 = z.infer<
  typeof CatalogRockdevMediaImportRequestV1Schema
>;

export const CatalogRockdevTopoMediaCheckpointSchema = z
  .object({
    checkpointId: UuidSchema,
    localRef: NonEmptyIdentifierSchema,
    photoAssetId: UuidSchema,
    exportAssetId: UuidSchema,
    protectedPhotoId: UuidSchema,
    photoBlobSha256: Sha256Schema,
    backgroundPixelSha256: Sha256Schema,
    drawingDocumentId: UuidSchema,
    drawingExportBundleId: UuidSchema,
    exportBundleSha256: Sha256Schema,
    exportManifestSha256: Sha256Schema,
    exportArtifactSha256: Sha256Schema,
    lineMappingSha256: Sha256Schema,
    photoRightsStatement: RightsStatementSchema,
    exportRightsStatement: RightsStatementSchema,
  })
  .strict();
export type CatalogRockdevTopoMediaCheckpoint = z.infer<
  typeof CatalogRockdevTopoMediaCheckpointSchema
>;

export const CatalogRockdevMediaImportResultV1Schema = z
  .object({
    schemaVersion: z.literal(1),
    proposalId: UuidSchema,
    requestSha256: Sha256Schema,
    resultSha256: Sha256Schema,
    importedByUserId: UuidSchema,
    importedAt: IsoDateTimeSchema,
    created: z.boolean(),
    checkpoints: z
      .array(CatalogRockdevTopoMediaCheckpointSchema)
      .min(1)
      .max(MAX_CATALOG_TOPOS_PER_PROPOSAL),
  })
  .strict();
export type CatalogRockdevMediaImportResultV1 = z.infer<
  typeof CatalogRockdevMediaImportResultV1Schema
>;

export const CatalogPublicationEntityDecisionSchema = z.discriminatedUnion("action", [
  z.object({ localRef: NonEmptyIdentifierSchema, action: z.literal("CREATE") }).strict(),
  z
    .object({
      localRef: NonEmptyIdentifierSchema,
      action: z.enum(["UPDATE", "MERGE"]),
      targetEntityId: UuidSchema,
      expectedVersion: z.number().int().positive(),
    })
    .strict(),
]);

const CatalogPublicationBodyFields = {
  reason: z.string().trim().min(1).max(10_000),
  decisions: z.array(CatalogPublicationEntityDecisionSchema).min(1).max(1_000),
} as const;

function requireUniqueCatalogPublicationDecisionRefs(
  request: { decisions: Array<{ localRef: string }> },
  context: z.RefinementCtx,
): void {
  const localRefs = new Set<string>();
  request.decisions.forEach((decision, index) => {
    if (localRefs.has(decision.localRef)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["decisions", index, "localRef"],
        message: "each proposal localRef must have exactly one publication decision",
      });
    }
    localRefs.add(decision.localRef);
  });
}

export const CatalogPublicationBodySchema = z
  .object(CatalogPublicationBodyFields)
  .strict()
  .superRefine(requireUniqueCatalogPublicationDecisionRefs);
export type CatalogPublicationBody = z.infer<typeof CatalogPublicationBodySchema>;

export const CatalogPublicationRequestSchema = z
  .object({ proposalId: UuidSchema, ...CatalogPublicationBodyFields })
  .strict()
  .superRefine(requireUniqueCatalogPublicationDecisionRefs);
export type CatalogPublicationRequest = z.infer<typeof CatalogPublicationRequestSchema>;

export const CatalogPublicationResponseSchema = z
  .object({
    proposalId: UuidSchema,
    created: z.boolean(),
    entities: z
      .array(
        z
          .object({
            localRef: NonEmptyIdentifierSchema,
            entityId: UuidSchema,
            version: z.number().int().positive(),
          })
          .strict(),
      )
      .min(1)
      .max(1_000),
  })
  .strict();
export type CatalogPublicationResponse = z.infer<typeof CatalogPublicationResponseSchema>;

export const CatalogProposalReviewSortSchema = z.enum([
  "SUBMITTED",
  "UPDATED",
  "SOURCE",
  "STATE",
]);
export type CatalogProposalReviewSort = z.infer<typeof CatalogProposalReviewSortSchema>;

export const CatalogProposalChangeCountsSchema = z
  .object({
    total: z.number().int().positive().max(1_000),
    places: z.number().int().nonnegative().max(1_000),
    problems: z.number().int().nonnegative().max(1_000),
    routes: z.number().int().nonnegative().max(1_000),
    pitches: z.number().int().nonnegative().max(1_000),
    topos: z.number().int().nonnegative().max(1_000),
    accessFeatures: z.number().int().nonnegative().max(1_000).optional(),
    accessMaps: z.number().int().nonnegative().max(1_000).optional(),
    placeContexts: z.number().int().nonnegative().max(1_000).optional(),
  })
  .strict()
  .superRefine((counts, context) => {
    if (counts.places + counts.problems + counts.routes + counts.pitches + counts.topos +
        (counts.accessFeatures ?? 0) + (counts.accessMaps ?? 0) + (counts.placeContexts ?? 0) !== counts.total) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        message: "typed proposal change counts must equal the total",
      });
    }
  });
export type CatalogProposalChangeCounts = z.infer<typeof CatalogProposalChangeCountsSchema>;

export const CatalogProposalReviewSummarySchema = z
  .object({
    id: UuidSchema,
    sourceSystem: CatalogProposalSourceSchema,
    sourceRecordId: NonEmptyIdentifierSchema,
    sourceVersion: NonEmptyIdentifierSchema,
    state: CatalogProposalStateSchema,
    title: z.string().trim().min(1).max(240),
    payloadSha256: Sha256Schema,
    submittedBy: z
      .object({ userId: UuidSchema, displayName: z.string().trim().min(1).max(240) })
      .strict(),
    submittedAt: IsoDateTimeSchema,
    updatedAt: IsoDateTimeSchema,
    changes: CatalogProposalChangeCountsSchema,
    evidenceCount: z.number().int().positive().max(1_000),
  })
  .strict();
export type CatalogProposalReviewSummary = z.infer<typeof CatalogProposalReviewSummarySchema>;

export const CatalogProposalReviewPageSchema = z
  .object({
    proposals: z.array(CatalogProposalReviewSummarySchema),
    total: z.number().int().nonnegative(),
    limit: z.number().int().positive().max(100),
    offset: z.number().int().nonnegative(),
  })
  .strict();
export type CatalogProposalReviewPage = z.infer<typeof CatalogProposalReviewPageSchema>;

export const CatalogProposalDecisionKindSchema = z.enum([
  "CREATE",
  "UPDATE",
  "MERGE",
  "REQUEST_CHANGES",
  "REJECT",
]);

export const CatalogProposalReviewDecisionSchema = z
  .object({
    id: UuidSchema,
    decision: CatalogProposalDecisionKindSchema,
    decidedBy: z
      .object({ userId: UuidSchema, displayName: z.string().trim().min(1).max(240) })
      .strict(),
    reason: z.string().trim().min(1).max(10_000),
    decidedAt: IsoDateTimeSchema,
    localRef: NonEmptyIdentifierSchema.optional(),
    catalogEntityId: UuidSchema.optional(),
    catalogVersion: z.number().int().positive().optional(),
    requestSha256: Sha256Schema.optional(),
    idempotencyKey: NonEmptyIdentifierSchema.optional(),
  })
  .strict();
export type CatalogProposalReviewDecision = z.infer<
  typeof CatalogProposalReviewDecisionSchema
>;

export const CatalogProposalReferencedEntitySchema = z
  .object({
    id: UuidSchema,
    entityKind: CatalogReadEntityKindSchema,
    placeKind: CatalogPlaceKindV2Schema.optional(),
    routeType: CatalogRouteTypeSchema.optional(),
    pitchNumber: z.number().int().min(1).max(1_000).optional(),
    name: z.string().trim().min(1).max(240).optional(),
    visibility: CatalogVisibilitySchema,
    state: z.enum(["PUBLISHED", "RETIRED"]),
    currentVersion: z.number().int().positive(),
  })
  .strict();
export type CatalogProposalReferencedEntity = z.infer<
  typeof CatalogProposalReferencedEntitySchema
>;

export const CatalogProposalPublicationResultSchema = z
  .object({
    requestSha256: Sha256Schema,
    resultSha256: Sha256Schema,
    publishedBy: z
      .object({ userId: UuidSchema, displayName: z.string().trim().min(1).max(240) })
      .strict(),
    publishedAt: IsoDateTimeSchema,
    entities: z
      .array(
        z
          .object({
            localRef: NonEmptyIdentifierSchema,
            entityId: UuidSchema,
            version: z.number().int().positive(),
          })
          .strict(),
      )
      .min(1)
      .max(1_000),
  })
  .strict();
export type CatalogProposalPublicationResult = z.infer<
  typeof CatalogProposalPublicationResultSchema
>;

export const CatalogProposalReviewDetailSchema = z
  .object({
    proposal: CatalogProposalReviewSummarySchema,
    envelope: CatalogStoredProposalEnvelopeSchema,
    archivedContract: z.boolean(),
    activeIntake: z.literal("topomare.rockdb.catalog-proposal-envelope.v1").optional(),
    referencedCatalogEntities: z.array(CatalogProposalReferencedEntitySchema).max(3_000),
    decisions: z.array(CatalogProposalReviewDecisionSchema).max(2_000),
    mediaImport: CatalogRockdevMediaImportResultV1Schema.optional(),
    sourceMedia: z.object({ checkpointId: UuidSchema, assetId: UuidSchema,
      copiedByService: z.literal("rockdb-media"), copiedAt: IsoDateTimeSchema }).strict().optional(),
    publication: CatalogProposalPublicationResultSchema.optional(),
  })
  .strict()
  .refine((detail) => detail.envelope.schemaVersion === 1
    ? detail.archivedContract ? detail.activeIntake === undefined : detail.activeIntake !== undefined
    : !detail.archivedContract && detail.activeIntake === undefined, {
    path: ["archivedContract"],
    message: "historical proposal contracts are read-only",
  });
export type CatalogProposalReviewDetail = z.infer<typeof CatalogProposalReviewDetailSchema>;

export const CatalogProposalDispositionRequestSchema = z
  .object({
    decision: z.enum(["REQUEST_CHANGES", "REJECT"]),
    reason: z.string().trim().min(1).max(10_000),
    idempotencyKey: NonEmptyIdentifierSchema,
  })
  .strict();
export type CatalogProposalDispositionRequest = z.infer<
  typeof CatalogProposalDispositionRequestSchema
>;

export const CatalogProposalDispositionResponseSchema = z
  .object({
    proposalId: UuidSchema,
    state: z.enum(["CHANGES_REQUESTED", "REJECTED"]),
    decisionId: UuidSchema,
    requestSha256: Sha256Schema,
    created: z.boolean(),
  })
  .strict();
export type CatalogProposalDispositionResponse = z.infer<
  typeof CatalogProposalDispositionResponseSchema
>;

export const CatalogSearchSortSchema = z.enum(["RELEVANCE", "NAME", "KIND", "GRADE", "UPDATED"]);
export const CatalogSortDirectionSchema = z.enum(["ASC", "DESC"]);
export type CatalogReadEntityKind = z.infer<typeof CatalogReadEntityKindSchema>;
export type CatalogSearchSort = z.infer<typeof CatalogSearchSortSchema>;
export type CatalogSortDirection = z.infer<typeof CatalogSortDirectionSchema>;

export const CatalogBreadcrumbSchema = z
  .object({
    id: UuidSchema,
    entityKind: z.enum(["PLACE", "ROUTE"]),
    placeKind: CatalogPlaceKindV2Schema.optional(),
    name: z.string().min(1),
  })
  .strict()
  .refine((item) => (item.entityKind === "PLACE") === (item.placeKind !== undefined), {
    message: "breadcrumb fields must match the entity kind",
  });
export type CatalogBreadcrumb = z.infer<typeof CatalogBreadcrumbSchema>;

export const CatalogMediaPresentationAssetSchema = z
  .object({
    assetId: UuidSchema,
    objectKey: CatalogObjectKeySchema,
    sha256: Sha256Schema,
    mimeType: z.enum(["image/jpeg", "image/png", "image/webp"]),
    byteSize: SafeByteSizeSchema,
    width: RasterDimensionSchema,
    height: RasterDimensionSchema,
    canonicalPixelSha256: Sha256Schema,
    pixelDecoderSha256: Sha256Schema,
  })
  .strict();

export const CatalogTopoMediaPresentationSchema = z
  .object({
    checkpointId: UuidSchema,
    photo: CatalogMediaPresentationAssetSchema,
    export: CatalogMediaPresentationAssetSchema,
  })
  .strict();

export const CatalogSourcePresentationChangeV2Schema = z.union([CatalogSourceTopoChangeV2Schema,
  CatalogAccessFeatureChangeV2Schema, CatalogAccessMapChangeV2Schema, CatalogPlaceContextChangeV2Schema]);
export type CatalogSourcePresentationChangeV2 = z.infer<typeof CatalogSourcePresentationChangeV2Schema>;
export const CatalogSourcePresentationV2Schema = z.object({
  id: UuidSchema, version: z.number().int().positive(), publishedAt: IsoDateTimeSchema,
  change: CatalogSourcePresentationChangeV2Schema,
  media: CatalogMediaPresentationAssetSchema.optional(), checkpointId: UuidSchema.optional(),
}).strict().superRefine((value, context) => {
  const raster = "raster" in value.change ? value.change.raster : undefined;
  if (!!raster !== !!value.media || !!raster !== !!value.checkpointId) {
    context.addIssue({ code: "custom", message: "source raster presentations require verified Catalog-owned media" });
  }
  if (raster && value.media && ["sha256", "canonicalPixelSha256", "pixelDecoderSha256", "width", "height", "mimeType", "byteSize"]
    .some(key => raster[key as keyof typeof raster] !== value.media![key as keyof typeof value.media])) {
    context.addIssue({ code: "custom", message: "source presentation media must match stamped raster evidence" });
  }
});
export type CatalogSourcePresentationV2 = z.infer<typeof CatalogSourcePresentationV2Schema>;
export const CatalogSourcePresentationPageV2Schema = z.object({
  items: z.array(CatalogSourcePresentationV2Schema).max(100),
  total: z.number().int().nonnegative(), limit: z.number().int().min(1).max(100),
  offset: z.number().int().min(0).max(100_000),
}).strict();
export type CatalogSourcePresentationPageV2 = z.infer<typeof CatalogSourcePresentationPageV2Schema>;

export const CatalogSearchResultSchema = z
  .object({
    id: UuidSchema,
    entityKind: CatalogReadEntityKindSchema,
    placeKind: CatalogPlaceKindV2Schema.optional(),
    routeType: CatalogRouteTypeSchema.optional(),
    pitchNumber: z.number().int().min(1).max(1_000).optional(),
    lengthMetres: z.number().finite().positive().max(100_000).optional(),
    name: z.string().min(1),
    parentId: UuidSchema.optional(),
    ancestors: z.array(CatalogBreadcrumbSchema),
    gradeSystem: z.string().min(1).optional(),
    gradeValue: z.string().min(1).optional(),
    summary: z.string().min(1).optional(),
    topoMedia: CatalogTopoMediaPresentationSchema.optional(),
    sourceOrigin: z.literal("ROCKINGEST").optional(),
    sourceMedia: CatalogMediaPresentationAssetSchema.optional(),
    sourceUncertaintyMeters: z.number().finite().min(0).max(10).optional(),
    visibility: CatalogVisibilitySchema,
    version: z.number().int().positive(),
    updatedAt: IsoDateTimeSchema,
    rank: z.number().nonnegative(),
  })
  .strict()
  .superRefine((result, context) => {
    if ((result.entityKind === "PLACE") !== (result.placeKind !== undefined) ||
      (result.entityKind === "ROUTE") !== (result.routeType !== undefined) ||
      (result.entityKind === "PITCH") !== (result.pitchNumber !== undefined) ||
      (result.lengthMetres !== undefined && !["ROUTE", "PITCH"].includes(result.entityKind))) {
      context.addIssue({ code: "custom", message: "search result fields must match the Catalog entity kind" });
    }
    const sourceKind = ["TOPO", "ACCESS_MAP", "ACCESS_FEATURE", "PLACE_CONTEXT"].includes(result.entityKind);
    const sourceRaster = result.sourceOrigin === "ROCKINGEST" && ["TOPO", "ACCESS_MAP"].includes(result.entityKind);
    if ((result.sourceOrigin !== undefined && (!sourceKind || result.visibility !== "MEMBERS")) ||
      (["ACCESS_MAP", "ACCESS_FEATURE", "PLACE_CONTEXT"].includes(result.entityKind) && !result.sourceOrigin) ||
      sourceRaster !== (result.sourceMedia !== undefined) ||
      (result.sourceUncertaintyMeters !== undefined && result.entityKind !== "ACCESS_FEATURE")) {
      context.addIssue({ code: "custom", message: "source search fields must match member source presentations" });
    }
    if ((result.entityKind === "TOPO" && !sourceRaster) !== (result.topoMedia !== undefined)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["topoMedia"],
        message: "published topo search results require canonical media evidence",
      });
    }
  });
export type CatalogSearchResult = z.infer<typeof CatalogSearchResultSchema>;

export const CatalogSearchPageSchema = z
  .object({
    results: z.array(CatalogSearchResultSchema).max(100),
    total: z.number().int().nonnegative(),
    limit: z.number().int().min(1).max(100),
    offset: z.number().int().min(0).max(100_000),
  })
  .strict();
export type CatalogSearchPage = z.infer<typeof CatalogSearchPageSchema>;

export const CatalogTreeNodeSchema = z
  .object({
    id: UuidSchema,
    entityKind: CatalogReadEntityKindSchema,
    placeKind: CatalogPlaceKindV2Schema.optional(),
    routeType: CatalogRouteTypeSchema.optional(),
    pitchNumber: z.number().int().min(1).max(1_000).optional(),
    sourceOrigin: z.literal("ROCKINGEST").optional(),
    name: z.string().min(1),
    parentId: UuidSchema.optional(),
    gradeSystem: z.string().min(1).optional(),
    gradeValue: z.string().min(1).optional(),
    visibility: CatalogVisibilitySchema,
    version: z.number().int().positive(),
    updatedAt: IsoDateTimeSchema,
    childCount: z.number().int().nonnegative(),
  })
  .strict()
  .refine((node) =>
    (node.entityKind === "PLACE") === (node.placeKind !== undefined) &&
    (node.entityKind === "ROUTE") === (node.routeType !== undefined) &&
    (node.entityKind === "PITCH") === (node.pitchNumber !== undefined) &&
    (!node.sourceOrigin || (["TOPO", "ACCESS_MAP", "ACCESS_FEATURE", "PLACE_CONTEXT"].includes(node.entityKind) && node.visibility === "MEMBERS")) &&
    (!["ACCESS_MAP", "ACCESS_FEATURE", "PLACE_CONTEXT"].includes(node.entityKind) || node.sourceOrigin === "ROCKINGEST"), {
    message: "tree fields must match the entity kind",
  });
export type CatalogTreeNode = z.infer<typeof CatalogTreeNodeSchema>;

export const CatalogTreePageSchema = z.object({
  parentId: UuidSchema.nullable(),
  nodes: z.array(CatalogTreeNodeSchema).max(100),
  total: z.number().int().nonnegative(),
  limit: z.number().int().min(1).max(100),
  offset: z.number().int().min(0).max(100_000),
}).strict().refine((page) =>
  page.nodes.length <= page.limit &&
  page.nodes.every((node) => (node.parentId ?? null) === page.parentId) &&
  new Set(page.nodes.map((node) => node.id)).size === page.nodes.length, {
  message: "tree page must contain distinct children of the requested parent within its limit",
});
export type CatalogTreePage = z.infer<typeof CatalogTreePageSchema>;
