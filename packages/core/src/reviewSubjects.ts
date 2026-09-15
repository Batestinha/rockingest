import { z } from "zod";

const Id = z.string().uuid();
export const ReviewSubjectKindSchema = z.enum([
  "candidate", "reconciliation", "topo_asset", "topo_mapping", "access_map", "geographic_feature", "legend", "place_observation"
]);
export type ReviewSubjectKind = z.infer<typeof ReviewSubjectKindSchema>;
export const ReviewDependencySchema = z.object({
  subjectId: Id,
  revision: z.number().int().positive(),
  stampId: Id.optional()
}).strict();
export type ReviewDependency = z.infer<typeof ReviewDependencySchema>;
export const SubjectRevisionInputSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().nonnegative(),
  payload: z.record(z.unknown()),
  dependencies: z.array(ReviewDependencySchema).max(500).default([]),
  sourceDocumentIds: z.array(Id).min(1).max(500),
  citationIds: z.array(z.string().min(1).max(4000)).min(1).max(5000),
  reason: z.string().trim().min(1).max(4000)
}).strict();
export const SubjectCreateSchema = SubjectRevisionInputSchema.omit({ expectedRevision: true }).extend({
  subjectKind: ReviewSubjectKindSchema
}).strict();
export const SubjectStampSchema = z.object({
  requestId: Id,
  expectedRevision: z.number().int().positive(),
  expectedDependencySha256: z.string().regex(/^[a-f0-9]{64}$/),
  decision: z.enum(["approve", "return"]),
  reason: z.string().trim().max(4000).default(""),
  citationIds: z.array(z.string().min(1).max(4000)).max(5000).default([]),
  safetyAcknowledged: z.boolean().default(false)
}).strict().superRefine((input, ctx) => {
  if (input.decision === "return" && !input.reason) {
    ctx.addIssue({ code: z.ZodIssueCode.custom, path: ["reason"], message: "Returning a subject requires a reason" });
  }
});
export type SubjectRevisionInput = z.infer<typeof SubjectRevisionInputSchema>;
export type SubjectStampInput = z.infer<typeof SubjectStampSchema>;
export interface ReviewSubjectStamp {
  id: string;
  reviewerId: string;
  revision: number;
  dependencySha256: string;
  decision: "approve" | "return";
  safetyAcknowledged: boolean;
  reason: string;
  citationIds: string[];
  createdAt: string;
}
export interface ReviewSubject {
  subjectId: string;
  subjectKind: ReviewSubjectKind;
  revision: number;
  payload: Record<string, unknown>;
  dependencies: ReviewDependency[];
  sourceDocumentIds: string[];
  citationIds: string[];
  dependencySha256: string;
  stale: boolean;
  staleReasons: string[];
  publicationIssues: string[];
  stamp: ReviewSubjectStamp | null;
  createdAt: string;
}
