import {
  StructuredExtractionRequestSchema,
  StructuredExtractionResultSchema,
  type StructuredExtractionRequest,
  type StructuredExtractionResult
} from "@climbing-guide/core";
import { config } from "../config.js";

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

export function createStructuredExtractor(): StructuredExtractor {
  switch (config.LLM_PROVIDER) {
    case "openai":
    case "gemini":
    case "anthropic":
      return new ProviderNotConfiguredExtractor(config.LLM_PROVIDER);
    case "disabled":
    default:
      return new DisabledStructuredExtractor();
  }
}

