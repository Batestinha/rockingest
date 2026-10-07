import { z } from "zod";

const UuidSchema = z.string().uuid();
const StableIdentifierSchema = z
  .string()
  .min(1)
  .max(255)
  .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]*$/u);
const VisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);

/**
 * RockDB-owned, versioned write boundary. These route/source values are stable
 * wire identifiers and deliberately do not follow repository branding.
 * Owner pin: RockDB 373d06bc8606bf78a14d73565f13ba1c7a91fd57,
 * packages/contracts/src/catalog.ts (CatalogProposalEnvelopeV1Schema).
 */
export const ROCKDB_CATALOG_PROPOSALS_V1_PATH = "/v1/catalog/proposals" as const;
export const ROCKDB_CATALOG_PROPOSAL_CONTRACT =
  "topomare.rockdb.catalog-proposal-envelope.v1" as const;

const CatalogReferenceSchema = z.object({
  kind: z.literal("CATALOG"),
  catalogEntityId: UuidSchema
}).strict();

export const PlaceChangeSchema = z.object({
  entityKind: z.literal("PLACE"),
  localRef: StableIdentifierSchema,
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: z.number().int().positive().optional(),
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "BOULDER"]),
  parent: CatalogReferenceSchema.optional(),
  name: z.string().trim().min(1).max(240),
  aliases: z.array(z.string().trim().min(1).max(240)).max(50),
  visibility: VisibilitySchema
}).strict().superRefine((change, context) => {
  if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "targetCatalogEntityId and baseCatalogVersion must be supplied together"
    });
  }
  if (new Set(change.aliases).size !== change.aliases.length) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["aliases"],
      message: "place aliases must be unique"
    });
  }
});

export const ProblemChangeSchema = z.object({
  entityKind: z.literal("PROBLEM"),
  localRef: StableIdentifierSchema,
  targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: z.number().int().positive().optional(),
  boulder: CatalogReferenceSchema,
  name: z.string().trim().min(1).max(240),
  gradeSystem: z.string().trim().min(1).max(50).optional(),
  gradeValue: z.string().trim().min(1).max(50).optional(),
  description: z.string().trim().max(10_000).optional(),
  visibility: VisibilitySchema
}).strict().superRefine((change, context) => {
  if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "targetCatalogEntityId and baseCatalogVersion must be supplied together"
    });
  }
});

/** Rockingest's intentionally narrow producer projection of RockDB V1. */
export const ClimbingIngestCatalogEnvelopeSchema = z.object({
  schemaVersion: z.literal(1),
  sourceSystem: z.literal("CLIMBING_INGEST"),
  sourceRecordId: StableIdentifierSchema,
  sourceVersion: StableIdentifierSchema,
  idempotencyKey: StableIdentifierSchema,
  submittedByUserId: UuidSchema,
  changes: z.array(z.union([PlaceChangeSchema, ProblemChangeSchema])).length(1),
  provenance: z.array(z.object({
    kind: z.literal("SOURCE_DOCUMENT"),
    reference: StableIdentifierSchema,
    citation: z.string().trim().min(1).max(2_000),
    observedAt: z.string().datetime({ offset: true })
  }).strict()).min(1).max(100)
}).strict().superRefine((envelope, context) => {
  const provenance = new Set<string>();
  envelope.provenance.forEach((entry, index) => {
    const identity = `${entry.kind}:${entry.reference}`;
    if (provenance.has(identity)) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["provenance", index],
        message: "proposal provenance entries must be unique"
      });
    }
    provenance.add(identity);
  });
});

export type ClimbingIngestCatalogEnvelope = z.infer<typeof ClimbingIngestCatalogEnvelopeSchema>;
