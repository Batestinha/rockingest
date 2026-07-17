import {
  CandidatePayloadSchema,
  CandidateEntityTypeSchema,
  StructuredExtractionRequestSchema,
  StructuredExtractionResultSchema,
  type LlmUsageMetadata,
  type StructuredExtractionRequest,
  type StructuredExtractionResult
} from "@climbing-guide/core";
import type { RuntimeSettings } from "../runtimeSettings.js";

export interface StructuredExtractor {
  extract(request: StructuredExtractionRequest): Promise<StructuredExtractionResult>;
}

export class DisabledStructuredExtractor implements StructuredExtractor {
  async extract(request: StructuredExtractionRequest): Promise<StructuredExtractionResult> {
    StructuredExtractionRequestSchema.parse(request);
    return StructuredExtractionResultSchema.parse({
      provider: "disabled",
      promptVersion: "disabled-v1",
      candidates: [],
      warnings: ["LLM extraction is disabled for this environment."]
    });
  }
}

export class ProviderNotConfiguredExtractor implements StructuredExtractor {
  constructor(private readonly providerName: string) {}

  async extract(request: StructuredExtractionRequest): Promise<StructuredExtractionResult> {
    StructuredExtractionRequestSchema.parse(request);
    return StructuredExtractionResultSchema.parse({
      provider: this.providerName,
      promptVersion: "not-configured-v1",
      candidates: [],
      warnings: [`${this.providerName} adapter is selected but not implemented/configured yet.`]
    });
  }
}

const fieldStringSchema = {
  type: "object",
  additionalProperties: true,
  required: ["value"],
  properties: {
    raw: {},
    value: { type: "string" },
    normalizedValue: {},
    citation: { type: "object", additionalProperties: true },
    confidence: { type: "number", minimum: 0, maximum: 1 }
  }
};

const fieldNumberSchema = {
  type: "object",
  additionalProperties: true,
  required: ["value"],
  properties: {
    raw: {},
    value: { type: "number" },
    normalizedValue: {},
    citation: { type: "object", additionalProperties: true },
    confidence: { type: "number", minimum: 0, maximum: 1 }
  }
};

const fieldBooleanSchema = {
  type: "object",
  additionalProperties: true,
  required: ["value"],
  properties: {
    raw: {},
    value: { type: "boolean" },
    normalizedValue: {},
    citation: { type: "object", additionalProperties: true },
    confidence: { type: "number", minimum: 0, maximum: 1 }
  }
};

const fieldEnumSchema = (values: string[]) => ({
  type: "object",
  additionalProperties: true,
  required: ["value"],
  properties: {
    raw: {},
    value: { enum: values },
    normalizedValue: {},
    citation: { type: "object", additionalProperties: true },
    confidence: { type: "number", minimum: 0, maximum: 1 }
  }
});

const pitchPayloadSchema = {
  type: "object",
  additionalProperties: false,
  required: ["pitchNumber"],
  properties: {
    pitchNumber: fieldNumberSchema,
    name: fieldStringSchema,
    grade: fieldStringSchema,
    lengthMeters: fieldNumberSchema,
    protection: fieldStringSchema,
    description: fieldStringSchema
  }
};

const taskPromptInstructions: Record<StructuredExtractionRequest["task"], string[]> = {
  extract_page_candidates: [
    "Extract all strongly supported candidate types for this page in one pass: route, boulder, multipitch, pitch, sector, wall, crag, area, access_note, hazard_note, approach, parking, and topo_image.",
    "Use the triage reasons and deterministic candidates to focus effort; avoid duplicating deterministic candidates unless the LLM adds missing fields or corrects likely parser errors.",
    "For topo/table pages, preserve route numbers and visible map/table associations as sourceLabel or routeLabels when supported."
  ],
  classify_page_regions: [
    "Classify layout regions and only return topo_image or note-like candidates when the page has enough evidence.",
    "Use warnings to describe unclear OCR, tables, image regions, or mismatched labels."
  ],
  extract_route_candidates: [
    "Focus on route, boulder, multipitch, pitch, sector, wall, crag, and area candidates.",
    "Ignore prose that only describes access, equipment, or general guide metadata unless it contains route facts."
  ],
  extract_access_and_hazards: [
    "Focus on access_note and hazard_note candidates.",
    "Mark uncertain closure, restriction, nesting, private land, rockfall, or loose-rock language with warnings."
  ],
  extract_approach_and_parking: [
    "Focus on approach and parking candidates.",
    "Capture walking times, trail descriptions, parking descriptions, and coordinates only when the source supports them."
  ],
  match_topo_labels: [
    "Focus on topo_image candidates and route label associations visible in sparse text or page images.",
    "Do not invent route names for numeric labels unless nearby text supports the match."
  ]
};

function promptVersionForTask(task: StructuredExtractionRequest["task"]): string {
  return `climbing-guide-${task}-v1`;
}

export const openAiExtractionJsonSchema = {
  type: "object",
  additionalProperties: false,
  required: ["candidates", "warnings"],
  properties: {
    candidates: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["entityType"],
        properties: {
          entityType: { enum: CandidateEntityTypeSchema.options },
          name: fieldStringSchema,
          parentName: fieldStringSchema,
          areaName: fieldStringSchema,
          cragName: fieldStringSchema,
          sectorName: fieldStringSchema,
          wallName: fieldStringSchema,
          targetName: fieldStringSchema,
          routeName: fieldStringSchema,
          grade: fieldStringSchema,
          gradeSystem: { enum: ["french_sport", "font_boulder"] },
          lengthMeters: fieldNumberSchema,
          protection: fieldStringSchema,
          description: fieldStringSchema,
          firstAscent: fieldStringSchema,
          sourceLabel: fieldStringSchema,
          sitStart: fieldBooleanSchema,
          pitches: {
            type: "array",
            items: pitchPayloadSchema
          },
          pitchNumber: fieldNumberSchema,
          estimatedMinutes: fieldNumberSchema,
          status: fieldEnumSchema(["open", "restricted", "seasonal", "banned", "unknown"]),
          note: fieldStringSchema,
          severity: fieldEnumSchema(["low", "medium", "high", "unknown"]),
          latitude: fieldNumberSchema,
          longitude: fieldNumberSchema,
          sourceAssetId: fieldStringSchema,
          routeLabels: {
            type: "array",
            items: fieldStringSchema
          },
          aspect: fieldStringSchema,
          notes: fieldStringSchema,
          title: fieldStringSchema
        }
      }
    },
    confidence: { type: "number", minimum: 0, maximum: 1 },
    warnings: {
      type: "array",
      items: { type: "string" }
    }
  }
};

function extractionPrompt(request: StructuredExtractionRequest): string {
  const source = [
    request.sourceDocumentId ? `sourceDocumentId: ${request.sourceDocumentId}` : null,
    request.sourcePageId ? `sourcePageId: ${request.sourcePageId}` : null,
    request.pageNumber ? `pageNumber: ${request.pageNumber}` : null
  ].filter(Boolean);

  return [
    "Extract reviewable climbing guide candidate entities from this page artifact.",
    `Requested task: ${request.task}.`,
    ...taskPromptInstructions[request.task],
    "Prefer French sport grades for roped routes and Font grades for boulders.",
    "Preserve raw source wording in field.raw or citation.sourceText when possible.",
    "Do not invent missing facts. Return warnings for uncertainty, OCR ambiguity, access ambiguity, or safety-sensitive notes.",
    "Every candidate must match the candidate-payload-v1 shape.",
    source.length ? `Source context: ${source.join(", ")}` : null,
    request.text ? `Page text:\n${request.text}` : "No page text was available."
  ]
    .filter(Boolean)
    .join("\n\n");
}

function extractResponseText(response: unknown): string | null {
  if (!response || typeof response !== "object") {
    return null;
  }

  const outputText = (response as { output_text?: unknown }).output_text;
  if (typeof outputText === "string") {
    return outputText;
  }

  const output = (response as { output?: unknown }).output;
  if (!Array.isArray(output)) {
    return null;
  }

  for (const item of output) {
    if (!item || typeof item !== "object") {
      continue;
    }
    const content = (item as { content?: unknown }).content;
    if (!Array.isArray(content)) {
      continue;
    }
    for (const block of content) {
      if (!block || typeof block !== "object") {
        continue;
      }
      const text = (block as { text?: unknown }).text;
      if (typeof text === "string") {
        return text;
      }
    }
  }

  return null;
}

function stringWarnings(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function numericConfidence(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1 ? value : undefined;
}

function issueSummary(error: { issues: Array<{ path: Array<string | number>; message: string }> }): string {
  return error.issues
    .map((issue) => `${issue.path.length ? issue.path.join(".") : "candidate"}: ${issue.message}`)
    .join("; ");
}

function candidateEntityType(candidate: unknown): string | undefined {
  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
    return undefined;
  }
  const entityType = (candidate as Record<string, unknown>).entityType;
  return typeof entityType === "string" ? entityType : undefined;
}

export function salvageStructuredExtractionResult(input: {
  provider: string;
  model?: string;
  promptVersion: string;
  parsed: unknown;
  usage?: LlmUsageMetadata;
}): StructuredExtractionResult {
  if (!input.parsed || typeof input.parsed !== "object" || Array.isArray(input.parsed)) {
    throw new Error("OpenAI extraction response was not a JSON object.");
  }

  const parsed = input.parsed as Record<string, unknown>;
  const warnings = stringWarnings(parsed.warnings);
  const rawCandidates = parsed.candidates;
  const candidates = [];
  const skippedCandidates = [];

  if (!Array.isArray(rawCandidates)) {
    warnings.push("LLM response did not include a candidates array; no candidates were imported.");
  } else {
    for (const [index, candidate] of rawCandidates.entries()) {
      const candidateResult = CandidatePayloadSchema.safeParse(candidate);
      if (candidateResult.success) {
        candidates.push(candidateResult.data);
        continue;
      }

      const entityType = candidateEntityType(candidate);
      skippedCandidates.push({
        index,
        ...(CandidateEntityTypeSchema.safeParse(entityType).success ? { entityType } : {}),
        reason: issueSummary(candidateResult.error),
        raw: candidate
      });
    }
  }

  if (skippedCandidates.length) {
    warnings.push(
      `Skipped ${skippedCandidates.length} invalid LLM candidate${skippedCandidates.length === 1 ? "" : "s"}; valid candidates were preserved.`
    );
  }

  return StructuredExtractionResultSchema.parse({
    provider: input.provider,
    ...(input.model ? { model: input.model } : {}),
    promptVersion: input.promptVersion,
    candidates,
    skippedCandidates,
    ...(numericConfidence(parsed.confidence) !== undefined ? { confidence: numericConfidence(parsed.confidence) } : {}),
    ...(input.usage ? { usage: input.usage } : {}),
    warnings
  });
}

export function createStructuredExtractor(settings: RuntimeSettings["llm"]): StructuredExtractor {
  switch (settings.provider) {
    case "openai":
    case "gemini":
    case "anthropic":
    case "disabled":
    default:
      return new DisabledStructuredExtractor();
  }
}
