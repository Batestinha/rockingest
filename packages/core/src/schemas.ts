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
  sourceUrl: z.string().url().optional(),
  capturedAt: z.string().datetime({ offset: true }).optional(),
  snapshotSha256: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  contentSha256: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  semanticSha256: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  sourceLocator: z.record(z.string(), z.unknown()).optional(),
  sourceText: z.string().optional(),
  boundingBox: BoundingBoxSchema.optional(),
  confidence: z.number().min(0).max(1).optional()
});

export const ExtractedFieldSchema = <T extends z.ZodTypeAny>(valueSchema: T) =>
  z.object({
    raw: z.unknown().optional(),
    value: valueSchema,
    normalizedValue: z.unknown().optional(),
    evidenceOrigin: z.object({
      origin: z.literal("codex_visual_transcription"),
      cropSha256: z.string().regex(/^[a-f0-9]{64}$/),
      boundingBox: BoundingBoxSchema,
      runtimeReviewId: z.string().uuid(),
      observedInOcr: z.literal(false)
    }).strict().optional(),
    citation: SourceCitationSchema.optional(),
    confidence: z.number().min(0).max(1).optional()
  });

export const CandidateEntityTypeSchema = z.enum([
  "area",
  "crag",
  "sector",
  "wall",
  "cliff",
  "trad_route",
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

export const TableGradeVariantSchema = z.object({
  columnIndex: z.number().int().min(0).max(255),
  header: z.string().min(1).max(500),
  rawValue: z.string().max(2000),
  grade: z.string().min(1).max(50).optional(),
  equivalentToColumnIndex: z.number().int().min(0).max(255).optional()
}).strict();

export const TableSourceColumnSchema = z.object({
  columnIndex: z.number().int().min(0).max(255),
  header: z.string().max(500),
  rawValue: z.string().max(2000)
}).strict();

/** Source table evidence; conditional grades never select the route's scalar grade. */
export const CandidateTableContextSchema = z.object({
  subsector: z.string().max(500).optional(),
  style: z.string().max(500).optional(),
  type: z.string().max(500).optional(),
  gradeVariants: z.array(TableGradeVariantSchema).max(16).optional(),
  sourceColumns: z.array(TableSourceColumnSchema).max(64).optional()
}).strict();

export const RouteBaseCandidateSchema = z.object({
  name: ExtractedFieldSchema(z.string().min(1)),
  areaName: ExtractedFieldSchema(z.string().min(1)).optional(),
  cragName: ExtractedFieldSchema(z.string().min(1)).optional(),
  sectorName: ExtractedFieldSchema(z.string().min(1)).optional(),
  grade: ExtractedFieldSchema(z.string().min(1)).optional(),
  lengthMeters: ExtractedFieldSchema(z.number().positive()).optional(),
  protection: ExtractedFieldSchema(z.string()).optional(),
  description: ExtractedFieldSchema(z.string()).optional(),
  firstAscent: ExtractedFieldSchema(z.string()).optional(),
  sourceLabel: ExtractedFieldSchema(z.string()).optional(),
  tableContext: CandidateTableContextSchema.optional()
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
    areaName: ExtractedFieldSchema(z.string().min(1)).optional(),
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
    gradeSystem: z.enum(["font_boulder", "hueco_boulder"]).default("font_boulder"),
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

export const RuntimeReviewFindingSeveritySchema = z.enum(["low", "medium", "high"]);

export const RuntimeReviewFindingTypeSchema = z.enum([
  "missing_candidate",
  "normalization_error",
  "wrong_candidate",
  "citation_error",
  "duplicate_candidate",
  "context_gap",
  "low_confidence",
  "other"
]);

export const RuntimeReviewDeterministicCandidateSchema = z.object({
  id: z.string().uuid().optional(),
  entityType: CandidateEntityTypeSchema.optional(),
  displayName: z.string().nullable().optional(),
  rawPayload: z.unknown().optional(),
  normalizedPayload: z.unknown().optional(),
  sourceCitations: z.array(SourceCitationSchema).default([]),
  confidence: z.number().min(0).max(1).nullable().optional()
});

export const RuntimeReviewRequestSchema = z.object({
  sourceDocumentId: z.string().uuid(),
  sourcePageId: z.string().uuid(),
  pageNumber: z.number().int().positive(),
  deterministicParserVersion: z.string().default("worker-heuristic-v1"),
  text: z.string().optional(),
  imageStoragePath: z.string().optional(),
  pageArtifact: z.unknown().optional(),
  deterministicCandidates: z.array(RuntimeReviewDeterministicCandidateSchema).default([]),
  reviewReasons: z.array(z.string()).default([]),
  schemaVersion: z.string().default("runtime-review-v1")
});

export const RuntimeReviewFindingSchema = z.object({
  severity: RuntimeReviewFindingSeveritySchema,
  findingType: RuntimeReviewFindingTypeSchema,
  entityType: CandidateEntityTypeSchema.optional(),
  currentValue: z.unknown().optional(),
  suggestedValue: CandidatePayloadSchema.optional(),
  evidenceText: z.string().min(1),
  citation: SourceCitationSchema.optional(),
  reason: z.string().optional()
});

export const RuntimeReviewPassRecommendationSchema = z.enum(["pass", "pass_with_manual_review", "fail"]);

export const RuntimeReviewCandidateAuditSchema = z.object({
  deterministicCandidateCount: z.number().int().nonnegative().default(0),
  reviewedCandidateCount: z.number().int().nonnegative().default(0),
  acceptedCandidateCount: z.number().int().nonnegative().default(0),
  suspectCandidateCount: z.number().int().nonnegative().default(0),
  rejectedCandidateCount: z.number().int().nonnegative().default(0),
  notes: z.array(z.string()).default([])
});

export const RuntimeReviewChecklistSchema = z.object({
  checkedEveryCandidate: z.boolean().default(false),
  checkedPageImage: z.boolean().default(false),
  checkedFalsePositiveRoutes: z.boolean().default(false),
  checkedWrongGrades: z.boolean().default(false),
  checkedMalformedOcr: z.boolean().default(false),
  checkedMissingRows: z.boolean().default(false),
  checkedPlaceholderRows: z.boolean().default(false),
  notes: z.array(z.string()).default([])
});

export const RuntimeReviewFeedbackSchema = z.object({
  component: z.string().min(1),
  problem: z.string().min(1),
  suggestedRule: z.string().min(1),
  evidenceText: z.string().optional(),
  severity: RuntimeReviewFindingSeveritySchema.default("medium"),
  evidenceCount: z.number().int().positive().default(1)
});

export const RuntimeReviewResultSchema = z.object({
  provider: z.string(),
  model: z.string().optional(),
  promptVersion: z.string(),
  summary: z.object({
    didWell: z.array(z.string()).default([]),
    likelyWrong: z.array(z.string()).default([]),
    overallAssessment: z.string().optional()
  }).default({ didWell: [], likelyWrong: [] }),
  findings: z.array(RuntimeReviewFindingSchema).default([]),
  deterministicFeedback: z.array(RuntimeReviewFeedbackSchema).default([]),
  passRecommendation: RuntimeReviewPassRecommendationSchema.default("pass_with_manual_review"),
  candidateAudit: RuntimeReviewCandidateAuditSchema.default({
    deterministicCandidateCount: 0,
    reviewedCandidateCount: 0,
    acceptedCandidateCount: 0,
    suspectCandidateCount: 0,
    rejectedCandidateCount: 0,
    notes: []
  }),
  mustReviewCandidateIds: z.array(z.string().uuid()).default([]),
  checklist: RuntimeReviewChecklistSchema.default({
    checkedEveryCandidate: false,
    checkedPageImage: false,
    checkedFalsePositiveRoutes: false,
    checkedWrongGrades: false,
    checkedMalformedOcr: false,
    checkedMissingRows: false,
    checkedPlaceholderRows: false,
    notes: []
  }),
  confidence: z.number().min(0).max(1).optional(),
  warnings: z.array(z.string()).default([])
});

export type BoundingBox = z.infer<typeof BoundingBoxSchema>;
export type SourceCitation = z.infer<typeof SourceCitationSchema>;
export type CandidateEntityType = z.infer<typeof CandidateEntityTypeSchema>;
export type CandidatePayload = z.infer<typeof CandidatePayloadSchema>;
export type RuntimeReviewFindingSeverity = z.infer<typeof RuntimeReviewFindingSeveritySchema>;
export type RuntimeReviewFindingType = z.infer<typeof RuntimeReviewFindingTypeSchema>;
export type RuntimeReviewDeterministicCandidate = z.infer<typeof RuntimeReviewDeterministicCandidateSchema>;
export type RuntimeReviewRequest = z.infer<typeof RuntimeReviewRequestSchema>;
export type RuntimeReviewFinding = z.infer<typeof RuntimeReviewFindingSchema>;
export type RuntimeReviewPassRecommendation = z.infer<typeof RuntimeReviewPassRecommendationSchema>;
export type RuntimeReviewCandidateAudit = z.infer<typeof RuntimeReviewCandidateAuditSchema>;
export type RuntimeReviewChecklist = z.infer<typeof RuntimeReviewChecklistSchema>;
export type RuntimeReviewFeedback = z.infer<typeof RuntimeReviewFeedbackSchema>;
export type RuntimeReviewResult = z.infer<typeof RuntimeReviewResultSchema>;
