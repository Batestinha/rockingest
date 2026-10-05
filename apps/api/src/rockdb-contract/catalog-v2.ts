import { z } from "zod";
import { GeoJsonPointSchema, NonEmptyIdentifierSchema, Sha256Schema, UuidSchema } from "./common.js";
import { CatalogProposalSourceSchema, CatalogProvenanceSchema, CatalogVisibilitySchema,
  MAX_CATALOG_PROPOSAL_CHANGES, MAX_CATALOG_PROPOSAL_PROVENANCE,
  MAX_CATALOG_TOPOS_PER_PROPOSAL, MAX_CATALOG_TOPO_LINES } from "./catalog-shared.js";
import { CatalogSourceTopoChangeV2Schema, CatalogPlaceContextChangeV2Schema } from "./source-evidence-v2.js";
import { CatalogAccessFeatureChangeV2Schema, CatalogAccessMapChangeV2Schema } from "./source-geography-v2.js";

export const CATALOG_PROPOSAL_V2_CONTRACT = "topomare.rockdb.catalog-proposal.v2" as const;
export const CatalogPlaceKindV2Schema = z.enum(["REGION", "AREA", "CRAG", "SECTOR", "WALL", "BOULDER"]);
export const CatalogRouteTypeSchema = z.enum(["SPORT", "MULTIPITCH"]);
const Version = z.number().int().positive().safe();
const Name = z.string().trim().min(1).max(240);
// A source can identify a climb by its printed number and place without giving
// it a name. Keep that absence in the proposal instead of inventing one.
const SourceClimbName = z.string().trim().max(240);
const Grade = { gradeSystem: z.string().trim().min(1).max(50).optional(),
  gradeValue: z.string().trim().min(1).max(50).optional() };
const CommonChange = { localRef: NonEmptyIdentifierSchema, targetCatalogEntityId: UuidSchema.optional(),
  baseCatalogVersion: Version.optional(), visibility: CatalogVisibilitySchema };

// Every existing target is the exact version selected by a human. SOURCE
// references exist for Rockdev's bounded, jointly reviewed proposal batches.
export const CatalogAcceptedReferenceV2Schema = z.object({ kind: z.literal("CATALOG"),
  catalogEntityId: UuidSchema, catalogVersion: Version }).strict();
export const CatalogEntityReferenceV2Schema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("SOURCE"), localRef: NonEmptyIdentifierSchema }).strict(),
  CatalogAcceptedReferenceV2Schema,
]);
export type CatalogEntityReferenceV2 = z.infer<typeof CatalogEntityReferenceV2Schema>;

export const CatalogPlaceChangeV2Schema = z.object({ ...CommonChange, entityKind: z.literal("PLACE"),
  placeKind: CatalogPlaceKindV2Schema, parent: CatalogEntityReferenceV2Schema.optional(), name: Name,
  aliases: z.array(Name).max(50).default([]), location: GeoJsonPointSchema.optional(),
}).strict();
export const CatalogProblemSafetyV2Schema = z.object({
  fallZone: z.union([z.literal(1), z.literal(2), z.literal(3)]),
  crashpadCount: z.number().int().positive().safe().nullable(),
  sitpadCount: z.number().int().positive().safe().nullable(),
}).strict();
export type CatalogProblemSafetyV2 = z.infer<typeof CatalogProblemSafetyV2Schema>;
export const CatalogProblemChangeV2Schema = z.object({ ...CommonChange, ...Grade, entityKind: z.literal("PROBLEM"),
  boulder: CatalogEntityReferenceV2Schema, name: SourceClimbName, description: z.string().trim().max(10_000).optional(),
  safety: CatalogProblemSafetyV2Schema.optional(),
}).strict();
export const CatalogRouteChangeV2Schema = z.object({ ...CommonChange, ...Grade, entityKind: z.literal("ROUTE"),
  routeType: CatalogRouteTypeSchema, place: CatalogEntityReferenceV2Schema, name: SourceClimbName,
  lengthMetres: z.number().finite().positive().max(100_000).optional(),
  description: z.string().trim().max(10_000).optional(),
}).strict();
export const CatalogPitchChangeV2Schema = z.object({ ...CommonChange, ...Grade, entityKind: z.literal("PITCH"),
  route: CatalogEntityReferenceV2Schema, pitchNumber: z.number().int().min(1).max(1_000), name: Name.optional(),
  lengthMetres: z.number().finite().positive().max(10_000).optional(),
  description: z.string().trim().max(10_000).optional(),
}).strict();
export const CatalogDrawpileTopoChangeV2Schema = z.object({ ...CommonChange, entityKind: z.literal("TOPO"),
  origin: z.literal("ROCKDEV_DRAWPILE"), photoBlobSha256: Sha256Schema, backgroundPixelSha256: Sha256Schema,
  exportBundleSha256: Sha256Schema, drawingDocumentId: UuidSchema, drawingExportBundleId: UuidSchema,
  lines: z.array(z.object({ problem: CatalogEntityReferenceV2Schema, layerId: NonEmptyIdentifierSchema,
    label: z.string().trim().min(1).max(120) }).strict()).min(1).max(MAX_CATALOG_TOPO_LINES),
}).strict();
export const CatalogProposalChangeV2Schema = z.union([
  CatalogPlaceChangeV2Schema, CatalogProblemChangeV2Schema, CatalogRouteChangeV2Schema,
  CatalogPitchChangeV2Schema, CatalogDrawpileTopoChangeV2Schema, CatalogSourceTopoChangeV2Schema,
  CatalogAccessFeatureChangeV2Schema, CatalogAccessMapChangeV2Schema, CatalogPlaceContextChangeV2Schema,
]);
export type CatalogProposalChangeV2 = z.infer<typeof CatalogProposalChangeV2Schema>;

export function catalogChangeReferencesV2(change: CatalogProposalChangeV2): CatalogEntityReferenceV2[] {
  switch (change.entityKind) {
    case "PLACE": return change.parent ? [change.parent] : [];
    case "PROBLEM": return [change.boulder];
    case "ROUTE": return [change.place];
    case "PITCH": return [change.route];
    case "TOPO": return change.origin === "ROCKDEV_DRAWPILE" ? change.lines.map(line => line.problem)
      : [change.place, ...change.lines.map(line => line.target)];
    case "ACCESS_FEATURE": return [change.place];
    case "ACCESS_MAP": return [change.place, ...change.items.flatMap(item => item.target ? [item.target] : [])];
    case "PLACE_CONTEXT": return [change.place, ...(change.observation.kind === "ATTRIBUTE"
      ? [change.observation.startingPoint, change.observation.approach].filter((item): item is NonNullable<typeof item> => !!item) : [])];
  }
}
function referenceIdentity(reference: CatalogEntityReferenceV2): string {
  return reference.kind === "SOURCE" ? `SOURCE:${reference.localRef}` : `CATALOG:${reference.catalogEntityId.toLowerCase()}`;
}

export const CatalogProposalEnvelopeV2Schema = z.object({ schemaVersion: z.literal(2),
  contract: z.literal(CATALOG_PROPOSAL_V2_CONTRACT), sourceSystem: CatalogProposalSourceSchema,
  sourceRecordId: NonEmptyIdentifierSchema, sourceVersion: NonEmptyIdentifierSchema,
  idempotencyKey: NonEmptyIdentifierSchema, submittedByUserId: UuidSchema,
  changes: z.array(CatalogProposalChangeV2Schema).min(1).max(MAX_CATALOG_PROPOSAL_CHANGES),
  provenance: z.array(CatalogProvenanceSchema).min(1).max(MAX_CATALOG_PROPOSAL_PROVENANCE),
}).strict().superRefine((envelope, context) => {
  const issue = (message: string, path: (string | number)[] = []) => context.addIssue({ code: "custom", message, path });
  const changes = new Map(envelope.changes.map(change => [change.localRef, change]));
  if (changes.size !== envelope.changes.length) issue("proposal local references must be unique", ["changes"]);
  const targets = envelope.changes.flatMap(change => change.targetCatalogEntityId ? [change.targetCatalogEntityId.toLowerCase()] : []);
  if (new Set(targets).size !== targets.length) issue("one proposal cannot target an entity twice", ["changes"]);
  if (envelope.changes.filter(change => change.entityKind === "TOPO").length > MAX_CATALOG_TOPOS_PER_PROPOSAL) {
    issue("proposal exceeds the topo batch bound", ["changes"]);
  }
  if (envelope.sourceSystem === "CLIMBING_INGEST") {
    if (envelope.changes.length > 1 && envelope.changes.some(change =>
      !["PLACE", "PROBLEM", "ROUTE", "PITCH"].includes(change.entityKind)))
      issue("Rockingest source evidence families require a single reviewed subject", ["changes"]);
    envelope.changes.forEach((change, index) => {
      if (["PLACE", "PROBLEM", "ROUTE", "PITCH"].includes(change.entityKind)
        && !((change.localRef.startsWith("cluster:") || change.localRef.startsWith("fact:"))
          && UuidSchema.safeParse(change.localRef.slice(change.localRef.indexOf(":") + 1)).success))
        issue("reconciled facts require a stable UUID reference", ["changes", index, "localRef"]);
    });
  }
  const acceptedVersions = new Map<string, number>();
  const pitchNumbers = new Set<string>();
  envelope.changes.forEach((change, index) => {
    if ((change.entityKind === "PROBLEM" || change.entityKind === "ROUTE")
      && change.name === "" && envelope.sourceSystem !== "CLIMBING_INGEST")
      issue("unnamed climbs require Rockingest source evidence", ["changes", index, "name"]);
    if ((change.targetCatalogEntityId === undefined) !== (change.baseCatalogVersion === undefined)) {
      issue("catalog target and base version must be supplied together", ["changes", index]);
    }
    if (change.entityKind === "PROBLEM" || change.entityKind === "ROUTE" || change.entityKind === "PITCH") {
      if ((change.gradeSystem === undefined) !== (change.gradeValue === undefined)) issue("grade system and value must be supplied together", ["changes", index]);
    }
    if (change.entityKind === "PLACE" && new Set(change.aliases).size !== change.aliases.length) issue("place aliases must be unique", ["changes", index, "aliases"]);
    if (change.entityKind === "PITCH") {
      const identity = `${referenceIdentity(change.route)}:${change.pitchNumber}`;
      if (pitchNumbers.has(identity)) issue("pitch numbers must be unique within their route", ["changes", index]);
      pitchNumbers.add(identity);
    }
    if (change.entityKind === "TOPO" && change.origin === "ROCKDEV_DRAWPILE") {
      if (envelope.sourceSystem !== "ROCKDEV") issue("Drawpile topos require Rockdev evidence", ["changes", index]);
      if (new Set(change.lines.map(line => line.layerId)).size !== change.lines.length ||
        new Set(change.lines.map(line => referenceIdentity(line.problem))).size !== change.lines.length) {
        issue("each topo layer and logical problem may appear only once", ["changes", index, "lines"]);
      }
    }
    if ("review" in change) {
      if (envelope.sourceSystem !== "CLIMBING_INGEST") issue("source evidence families require Rockingest provenance", ["changes", index]);
      if (change.review.reviewerId !== envelope.submittedByUserId) issue("submission identity must match the exact interpretation Final Stamp reviewer", ["changes", index, "review"]);
      if (change.localRef !== `subject:${change.review.subjectId}`) issue("source evidence subjects require their stable subject UUID reference", ["changes", index, "localRef"]);
      if ("raster" in change && !change.review.dependencies.some(item => item.stampId === change.raster.assetStampId)) {
        issue("source presentation must bind its exact Asset Stamp as a review dependency", ["changes", index, "review"]);
      }
      if (change.entityKind === "TOPO") {
        if (new Set(change.lines.map(line => line.featureId)).size !== change.lines.length ||
            change.lines.some(line => !["LineString", "MultiLineString"].includes(line.geometry.type))) {
          issue("source topo features require unique IDs and route-line geometry", ["changes", index, "lines"]);
        }
      }
      if (change.entityKind === "PLACE_CONTEXT" && change.observation.legend &&
          !change.review.dependencies.some(item => item.subjectId === change.observation.legend!.subjectId &&
            item.revision === change.observation.legend!.revision && item.stampId === change.observation.legend!.stampId)) {
        issue("place interpretation must bind its exact legend revision and stamp", ["changes", index, "review"]);
      }
    }
    for (const reference of catalogChangeReferencesV2(change)) {
      if (reference.kind === "CATALOG") {
        const id = reference.catalogEntityId.toLowerCase(), previous = acceptedVersions.get(id);
        if (previous !== undefined && previous !== reference.catalogVersion) issue("one accepted entity cannot have conflicting referenced versions", ["changes", index]);
        acceptedVersions.set(id, reference.catalogVersion);
        if (targets.includes(id)) issue("a target changed in this proposal must be referenced through its source local reference", ["changes", index]);
        if (change.targetCatalogEntityId?.toLowerCase() === id) issue("an entity cannot reference itself", ["changes", index]);
        continue;
      }
      const target = changes.get(reference.localRef);
      let compatible = target !== undefined && target.localRef !== change.localRef;
      switch (change.entityKind) {
        case "PLACE": compatible &&= target?.entityKind === "PLACE"; break;
        case "PROBLEM": compatible &&= target?.entityKind === "PLACE" && target.placeKind === "BOULDER"; break;
        case "ROUTE": compatible &&= target?.entityKind === "PLACE" && ["CRAG", "SECTOR", "WALL"].includes(target.placeKind); break;
        case "PITCH": compatible &&= target?.entityKind === "ROUTE" && target.routeType === "MULTIPITCH"; break;
        case "TOPO": compatible &&= change.origin === "ROCKDEV_DRAWPILE" && target?.entityKind === "PROBLEM"; break;
        case "ACCESS_FEATURE": case "ACCESS_MAP": case "PLACE_CONTEXT": compatible = false; break;
      }
      if (!compatible) issue("source reference must resolve to the required proposed entity kind", ["changes", index]);
    }
  });
  // Reject source cycles before opening a publication transaction.
  for (const change of envelope.changes) {
    const seen = new Set<string>(), pending = [change.localRef];
    while (pending.length) {
      const current = pending.pop()!;
      if (seen.has(current)) continue;
      seen.add(current);
      for (const reference of catalogChangeReferencesV2(changes.get(current)!)) {
        if (reference.kind !== "SOURCE" || !changes.has(reference.localRef)) continue;
        if (reference.localRef === change.localRef) { issue("source references contain a cycle", ["changes"]); return; }
        pending.push(reference.localRef);
      }
    }
  }
  const provenance = envelope.provenance.map(entry => `${entry.kind}:${entry.reference}`);
  if (new Set(provenance).size !== provenance.length) issue("provenance entries must be unique", ["provenance"]);
});
export type CatalogProposalEnvelopeV2 = z.infer<typeof CatalogProposalEnvelopeV2Schema>;

// A family is advertised only after its publisher, reads and source boundary
// are implemented. An absent family never selects a previous contract.
export const CATALOG_V2_FAMILY_CONTRACTS = {
  PLACE: "topomare.rockdb.catalog-place.v2", PROBLEM: "topomare.rockdb.catalog-problem.v2",
  ROUTE: "topomare.rockdb.catalog-route.v2", PITCH: "topomare.rockdb.catalog-pitch.v2",
  ROCKDEV_TOPO: "topomare.rockdb.catalog-drawpile-topo.v2",
  ROCKINGEST_TOPO: "topomare.rockdb.catalog-source-topo.v2",
  ACCESS_FEATURE: "topomare.rockdb.catalog-access-feature.v2", ACCESS_MAP: "topomare.rockdb.catalog-access-map.v2",
  PLACE_CONTEXT: "topomare.rockdb.catalog-place-context.v2",
} as const;
export const CatalogV2FamilySchema = z.enum(["PLACE", "PROBLEM", "ROUTE", "PITCH", "ROCKDEV_TOPO",
  "ROCKINGEST_TOPO", "ACCESS_FEATURE", "ACCESS_MAP", "PLACE_CONTEXT"]);
export const CatalogCapabilitiesV2Schema = z.object({ schemaVersion: z.literal(2),
  contract: z.literal("topomare.rockdb.catalog-capabilities.v2"), proposalContract: z.literal(CATALOG_PROPOSAL_V2_CONTRACT),
  families: z.array(z.object({ family: CatalogV2FamilySchema, contract: z.string() }).strict()).max(9),
}).strict().superRefine((value, context) => {
  if (new Set(value.families.map(item => item.family)).size !== value.families.length ||
    value.families.some(item => item.contract !== CATALOG_V2_FAMILY_CONTRACTS[item.family])) {
    context.addIssue({ code: "custom", message: "capabilities must advertise unique exact family contracts" });
  }
});
export type CatalogCapabilitiesV2 = z.infer<typeof CatalogCapabilitiesV2Schema>;

export function catalogProposalFamiliesV2(envelope: CatalogProposalEnvelopeV2): Array<keyof typeof CATALOG_V2_FAMILY_CONTRACTS> {
  return [...new Set(envelope.changes.map(change => change.entityKind === "TOPO"
    ? change.origin === "ROCKDEV_DRAWPILE" ? "ROCKDEV_TOPO" as const : "ROCKINGEST_TOPO" as const : change.entityKind))];
}

export function requireCatalogCapabilitiesV2(envelope: CatalogProposalEnvelopeV2, input: unknown): CatalogCapabilitiesV2 {
  const capabilities = CatalogCapabilitiesV2Schema.parse(input);
  const available = new Set(capabilities.families.map(item => item.family));
  for (const family of catalogProposalFamiliesV2(envelope)) {
    if (!available.has(family)) throw new Error(`RockDB does not advertise the required ${family} contract`);
  }
  return capabilities;
}

// The independently versioned media contract identifies logical subjects.
// Exact accepted versions remain bound by the proposal digest and are locked
// and checked by the Catalog publication transaction.
export function catalogMediaReferenceIdentity(reference:
  { kind: "SOURCE"; localRef: string } | { kind: "CATALOG"; catalogEntityId: string }) {
  return reference.kind === "SOURCE"
    ? { kind: "SOURCE" as const, localRef: reference.localRef }
    : { kind: "CATALOG" as const, catalogEntityId: reference.catalogEntityId };
}
