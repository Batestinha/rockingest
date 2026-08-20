import type { LlmEstimatedCost, LlmUsageMetadata, LlmUsageTokens } from "@topomare/rockingest-core";
import type { OpenAiPricingSettings } from "../runtimeSettings.js";

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function integer(value: unknown): number | undefined {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : undefined;
}

function nonnegative(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function stringValue(value: unknown): string | undefined {
  return typeof value === "string" && value.trim().length > 0 ? value : undefined;
}

function createdAtIso(value: unknown): string | undefined {
  const timestamp = integer(value);
  return timestamp === undefined ? undefined : new Date(timestamp * 1000).toISOString();
}

function tokenUsage(rawUsage: Record<string, unknown>): LlmUsageTokens {
  const inputDetails = record(rawUsage.input_tokens_details);
  const outputDetails = record(rawUsage.output_tokens_details);
  const inputTokens = integer(rawUsage.input_tokens);
  const cachedInputTokens = integer(inputDetails?.cached_tokens);
  const outputTokens = integer(rawUsage.output_tokens);
  const reasoningTokens = integer(outputDetails?.reasoning_tokens);
  const totalTokens = integer(rawUsage.total_tokens);
  return {
    ...(inputTokens !== undefined ? { inputTokens } : {}),
    ...(cachedInputTokens !== undefined ? { cachedInputTokens } : {}),
    ...(outputTokens !== undefined ? { outputTokens } : {}),
    ...(reasoningTokens !== undefined ? { reasoningTokens } : {}),
    ...(totalTokens !== undefined ? { totalTokens } : {}),
    rawUsage
  };
}

export function estimateOpenAiCost(
  tokens: LlmUsageTokens,
  pricing: OpenAiPricingSettings
): LlmEstimatedCost | undefined {
  const inputRate = nonnegative(pricing.inputCostPerMillionTokens);
  const outputRate = nonnegative(pricing.outputCostPerMillionTokens);
  if (inputRate === undefined || outputRate === undefined) {
    return undefined;
  }

  const cachedInputRate = nonnegative(pricing.cachedInputCostPerMillionTokens) ?? inputRate;
  const inputTokens = tokens.inputTokens ?? 0;
  const cachedInputTokens = Math.min(tokens.cachedInputTokens ?? 0, inputTokens);
  const uncachedInputTokens = Math.max(0, inputTokens - cachedInputTokens);
  const outputTokens = tokens.outputTokens ?? 0;
  const inputCost = (uncachedInputTokens / 1_000_000) * inputRate;
  const cachedInputCost = (cachedInputTokens / 1_000_000) * cachedInputRate;
  const outputCost = (outputTokens / 1_000_000) * outputRate;

  return {
    currency: pricing.currency || "usd",
    inputCost,
    cachedInputCost,
    outputCost,
    totalCost: inputCost + cachedInputCost + outputCost,
    pricingSnapshot: {
      currency: pricing.currency || "usd",
      inputCostPerMillionTokens: inputRate,
      cachedInputCostPerMillionTokens: cachedInputRate,
      outputCostPerMillionTokens: outputRate
    }
  };
}

export function openAiUsageMetadata(input: {
  response: unknown;
  configuredModel: string;
  pricing: OpenAiPricingSettings;
}): LlmUsageMetadata | undefined {
  const response = record(input.response);
  const usage = record(response?.usage);
  if (!response || !usage) {
    return undefined;
  }

  const tokens = tokenUsage(usage);
  const responseId = stringValue(response.id);
  const serviceTier = stringValue(response.service_tier);
  const createdAt = createdAtIso(response.created_at);
  const estimatedCost = estimateOpenAiCost(tokens, input.pricing);
  return {
    provider: "openai",
    model: stringValue(response.model) ?? input.configuredModel,
    ...(responseId ? { responseId } : {}),
    ...(serviceTier ? { serviceTier } : {}),
    ...(createdAt ? { createdAt } : {}),
    tokens,
    ...(estimatedCost ? { estimatedCost } : {})
  };
}
