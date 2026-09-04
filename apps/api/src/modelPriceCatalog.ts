import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { z } from "zod";

const RateSchema = z.number().finite().positive();
const IsoTimestampSchema = z.string().datetime({ offset: true });
const LunaRateSchema = z.object({
  inputUsdPerMillionTokens: z.literal(0.2),
  cachedInputUsdPerMillionTokens: z.literal(0.02),
  outputUsdPerMillionTokens: z.literal(1.2)
}).strict();
const SolRateSchema = z.object({
  inputUsdPerMillionTokens: z.literal(4),
  cachedInputUsdPerMillionTokens: z.literal(0.4),
  outputUsdPerMillionTokens: z.literal(20)
}).strict();

export const ModelPriceCatalogSchema = z.object({
  schemaVersion: z.literal("rockingest.model-price-catalog.v1"),
  version: z.string().regex(/^\d{4}-\d{2}-\d{2}\.[1-9][0-9]*$/u),
  effectiveFrom: IsoTimestampSchema,
  validUntil: IsoTimestampSchema,
  currency: z.literal("USD"),
  officialPricingSources: z.tuple([
    z.literal("https://developers.openai.com/api/docs/models/gpt-5.6-luna"),
    z.literal("https://developers.openai.com/api/docs/models/gpt-5.6-sol")
  ]),
  fx: z.object({
    source: z.literal(
      "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
    ),
    observedAt: IsoTimestampSchema,
    eurPerUsd: RateSchema,
    marginBasisPoints: z.number().int().min(1000).max(5000)
  }).strict(),
  longContext: z.object({
    inputTokenThreshold: z.literal(272000),
    inputMultiplier: z.literal(2),
    outputMultiplier: z.literal(1.5)
  }).strict(),
  cacheWriteInputMultiplier: z.literal(1.25),
  models: z.object({
    "gpt-5.6-luna": LunaRateSchema,
    "gpt-5.6-sol": SolRateSchema
  }).strict()
}).strict().superRefine((catalog, context) => {
  const effectiveFrom = Date.parse(catalog.effectiveFrom);
  const validUntil = Date.parse(catalog.validUntil);
  const fxObservedAt = Date.parse(catalog.fx.observedAt);
  if (effectiveFrom >= validUntil) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: "price catalog validity window is empty" });
  }
  if (validUntil - effectiveFrom > 31 * 24 * 60 * 60 * 1000) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: "price catalog validity exceeds 31 days" });
  }
  if (fxObservedAt > effectiveFrom) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: "FX observation postdates the price catalog" });
  }
  if (effectiveFrom - fxObservedAt > 24 * 60 * 60 * 1000) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: "FX observation is stale at catalog activation" });
  }
});

export type ModelPriceCatalog = z.infer<typeof ModelPriceCatalogSchema>;
export type MeteredModel = keyof ModelPriceCatalog["models"];

export interface LoadedModelPriceCatalog {
  catalog: ModelPriceCatalog;
  sha256: string;
}

export function parseModelPriceCatalog(
  bytes: Buffer,
  expectedSha256?: string
): LoadedModelPriceCatalog {
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  if (expectedSha256 !== undefined && sha256 !== expectedSha256) {
    throw new Error("Model price catalog digest does not match the signed release inventory.");
  }
  const catalog = ModelPriceCatalogSchema.parse(JSON.parse(bytes.toString("utf8")));
  return { catalog, sha256 };
}

export async function loadModelPriceCatalog(
  path: string,
  expectedSha256?: string
): Promise<LoadedModelPriceCatalog> {
  return parseModelPriceCatalog(await readFile(path), expectedSha256);
}

export function requireEffectiveModelPriceCatalog(
  loaded: LoadedModelPriceCatalog,
  now = new Date()
): void {
  const instant = now.getTime();
  if (instant < Date.parse(loaded.catalog.effectiveFrom)) {
    throw new Error("Model price catalog is not effective yet.");
  }
  if (instant >= Date.parse(loaded.catalog.validUntil)) {
    throw new Error("Model price catalog is stale.");
  }
}

function multipliers(catalog: ModelPriceCatalog, inputTokens: number): {
  input: number;
  output: number;
} {
  return inputTokens > catalog.longContext.inputTokenThreshold
    ? { input: catalog.longContext.inputMultiplier, output: catalog.longContext.outputMultiplier }
    : { input: 1, output: 1 };
}

function euroMicroAmount(catalog: ModelPriceCatalog, usdAmount: number): number {
  const margin = 1 + catalog.fx.marginBasisPoints / 10_000;
  const amount = Math.ceil(usdAmount * catalog.fx.eurPerUsd * margin * 1_000_000);
  if (!Number.isSafeInteger(amount) || amount < 0) {
    throw new Error("Calculated model cost exceeds the supported ledger range.");
  }
  return amount;
}

export function reserveWorstCaseMicroEur(input: {
  catalog: ModelPriceCatalog;
  model: MeteredModel;
  inputTokens: number;
  maxOutputTokens: number;
}): number {
  const { catalog, model, inputTokens, maxOutputTokens } = input;
  if (!Number.isSafeInteger(inputTokens) || inputTokens < 0
    || !Number.isSafeInteger(maxOutputTokens) || maxOutputTokens <= 0) {
    throw new Error("Invalid reservation token bounds.");
  }
  const rate = catalog.models[model];
  const multiplier = multipliers(catalog, inputTokens);
  // Explicit cache writes cost more than ordinary input. Reserving the greater
  // rate is deliberately stricter than assuming a cache hit or plain input.
  const inputRate = rate.inputUsdPerMillionTokens * catalog.cacheWriteInputMultiplier;
  const usd = (
    inputTokens * inputRate * multiplier.input
    + maxOutputTokens * rate.outputUsdPerMillionTokens * multiplier.output
  ) / 1_000_000;
  return Math.max(1, euroMicroAmount(catalog, usd));
}

export interface TerminalModelUsage {
  inputTokens: number;
  cachedInputTokens: number;
  cacheWriteTokens: number;
  outputTokens: number;
  reasoningTokens: number;
}

export function settleUsageMicroEur(input: {
  catalog: ModelPriceCatalog;
  model: MeteredModel;
  usage: TerminalModelUsage;
}): number {
  const { catalog, model, usage } = input;
  for (const value of Object.values(usage)) {
    if (!Number.isSafeInteger(value) || value < 0) throw new Error("Invalid terminal usage.");
  }
  if (usage.cachedInputTokens + usage.cacheWriteTokens > usage.inputTokens) {
    throw new Error("Terminal input token classes are inconsistent.");
  }
  const rate = catalog.models[model];
  const multiplier = multipliers(catalog, usage.inputTokens);
  const uncached = usage.inputTokens - usage.cachedInputTokens - usage.cacheWriteTokens;
  const usd = (
    uncached * rate.inputUsdPerMillionTokens * multiplier.input
    + usage.cachedInputTokens * rate.cachedInputUsdPerMillionTokens * multiplier.input
    + usage.cacheWriteTokens * rate.inputUsdPerMillionTokens
      * catalog.cacheWriteInputMultiplier * multiplier.input
    + usage.outputTokens * rate.outputUsdPerMillionTokens * multiplier.output
  ) / 1_000_000;
  return euroMicroAmount(catalog, usd);
}
