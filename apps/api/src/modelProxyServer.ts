import { randomUUID, timingSafeEqual, type KeyObject } from "node:crypto";
import Fastify, { LogController, type FastifyInstance, type FastifyReply, type FastifyRequest } from "fastify";
import type { Pool } from "pg";
import { z } from "zod";
import { ModelBudgetError, ModelBudgetStore, ModelWorkloadSchema } from "./modelBudgetStore.js";
import { decryptModelCredential, ModelCredentialEnvelopeSchema } from "./modelCredentialCrypto.js";
import {
  requireEffectiveModelPriceCatalog,
  reserveWorstCaseMicroEur,
  settleUsageMicroEur,
  type LoadedModelPriceCatalog,
  type MeteredModel,
  type TerminalModelUsage
} from "./modelPriceCatalog.js";

const REQUIRED_MODELS = ["gpt-5.6-luna", "gpt-5.6-sol"] as const;
const MAX_UPSTREAM_RESPONSE_BYTES = 16 * 1024 * 1024;
const HOSTED_CONTEXT_TOOL_TYPES = new Set([
  "code_interpreter",
  "computer_use",
  "computer_use_preview",
  "file_search",
  "image_generation",
  "mcp",
  "web_search",
  "web_search_preview"
]);

export function unsupportedExternalModelContextPath(value: unknown): Array<string | number> | null {
  const pending: Array<{ value: unknown; path: Array<string | number> }> = [{ value, path: [] }];
  const seen = new WeakSet<object>();
  while (pending.length) {
    const current = pending.pop()!;
    if (!current.value || typeof current.value !== "object") continue;
    if (seen.has(current.value)) continue;
    seen.add(current.value);
    if (Array.isArray(current.value)) {
      current.value.forEach((item, index) => pending.push({
        value: item,
        path: [...current.path, index]
      }));
      continue;
    }
    const record = current.value as Record<string, unknown>;
    if (typeof record.type === "string" && HOSTED_CONTEXT_TOOL_TYPES.has(record.type)) {
      return [...current.path, "type"];
    }
    for (const [key, item] of Object.entries(record)) {
      const path = [...current.path, key];
      if ((key === "file_id" || key === "file_url") && typeof item === "string") return path;
      if (key === "image_url" && typeof item === "string" && !item.startsWith("data:image/")) {
        return path;
      }
      pending.push({ value: item, path });
    }
  }
  return null;
}

const ValidationBodySchema = z.object({ envelope: ModelCredentialEnvelopeSchema }).strict();
const ResponsesBodySchema = z.object({
  model: z.enum(REQUIRED_MODELS),
  max_output_tokens: z.number().int().positive().optional(),
  stream: z.boolean().optional(),
  service_tier: z.literal("default").optional(),
  store: z.literal(false).optional(),
  background: z.literal(false).optional(),
  previous_response_id: z.never().optional(),
  conversation: z.never().optional(),
  prompt: z.never().optional()
}).passthrough().superRefine((body, context) => {
  const unsupportedPath = unsupportedExternalModelContextPath(body);
  if (unsupportedPath) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: unsupportedPath,
      message: "server-hosted or remotely referenced context is outside the metered request boundary"
    });
  }
});

interface ProxyOptions {
  database: Pool;
  recipientPrivateKey: KeyObject | string | Buffer;
  controlToken: string;
  clientToken: string;
  loadPriceCatalog: () => Promise<LoadedModelPriceCatalog>;
  openAiOrigin?: string;
  upstreamTimeoutMs?: number;
  fetcher?: typeof fetch;
}

interface ParsedUsage {
  responseId: string | null;
  usage: TerminalModelUsage | null;
  rawUsage: Buffer;
}

function sameToken(provided: string | undefined, expected: string): boolean {
  if (!provided?.startsWith("Bearer ")) return false;
  const value = Buffer.from(provided.slice(7), "utf8");
  const wanted = Buffer.from(expected, "utf8");
  return value.length === wanted.length && timingSafeEqual(value, wanted);
}

function requireToken(request: FastifyRequest, expected: string): void {
  if (!sameToken(request.headers.authorization, expected)) {
    throw Object.assign(new Error("Internal proxy authorization failed."), { statusCode: 401 });
  }
}

function usageFromObject(value: unknown): ParsedUsage | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  const response = record.response && typeof record.response === "object" && !Array.isArray(record.response)
    ? record.response as Record<string, unknown>
    : record;
  const usage = response.usage;
  if (!usage || typeof usage !== "object" || Array.isArray(usage)) return null;
  const usageRecord = usage as Record<string, unknown>;
  const inputDetails = usageRecord.input_tokens_details && typeof usageRecord.input_tokens_details === "object"
    ? usageRecord.input_tokens_details as Record<string, unknown>
    : {};
  const outputDetails = usageRecord.output_tokens_details && typeof usageRecord.output_tokens_details === "object"
    ? usageRecord.output_tokens_details as Record<string, unknown>
    : {};
  const nonnegative = (candidate: unknown): number | null => (
    Number.isSafeInteger(candidate) && (candidate as number) >= 0 ? candidate as number : null
  );
  const inputTokens = nonnegative(usageRecord.input_tokens);
  const outputTokens = nonnegative(usageRecord.output_tokens);
  const cachedInputTokens = nonnegative(inputDetails.cached_tokens) ?? 0;
  const cacheWriteTokens = nonnegative(inputDetails.cache_write_tokens) ?? 0;
  const reasoningTokens = nonnegative(outputDetails.reasoning_tokens) ?? 0;
  if (inputTokens === null || outputTokens === null
    || cachedInputTokens + cacheWriteTokens > inputTokens) return null;
  const responseId = typeof response.id === "string" && response.id.length <= 200 ? response.id : null;
  return {
    responseId,
    usage: { inputTokens, cachedInputTokens, cacheWriteTokens, outputTokens, reasoningTokens },
    rawUsage: Buffer.from(JSON.stringify(usageRecord), "utf8")
  };
}

export function parseTerminalUsage(bytes: Buffer, contentType: string | null): ParsedUsage {
  if (contentType?.includes("text/event-stream")) {
    let terminal: ParsedUsage | null = null;
    for (const line of bytes.toString("utf8").split(/\r?\n/u)) {
      if (!line.startsWith("data:")) continue;
      const data = line.slice(5).trim();
      if (!data || data === "[DONE]") continue;
      try {
        const event: unknown = JSON.parse(data);
        const type = event && typeof event === "object" && "type" in event
          ? (event as { type?: unknown }).type
          : undefined;
        if (type === "response.completed" || type === "response.incomplete" || type === "response.failed") {
          terminal = usageFromObject(event) ?? terminal;
        }
      } catch {
        // A malformed event means terminal usage cannot be proven. Settlement
        // deliberately consumes the full reservation in that case.
      }
    }
    return terminal ?? { responseId: null, usage: null, rawUsage: Buffer.from("missing-terminal-usage") };
  }
  try {
    return usageFromObject(JSON.parse(bytes.toString("utf8")))
      ?? { responseId: null, usage: null, rawUsage: Buffer.from("missing-terminal-usage") };
  } catch {
    return { responseId: null, usage: null, rawUsage: Buffer.from("invalid-terminal-usage") };
  }
}

async function boundedBody(response: Response): Promise<Buffer> {
  if (!response.body) return Buffer.alloc(0);
  const chunks: Buffer[] = [];
  let size = 0;
  const reader = response.body.getReader();
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      const bytes = Buffer.from(next.value);
      size += bytes.length;
      if (size > MAX_UPSTREAM_RESPONSE_BYTES) {
        await reader.cancel().catch(() => undefined);
        throw new Error("OpenAI response exceeded the metering boundary.");
      }
      chunks.push(bytes);
    }
  } finally {
    reader.releaseLock();
  }
  return Buffer.concat(chunks);
}

async function validateOpenAiCredential(input: {
  secret: Buffer;
  openAiOrigin: string;
  timeoutMs: number;
  fetcher: typeof fetch;
}): Promise<{ valid: boolean; code: string }> {
  const credential = input.secret.toString("utf8");
  try {
    for (const model of REQUIRED_MODELS) {
      const response = await input.fetcher(`${input.openAiOrigin}/v1/models/${model}`, {
        method: "GET",
        headers: { authorization: `Bearer ${credential}`, accept: "application/json" },
        redirect: "error",
        signal: AbortSignal.timeout(input.timeoutMs)
      });
      if (response.status === 401 || response.status === 403) {
        return { valid: false, code: "credential_rejected" };
      }
      if (response.status === 404) return { valid: false, code: "model_access_missing" };
      if (!response.ok) return { valid: false, code: "upstream_unavailable" };
      const modelBytes = await boundedBody(response);
      let modelRecord: unknown = null;
      try {
        modelRecord = JSON.parse(modelBytes.toString("utf8")) as unknown;
      } catch {
        // An invalid discovery response cannot prove model access.
      }
      if (!modelRecord || typeof modelRecord !== "object"
        || (modelRecord as { id?: unknown }).id !== model) {
        return { valid: false, code: "model_access_missing" };
      }
    }
    return { valid: true, code: "validated" };
  } catch {
    return { valid: false, code: "upstream_unavailable" };
  }
}

function safeProxyError(error: unknown, reply: FastifyReply): FastifyReply {
  if (error instanceof ModelBudgetError) {
    return reply.code(error.statusCode).send({ error: error.code, message: error.message });
  }
  if (error && typeof error === "object" && "statusCode" in error
    && (error as { statusCode?: unknown }).statusCode === 401) {
    return reply.code(401).send({ error: "internal_authorization_failed" });
  }
  if (error instanceof z.ZodError) {
    return reply.code(400).send({ error: "invalid_model_request", issues: error.issues });
  }
  return reply.code(502).send({
    error: "model_proxy_failed",
    message: "The metered model request could not be completed."
  });
}

export function buildModelProxyApp(options: ProxyOptions): FastifyInstance {
  const app = Fastify({
    logger: true,
    logController: new LogController({ disableRequestLogging: true }),
    bodyLimit: 8 * 1024 * 1024
  });
  const budget = new ModelBudgetStore(options.database);
  const fetcher = options.fetcher ?? fetch;
  const openAiOrigin = options.openAiOrigin ?? "https://api.openai.com";
  const timeoutMs = options.upstreamTimeoutMs ?? 15 * 60_000;

  app.addHook("onReady", async () => {
    await budget.settleAbandoned();
  });

  app.get("/health/live", async () => ({ ok: true }));
  app.get("/health/ready", async (_request, reply) => {
    try {
      const catalog = await options.loadPriceCatalog();
      requireEffectiveModelPriceCatalog(catalog);
      const state = await options.database.query<{ ready: boolean }>(`
        SELECT NOT paused AND active_credential_version_id IS NOT NULL AS ready
          FROM model_provider_state WHERE provider = 'openai'
      `);
      return state.rows[0]?.ready
        ? { ok: true }
        : reply.code(503).send({ ok: false, reason: "model_access_not_active" });
    } catch {
      return reply.code(503).send({ ok: false, reason: "model_proxy_not_ready" });
    }
  });

  app.post("/internal/model-credentials/openai/validate", async (request, reply) => {
    try {
      requireToken(request, options.controlToken);
      const body = ValidationBodySchema.parse(request.body);
      let secret: Buffer;
      try {
        secret = decryptModelCredential(body.envelope, options.recipientPrivateKey);
      } catch {
        return reply.code(422).send({ valid: false, code: "invalid_envelope" });
      }
      try {
        return await validateOpenAiCredential({ secret, openAiOrigin, timeoutMs, fetcher });
      } finally {
        secret.fill(0);
      }
    } catch (error) {
      return safeProxyError(error, reply);
    }
  });

  app.post("/v1/responses", async (request, reply) => {
    let reservationId: string | undefined;
    try {
      requireToken(request, options.clientToken);
      const workload = ModelWorkloadSchema.parse(request.headers["x-rockingest-workload"]);
      const runId = z.string().trim().min(1).max(200).parse(request.headers["x-rockingest-run-id"]);
      const requestIdHeader = request.headers["x-rockingest-request-id"];
      const requestId = requestIdHeader === undefined
        ? randomUUID()
        : z.string().uuid().parse(requestIdHeader);
      const body = ResponsesBodySchema.parse(request.body);
      const expected = workload === "parser_patch"
        ? { model: "gpt-5.6-sol" as const, maxOutputTokens: 16_000 }
        : { model: "gpt-5.6-luna" as const, maxOutputTokens: 8_000 };
      if (body.model !== expected.model
        || (body.max_output_tokens !== undefined && body.max_output_tokens > expected.maxOutputTokens)) {
        throw new ModelBudgetError(
          "model_assignment_invalid",
          "The requested model or output cap does not match the workload assignment.",
          409
        );
      }
      const upstreamBody = {
        ...body,
        model: expected.model,
        max_output_tokens: body.max_output_tokens ?? expected.maxOutputTokens,
        service_tier: "default" as const,
        store: false,
        background: false
      };
      const serializedBody = JSON.stringify(upstreamBody);
      // Byte length is an upper bound for BPE tokens in a fully self-contained
      // request. The fixed allowance covers protocol-generated special tokens.
      const reservedInputTokens = Buffer.byteLength(serializedBody, "utf8") + 2_048;
      const catalog = await options.loadPriceCatalog();
      requireEffectiveModelPriceCatalog(catalog);
      const reservedCostMicroEur = reserveWorstCaseMicroEur({
        catalog: catalog.catalog,
        model: expected.model,
        inputTokens: reservedInputTokens,
        maxOutputTokens: expected.maxOutputTokens
      });
      const reservation = await budget.reserve({
        requestId,
        workload,
        runId,
        model: expected.model,
        inputTokens: reservedInputTokens,
        maxOutputTokens: expected.maxOutputTokens,
        reservedCostMicroEur,
        priceCatalog: catalog
      });
      reservationId = reservation.reservationId;
      const secret = decryptModelCredential(reservation.credentialEnvelope, options.recipientPrivateKey);
      let response: Response;
      try {
        response = await fetcher(`${openAiOrigin}/v1/responses`, {
          method: "POST",
          headers: {
            authorization: `Bearer ${secret.toString("utf8")}`,
            accept: body.stream ? "text/event-stream" : "application/json",
            "content-type": "application/json"
          },
          body: serializedBody,
          redirect: "error",
          signal: AbortSignal.timeout(timeoutMs)
        });
      } finally {
        secret.fill(0);
      }
      const responseBytes = await boundedBody(response);
      const contentType = response.headers.get("content-type");
      const terminal = parseTerminalUsage(responseBytes, contentType);
      const settledCost = terminal.usage
        ? settleUsageMicroEur({ catalog: catalog.catalog, model: expected.model, usage: terminal.usage })
        : null;
      await budget.settle({
        reservationId,
        responseId: terminal.responseId,
        usage: terminal.usage,
        settledCostMicroEur: settledCost,
        rawUsageBytes: terminal.rawUsage
      });
      reservationId = undefined;
      reply.header("cache-control", "no-store");
      const upstreamRequestId = response.headers.get("x-request-id");
      if (upstreamRequestId) reply.header("x-openai-request-id", upstreamRequestId);
      if (!response.ok) {
        return reply.code(response.status >= 400 && response.status <= 499 ? response.status : 502).send({
          error: "model_upstream_rejected",
          message: "The upstream model request was rejected."
        });
      }
      reply.code(response.status);
      if (contentType) reply.header("content-type", contentType);
      return reply.send(responseBytes);
    } catch (error) {
      if (reservationId) {
        await budget.settle({
          reservationId,
          responseId: null,
          usage: null,
          settledCostMicroEur: null,
          rawUsageBytes: Buffer.from("request-failed-without-terminal-usage")
        }).catch(() => undefined);
      }
      return safeProxyError(error, reply);
    }
  });

  return app;
}

export const modelProxyInternals = {
  sameToken,
  usageFromObject,
  validateOpenAiCredential,
  parseResponsesBody: (value: unknown) => ResponsesBodySchema.parse(value)
};
