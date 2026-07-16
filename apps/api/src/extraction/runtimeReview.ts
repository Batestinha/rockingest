import {
  CandidateEntityTypeSchema,
  RuntimeReviewRequestSchema,
  RuntimeReviewResultSchema,
  type RuntimeReviewRequest,
  type RuntimeReviewResult
} from "@climbing-guide/core";
import { readFile } from "node:fs/promises";
import path from "node:path";
import type { OpenAiPricingSettings, RuntimeSettings } from "../runtimeSettings.js";
import { openAiUsageMetadata } from "./usage.js";

export interface RuntimeReviewer {
  review(request: RuntimeReviewRequest): Promise<RuntimeReviewResult>;
}

export class DisabledRuntimeReviewer implements RuntimeReviewer {
  async review(request: RuntimeReviewRequest): Promise<RuntimeReviewResult> {
    RuntimeReviewRequestSchema.parse(request);
    return RuntimeReviewResultSchema.parse({
      provider: "disabled",
      promptVersion: "disabled-runtime-review-v1",
      summary: {
        didWell: [],
        likelyWrong: [],
        overallAssessment: "LLM runtime review is disabled."
      },
      findings: [],
      deterministicFeedback: [],
      warnings: ["LLM runtime review is disabled."]
    });
  }
}

export class ProviderNotConfiguredRuntimeReviewer implements RuntimeReviewer {
  constructor(private readonly providerName: string) {}

  async review(request: RuntimeReviewRequest): Promise<RuntimeReviewResult> {
    RuntimeReviewRequestSchema.parse(request);
    return RuntimeReviewResultSchema.parse({
      provider: this.providerName,
      promptVersion: "not-configured-runtime-review-v1",
      summary: {
        didWell: [],
        likelyWrong: [],
        overallAssessment: `${this.providerName} runtime review is selected but not implemented/configured yet.`
      },
      findings: [],
      deterministicFeedback: [],
      warnings: [`${this.providerName} runtime review is selected but not implemented/configured yet.`]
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

const sourceCitationJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: {
    sourceDocumentId: { type: "string" },
    sourcePageId: { type: "string" },
    pageNumber: { type: "number" },
    sourceText: { type: "string" },
    boundingBox: {
      type: "object",
      additionalProperties: true,
      properties: {
        x: { type: "number" },
        y: { type: "number" },
        width: { type: "number" },
        height: { type: "number" }
      }
    },
    confidence: { type: "number", minimum: 0, maximum: 1 }
  }
};

export const openAiRuntimeReviewJsonSchema = {
  type: "object",
  additionalProperties: false,
  required: [
    "summary",
    "findings",
    "deterministicFeedback",
    "passRecommendation",
    "candidateAudit",
    "mustReviewCandidateIds",
    "checklist",
    "warnings"
  ],
  properties: {
    summary: {
      type: "object",
      additionalProperties: false,
      required: ["didWell", "likelyWrong", "pageRole", "overallAssessment"],
      properties: {
        didWell: { type: "array", items: { type: "string" } },
        likelyWrong: { type: "array", items: { type: "string" } },
        pageRole: { type: "string" },
        overallAssessment: { type: "string" }
      }
    },
    findings: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["severity", "findingType", "evidenceText"],
        properties: {
          severity: { enum: ["low", "medium", "high"] },
          findingType: {
            enum: [
              "missing_candidate",
              "normalization_error",
              "wrong_candidate",
              "citation_error",
              "duplicate_candidate",
              "context_gap",
              "low_confidence",
              "other"
            ]
          },
          entityType: { enum: CandidateEntityTypeSchema.options },
          currentValue: {},
          suggestedValue: { type: "object", additionalProperties: true },
          evidenceText: { type: "string" },
          citation: sourceCitationJsonSchema,
          reason: { type: "string" }
        }
      }
    },
    deterministicFeedback: {
      type: "array",
      items: {
        type: "object",
        additionalProperties: false,
        required: ["component", "problem", "suggestedRule"],
        properties: {
          component: { type: "string" },
          problem: { type: "string" },
          suggestedRule: { type: "string" },
          evidenceText: { type: "string" },
          severity: { enum: ["low", "medium", "high"] },
          evidenceCount: { type: "number", minimum: 1 }
        }
      }
    },
    passRecommendation: { enum: ["pass", "pass_with_manual_review", "fail"] },
    candidateAudit: {
      type: "object",
      additionalProperties: false,
      required: [
        "deterministicCandidateCount",
        "reviewedCandidateCount",
        "acceptedCandidateCount",
        "suspectCandidateCount",
        "rejectedCandidateCount",
        "notes"
      ],
      properties: {
        deterministicCandidateCount: { type: "number", minimum: 0 },
        reviewedCandidateCount: { type: "number", minimum: 0 },
        acceptedCandidateCount: { type: "number", minimum: 0 },
        suspectCandidateCount: { type: "number", minimum: 0 },
        rejectedCandidateCount: { type: "number", minimum: 0 },
        notes: { type: "array", items: { type: "string" } }
      }
    },
    mustReviewCandidateIds: { type: "array", items: { type: "string" } },
    checklist: {
      type: "object",
      additionalProperties: false,
      required: [
        "checkedEveryCandidate",
        "checkedPageImage",
        "checkedFalsePositiveRoutes",
        "checkedWrongGrades",
        "checkedMalformedOcr",
        "checkedMissingRows",
        "checkedPlaceholderRows",
        "notes"
      ],
      properties: {
        checkedEveryCandidate: { type: "boolean" },
        checkedPageImage: { type: "boolean" },
        checkedFalsePositiveRoutes: { type: "boolean" },
        checkedWrongGrades: { type: "boolean" },
        checkedMalformedOcr: { type: "boolean" },
        checkedMissingRows: { type: "boolean" },
        checkedPlaceholderRows: { type: "boolean" },
        notes: { type: "array", items: { type: "string" } }
      }
    },
    confidence: { type: "number", minimum: 0, maximum: 1 },
    warnings: { type: "array", items: { type: "string" } }
  }
};

function runtimeReviewPrompt(request: RuntimeReviewRequest): string {
  const deterministicCandidates = request.deterministicCandidates.map((candidate) => ({
    id: candidate.id,
    entityType: candidate.entityType,
    displayName: candidate.displayName,
    confidence: candidate.confidence,
    rawPayload: candidate.rawPayload,
    normalizedPayload: candidate.normalizedPayload,
    sourceCitations: candidate.sourceCitations
  }));

  return [
    "Review the deterministic climbing-guide extraction for this source page.",
    "Assess what the deterministic path did well, what it likely missed or normalized incorrectly, and what parser rules would improve it.",
    "Be adversarial: a page must not pass just because candidates exist. Look for prose falsely parsed as routes, project rows with protection counts parsed as grades, malformed OCR names, placeholder/unnamed inflation, missing grades, and missing table rows.",
    "Audit every deterministic candidate listed. If you cannot inspect every candidate, set passRecommendation to pass_with_manual_review and set checklist.checkedEveryCandidate=false.",
    "Use passRecommendation=pass only when every listed candidate is plausible, required fields are present, OCR/table parsing looks clean, and no manual correction is needed. Use fail for high-confidence parser defects. Use pass_with_manual_review for uncertain or low-confidence pages.",
    "Do not create canonical records. Do not invent facts that are not supported by the source text or visible page image.",
    "Every finding must include evidenceText from the source or a concise description of the visual evidence.",
    "Only include suggestedValue when it is a valid candidate-payload-v1 object and is supported by evidence.",
    "Use deterministicFeedback for repeatable parser improvements, not one-off data fixes.",
    `Source context: sourceDocumentId=${request.sourceDocumentId}, sourcePageId=${request.sourcePageId}, page=${request.pageNumber}, deterministicParserVersion=${request.deterministicParserVersion}`,
    request.reviewReasons.length ? `Review reasons:\n${request.reviewReasons.map((reason) => `- ${reason}`).join("\n")}` : null,
    `Deterministic candidate count: ${deterministicCandidates.length}`,
    `Deterministic candidates, complete list:\n${JSON.stringify(deterministicCandidates, null, 2)}`,
    request.pageArtifact ? `Page artifact:\n${JSON.stringify(request.pageArtifact, null, 2).slice(0, 6000)}` : null,
    request.text ? `Page text:\n${request.text}` : "No page text was available."
  ]
    .filter(Boolean)
    .join("\n\n");
}

export class OpenAiRuntimeReviewer implements RuntimeReviewer {
  constructor(
    private readonly apiKey: string,
    private readonly model: string,
    private readonly pricing: OpenAiPricingSettings
  ) {}

  async review(request: RuntimeReviewRequest): Promise<RuntimeReviewResult> {
    const parsedRequest = RuntimeReviewRequestSchema.parse(request);
    const userContent: Array<Record<string, unknown>> = [
      {
        type: "input_text",
        text: runtimeReviewPrompt(parsedRequest)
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
                text: "You are a conservative reviewer for deterministic climbing guide extraction. Return structured critiques with citations and parser feedback only."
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
            name: "climbing_runtime_review",
            strict: false,
            schema: openAiRuntimeReviewJsonSchema
          }
        },
        store: false
      })
    });

    if (!response.ok) {
      const body = await response.text();
      throw new Error(`OpenAI runtime review failed: ${response.status} ${response.statusText}: ${body}`);
    }

    const rawResponse = (await response.json()) as unknown;
    const text = extractResponseText(rawResponse);
    if (!text) {
      throw new Error("OpenAI runtime review response did not contain output text.");
    }

    const parsed = JSON.parse(text) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("OpenAI runtime review response was not a JSON object.");
    }
    const usage = openAiUsageMetadata({ response: rawResponse, configuredModel: this.model, pricing: this.pricing });

    return RuntimeReviewResultSchema.parse({
      provider: "openai",
      model: this.model,
      promptVersion: "climbing-runtime-review-v1",
      ...(usage ? { usage } : {}),
      ...(parsed as Record<string, unknown>)
    });
  }
}

export function createRuntimeReviewer(settings: RuntimeSettings["llm"]): RuntimeReviewer {
  switch (settings.provider) {
    case "openai":
      if (!settings.openAiApiKey) {
        return new ProviderNotConfiguredRuntimeReviewer("openai");
      }
      return new OpenAiRuntimeReviewer(settings.openAiApiKey, settings.openAiModel, settings.openAiPricing);
    case "gemini":
    case "anthropic":
      return new ProviderNotConfiguredRuntimeReviewer(settings.provider);
    case "disabled":
    default:
      return new DisabledRuntimeReviewer();
  }
}
