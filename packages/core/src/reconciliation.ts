import { z } from "zod";
import { CandidateEntityTypeSchema } from "./schemas.js";

const Id = z.string().uuid();
const Text = z.string().trim().min(1).max(4000);
export const ReconciliationEntityTypeSchema = z.enum([
  ...CandidateEntityTypeSchema.options, "access", "hazard", "topo_evidence", "access_map_feature",
  "guidebook_attribute", "rating", "chart_observation"
]);
export const IdentityContextSchema = z.object({
  hierarchy: z.array(z.object({ kind: Text, name: Text }).strict()).max(12),
  hierarchyCertain: z.boolean(),
  section: Text.optional(),
  subsection: Text.optional(),
  sourceLabel: Text.optional(),
  listPosition: z.number().int().nonnegative().optional(),
  previousName: Text.optional(),
  nextName: Text.optional(),
  routeType: Text.optional(),
  topic: Text.optional(),
  safetyText: Text.optional(),
  citationIds: z.array(Text).max(100)
}).strict();
export type IdentityContext = z.infer<typeof IdentityContextSchema>;

export const ConfirmedEditionDateSchema = z.object({
  precision: z.enum(["year", "month", "day"]),
  value: z.string().regex(/^\d{4}(?:-\d{2}(?:-\d{2})?)?$/)
}).strict().superRefine((date, ctx) => {
  const parts = date.value.split("-").map(Number);
  const count = { year: 1, month: 2, day: 3 }[date.precision];
  const [year = 0, month = 1, day = 1] = parts;
  const actual = new Date(Date.UTC(year, month - 1, day));
  if (parts.length !== count || year < 1000 || year > 9999 || month < 1 || month > 12 ||
      day < 1 || actual.getUTCFullYear() !== year || actual.getUTCMonth() !== month - 1 || actual.getUTCDate() !== day) {
    ctx.addIssue({ code: z.ZodIssueCode.custom, message: "Invalid date or date precision" });
  }
});
export type ConfirmedEditionDate = z.infer<typeof ConfirmedEditionDateSchema>;

export const SourceWorkCreateSchema = z.object({
  requestId: Id,
  title: Text,
  publisher: Text.optional(),
  authors: z.array(Text).max(50).default([])
}).strict();
export const EditionAssertionSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().nonnegative(),
  sourceWorkId: Id,
  editionLabel: Text,
  date: ConfirmedEditionDateSchema.nullable(),
  relationship: z.object({
    sourceDocumentId: Id,
    kind: z.enum(["new_edition_of", "reprint_of", "translation_of", "same_edition_as"])
  }).strict().optional(),
  reason: Text,
  citationIds: z.array(Text).min(1).max(100)
}).strict();
export const PriorityPolicySchema = z.object({
  requestId: Id,
  expectedVersion: z.number().int().nonnegative(),
  policyId: Id,
  active: z.boolean(),
  locationPath: z.array(Text).max(12).default([]),
  entityType: ReconciliationEntityTypeSchema.nullable().default(null),
  field: z.string().trim().min(1).max(100).nullable().default(null),
  sourceWorkIds: z.array(Id).min(1).max(100),
  reason: Text
}).strict().superRefine((policy, ctx) => {
  if (new Set(policy.sourceWorkIds).size !== policy.sourceWorkIds.length) {
    ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["sourceWorkIds"], message: "Priority works must be unique" });
  }
});
export type PriorityPolicy = z.infer<typeof PriorityPolicySchema>;

export const ClusterCreateSchema = z.object({
  requestId: Id,
  candidateIds: z.array(Id).min(1).max(500),
  reason: Text,
  confirmAmbiguousIdentity: z.boolean().default(false)
}).strict();
export const ClusterMutationSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().positive(),
  reason: Text
}).strict();
export const ClusterMergeSchema = z.object({
  requestId: Id,
  clusters: z.array(z.object({ clusterId: Id, expectedRevision: z.number().int().positive() }).strict()).min(2).max(20),
  reason: Text,
  citationIds: z.array(Text).min(1).max(100),
  confirmSubmittedHistory: z.boolean().default(false)
}).strict();
export const ClusterSplitSchema = ClusterMutationSchema.extend({
  groups: z.array(z.array(Id).min(1).max(500)).min(2).max(20),
  survivorGroupIndex: z.number().int().nonnegative().optional(),
  citationIds: z.array(Text).min(1).max(100),
  confirmSubmittedHistory: z.boolean().default(false)
}).strict();
export const FieldOverrideSchema = ClusterMutationSchema.extend({
  changes: z.array(z.object({
    field: z.string().trim().min(1).max(100),
    value: z.unknown().refine((value) => value !== undefined, "A value is required"),
    citationIds: z.array(Text).min(1).max(100)
  }).strict()).min(1).max(100),
  safetyAcknowledged: z.boolean().default(false)
}).strict();

export const FieldObservationSchema = z.object({
  id: Id,
  candidateId: Id,
  sourceDocumentId: Id,
  sourceWorkId: Id.nullable(),
  editionAssertionId: Id.nullable(),
  confirmedDate: ConfirmedEditionDateSchema.nullable(),
  field: z.string().min(1).max(100),
  value: z.unknown(),
  normalizedValue: z.unknown().optional(),
  mode: z.enum(["scalar", "set"]),
  citationIds: z.array(Text).min(1).max(100),
  origin: z.string().min(1).max(100),
  sourceContext: z.record(z.unknown()).default({})
}).strict();
export type FieldObservation = z.infer<typeof FieldObservationSchema>;
export const FieldResolutionSchema = z.object({
  field: z.string(),
  status: z.enum(["resolved", "unresolved"]),
  value: z.unknown().optional(),
  basis: z.enum(["shared_value", "complementary", "latest_confirmed_edition", "configured_priority", "human_override", "unresolved"]),
  alternatives: z.array(FieldObservationSchema),
  selectedObservationIds: z.array(Id),
  citationIds: z.array(Text),
  reason: z.string().optional(),
  policyVersionIds: z.array(Id).default([])
}).strict();
export type FieldResolution = z.infer<typeof FieldResolutionSchema>;

export const ClusterPayloadSchema = z.object({
  schemaVersion: z.literal("rockingest-reconciliation.v1"),
  entityType: ReconciliationEntityTypeSchema,
  state: z.enum(["active", "merged"]),
  mergedIntoClusterId: Id.optional(),
  memberCandidateIds: z.array(Id).max(500),
  sourceDocumentIds: z.array(Id).max(500),
  hierarchy: z.array(z.object({ kind: Text, name: Text }).strict()).max(12),
  identityReviewRequired: z.boolean(),
  resolutions: z.array(FieldResolutionSchema).max(100),
  selectedValues: z.record(z.unknown()),
  sourceCount: z.number().int().nonnegative(),
  safetySensitive: z.boolean(),
  lineage: z.array(z.object({ relation: z.enum(["merged_from", "split_from"]), clusterId: Id }).strict()).max(500)
}).strict();
export type ClusterPayload = z.infer<typeof ClusterPayloadSchema>;

export const MatchBatchSchema = z.object({
  requestId: Id,
  sourceDocumentIds: z.array(Id).min(2).max(20),
  applyUniqueMatches: z.boolean().default(false)
}).strict();
export const CandidateIdentityUpdateSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().nonnegative(),
  identity: IdentityContextSchema,
  reason: Text
}).strict();

export const MatchDecisionReviewSchema = z.object({
  requestId: Id,
  expectedIdentitySha256: z.string().regex(/^[a-f0-9]{64}$/),
  decision: z.enum(["same", "distinct"]),
  reason: Text,
  citationIds: z.array(Text).min(1).max(100),
  clusters: z.array(z.object({ clusterId: Id, expectedRevision: z.number().int().positive() }).strict()).max(2).default([])
}).strict();
