import { z } from "zod";

export const BoundingBoxSchema = z.object({
  x: z.number().min(0).max(1),
  y: z.number().min(0).max(1),
  width: z.number().min(0).max(1),
  height: z.number().min(0).max(1)
});

export const SourceCitationSchema = z.object({
  sourceDocumentId: z.string().uuid().optional(),
  sourcePageId: z.string().uuid().optional(),
  pageNumber: z.number().int().positive().optional(),
  sourceText: z.string().optional(),
  boundingBox: BoundingBoxSchema.optional(),
  confidence: z.number().min(0).max(1).optional()
});

export const ExtractedFieldSchema = <T extends z.ZodTypeAny>(valueSchema: T) =>
  z.object({
    raw: z.unknown().optional(),
    value: valueSchema,
    normalizedValue: z.unknown().optional(),
    citation: SourceCitationSchema.optional(),
    confidence: z.number().min(0).max(1).optional()
  });

export const CandidateEntityTypeSchema = z.enum([
  "area",
  "crag",
  "sector",
  "wall",
  "sport_route",
  "boulder_problem",
  "multipitch_route",
  "pitch",
  "approach",
  "parking",
  "access_note",
  "hazard_note",
  "topo_image"
]);

export const RouteBaseCandidateSchema = z.object({
  name: ExtractedFieldSchema(z.string().min(1)),
  grade: ExtractedFieldSchema(z.string().min(1)).optional(),
  lengthMeters: ExtractedFieldSchema(z.number().positive()).optional(),
  protection: ExtractedFieldSchema(z.string()).optional(),
  description: ExtractedFieldSchema(z.string()).optional(),
  firstAscent: ExtractedFieldSchema(z.string()).optional(),
  sourceLabel: ExtractedFieldSchema(z.string()).optional()
});

export const PitchCandidateSchema = z.object({
  pitchNumber: ExtractedFieldSchema(z.number().int().positive()),
  name: ExtractedFieldSchema(z.string()).optional(),
  grade: ExtractedFieldSchema(z.string()).optional(),
  lengthMeters: ExtractedFieldSchema(z.number().positive()).optional(),
  protection: ExtractedFieldSchema(z.string()).optional(),
  description: ExtractedFieldSchema(z.string()).optional()
});

export const CandidatePayloadSchema = z.discriminatedUnion("entityType", [
  z.object({
    entityType: z.literal("area"),
    name: ExtractedFieldSchema(z.string()),
    parentName: ExtractedFieldSchema(z.string()).optional(),
    notes: ExtractedFieldSchema(z.string()).optional()
  }),
  z.object({
    entityType: z.literal("crag"),
    name: ExtractedFieldSchema(z.string()),
    areaName: ExtractedFieldSchema(z.string()).optional(),
    aspect: ExtractedFieldSchema(z.string()).optional(),
    notes: ExtractedFieldSchema(z.string()).optional()
  }),
  z.object({
    entityType: z.literal("sector"),
    name: ExtractedFieldSchema(z.string()),
    cragName: ExtractedFieldSchema(z.string()).optional(),
    notes: ExtractedFieldSchema(z.string()).optional()
  }),
  z.object({
    entityType: z.literal("wall"),
    name: ExtractedFieldSchema(z.string()),
    sectorName: ExtractedFieldSchema(z.string()).optional(),
    aspect: ExtractedFieldSchema(z.string()).optional(),
    notes: ExtractedFieldSchema(z.string()).optional()
  }),
  RouteBaseCandidateSchema.extend({
    entityType: z.literal("sport_route"),
    gradeSystem: z.literal("french_sport").default("french_sport")
  }),
  RouteBaseCandidateSchema.extend({
    entityType: z.literal("boulder_problem"),
    gradeSystem: z.literal("font_boulder").default("font_boulder"),
    sitStart: ExtractedFieldSchema(z.boolean()).optional()
  }),
  RouteBaseCandidateSchema.extend({
    entityType: z.literal("multipitch_route"),
    gradeSystem: z.literal("french_sport").default("french_sport"),
    pitches: z.array(PitchCandidateSchema).default([])
  }),
  PitchCandidateSchema.extend({
    entityType: z.literal("pitch"),
    routeName: ExtractedFieldSchema(z.string()).optional()
  }),
  z.object({
    entityType: z.literal("approach"),
    targetName: ExtractedFieldSchema(z.string()).optional(),
    description: ExtractedFieldSchema(z.string()),
    estimatedMinutes: ExtractedFieldSchema(z.number().int().positive()).optional()
  }),
  z.object({
    entityType: z.literal("parking"),
    name: ExtractedFieldSchema(z.string()).optional(),
    description: ExtractedFieldSchema(z.string()).optional(),
    latitude: ExtractedFieldSchema(z.number().min(-90).max(90)).optional(),
    longitude: ExtractedFieldSchema(z.number().min(-180).max(180)).optional()
  }),
  z.object({
    entityType: z.literal("access_note"),
    targetName: ExtractedFieldSchema(z.string()).optional(),
    status: ExtractedFieldSchema(z.enum(["open", "restricted", "seasonal", "banned", "unknown"])),
    note: ExtractedFieldSchema(z.string())
  }),
  z.object({
    entityType: z.literal("hazard_note"),
    targetName: ExtractedFieldSchema(z.string()).optional(),
    severity: ExtractedFieldSchema(z.enum(["low", "medium", "high", "unknown"])),
    note: ExtractedFieldSchema(z.string())
  }),
  z.object({
    entityType: z.literal("topo_image"),
    title: ExtractedFieldSchema(z.string()).optional(),
    sourceAssetId: ExtractedFieldSchema(z.string().uuid()).optional(),
    routeLabels: z.array(ExtractedFieldSchema(z.string())).default([])
  })
]);

export const StructuredExtractionRequestSchema = z.object({
  task: z.enum([
    "classify_page_regions",
    "extract_route_candidates",
    "extract_access_and_hazards",
    "extract_approach_and_parking",
    "match_topo_labels"
  ]),
  sourceDocumentId: z.string().uuid().optional(),
  sourcePageId: z.string().uuid().optional(),
  pageNumber: z.number().int().positive().optional(),
  text: z.string().optional(),
  imageStoragePath: z.string().optional(),
  schemaVersion: z.string().default("candidate-payload-v1")
});

export const StructuredExtractionResultSchema = z.object({
  provider: z.string(),
  model: z.string().optional(),
  promptVersion: z.string(),
  candidates: z.array(CandidatePayloadSchema).default([]),
  confidence: z.number().min(0).max(1).optional(),
  warnings: z.array(z.string()).default([])
});

export type BoundingBox = z.infer<typeof BoundingBoxSchema>;
export type SourceCitation = z.infer<typeof SourceCitationSchema>;
export type CandidateEntityType = z.infer<typeof CandidateEntityTypeSchema>;
export type CandidatePayload = z.infer<typeof CandidatePayloadSchema>;
export type StructuredExtractionRequest = z.infer<typeof StructuredExtractionRequestSchema>;
export type StructuredExtractionResult = z.infer<typeof StructuredExtractionResultSchema>;
