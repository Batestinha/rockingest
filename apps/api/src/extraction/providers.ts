import {
  CandidateEntityTypeSchema,
  StructuredExtractionRequestSchema,
  StructuredExtractionResultSchema,
  type StructuredExtractionRequest,
  type StructuredExtractionResult
} from "@climbing-guide/core";
import { readFile } from "node:fs/promises";
import path from "node:path";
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

function fileContentType(filePath: string): string {
  switch (path.extname(filePath).toLowerCase()) {
    case ".jpg":
    case ".jpeg":
      return "image/jpeg";
    case ".webp":
      return "image/webp";
    case ".png":
      return "image/png";
    default:
      return "application/octet-stream";
  }
}

async function imageDataUrl(filePath: string): Promise<string> {
  const bytes = await readFile(filePath);
  return `data:${fileContentType(filePath)};base64,${bytes.toString("base64")}`;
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

export class OpenAiStructuredExtractor implements StructuredExtractor {
  constructor(
    private readonly apiKey: string,
    private readonly model: string
  ) {}

  async extract(request: StructuredExtractionRequest): Promise<StructuredExtractionResult> {
    const parsedRequest = StructuredExtractionRequestSchema.parse(request);
    const userContent: Array<Record<string, unknown>> = [
      {
        type: "input_text",
        text: extractionPrompt(parsedRequest)
      }
    ];

    if (parsedRequest.imageStoragePath) {
      userContent.push({
        type: "input_image",
        image_url: await imageDataUrl(parsedRequest.imageStoragePath),
        detail: "auto"
      });
    }

    const response = await fetch("https://api.openai.com/v1/responses", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${this.apiKey}`,
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        model: this.model,
        input: [
          {
            role: "developer",
            content: [
              {
                type: "input_text",
                text: "You convert noisy climbing guide page artifacts into conservative, reviewable structured candidate data."
              }
            ]
          },
          {
            role: "user",
            content: userContent
          }
        ],
        text: {
          format: {
            type: "json_schema",
            name: "climbing_candidate_extraction",
            strict: false,
            schema: openAiExtractionJsonSchema
          }
        },
        store: false
      })
    });

    if (!response.ok) {
      const body = await response.text();
      throw new Error(`OpenAI extraction failed: ${response.status} ${response.statusText}: ${body}`);
    }

    const rawResponse = (await response.json()) as unknown;
    const text = extractResponseText(rawResponse);
    if (!text) {
      throw new Error("OpenAI extraction response did not contain output text.");
    }

    const parsed = JSON.parse(text) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("OpenAI extraction response was not a JSON object.");
    }

    return StructuredExtractionResultSchema.parse({
      provider: "openai",
      model: this.model,
      promptVersion: promptVersionForTask(parsedRequest.task),
      ...(parsed as Record<string, unknown>)
    });
  }
}

export function createStructuredExtractor(settings: RuntimeSettings["llm"]): StructuredExtractor {
  switch (settings.provider) {
    case "openai":
      if (!settings.openAiApiKey) {
        return new ProviderNotConfiguredExtractor("openai");
      }
      return new OpenAiStructuredExtractor(settings.openAiApiKey, settings.openAiModel);
    case "gemini":
    case "anthropic":
      return new ProviderNotConfiguredExtractor(settings.provider);
    case "disabled":
    default:
      return new DisabledStructuredExtractor();
  }
}
