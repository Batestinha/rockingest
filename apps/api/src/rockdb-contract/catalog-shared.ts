import { z } from "zod";
import { IsoDateTimeSchema, NonEmptyIdentifierSchema } from "./common.js";

export const CatalogProposalSourceSchema = z.enum(["CLIMBING_INGEST", "ROCKDEV"]);
export type CatalogProposalSource = z.infer<typeof CatalogProposalSourceSchema>;
export const CatalogProposalStateSchema = z.enum([
  "SUBMITTED", "IN_REVIEW", "CHANGES_REQUESTED", "ACCEPTED", "REJECTED", "WITHDRAWN",
]);
export type CatalogProposalState = z.infer<typeof CatalogProposalStateSchema>;
export const CatalogVisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);
export const MAX_CATALOG_PROPOSAL_CHANGES = 80;
export const MAX_CATALOG_PROPOSAL_PROVENANCE = 100;
export const MAX_CATALOG_TOPOS_PER_PROPOSAL = 4;
export const MAX_CATALOG_TOPO_LINES = 250;
export const CatalogProvenanceSchema = z.object({
  kind: z.enum(["SOURCE_DOCUMENT", "FIELD_OBSERVATION", "DRAWING_EXPORT"]),
  reference: NonEmptyIdentifierSchema,
  citation: z.string().trim().min(1).max(2_000).optional(),
  observedAt: IsoDateTimeSchema.optional(),
}).strict();
