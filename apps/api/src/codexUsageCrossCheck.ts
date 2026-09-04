import { createHash } from "node:crypto";
import type { Pool } from "pg";

export interface CodexUsage {
  inputTokens: number;
  cachedInputTokens: number;
  outputTokens: number;
}

export type CodexUsageComparison =
  | "matched"
  | "mismatch"
  | "codex_usage_missing"
  | "proxy_usage_missing"
  | "proxy_usage_uncertain";

function nonnegativeInteger(value: unknown): number | null {
  return Number.isSafeInteger(value) && (value as number) >= 0 ? value as number : null;
}

export function parseCodexJsonlUsage(jsonl: string): CodexUsage | null {
  let terminal: CodexUsage | null = null;
  for (const rawLine of jsonl.split(/\r?\n/u)) {
    const line = rawLine.trim();
    if (!line) continue;
    let value: unknown;
    try {
      value = JSON.parse(line);
    } catch {
      return null;
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) continue;
    const event = value as Record<string, unknown>;
    if (event.type !== "turn.completed") continue;
    const rawUsage = event.usage;
    if (!rawUsage || typeof rawUsage !== "object" || Array.isArray(rawUsage)) return null;
    const usage = rawUsage as Record<string, unknown>;
    const inputTokens = nonnegativeInteger(usage.input_tokens);
    const cachedInputTokens = nonnegativeInteger(usage.cached_input_tokens) ?? 0;
    const outputTokens = nonnegativeInteger(usage.output_tokens);
    if (inputTokens === null || outputTokens === null || cachedInputTokens > inputTokens) return null;
    terminal = { inputTokens, cachedInputTokens, outputTokens };
  }
  return terminal;
}

export async function recordCodexUsageCrossCheck(input: {
  database: Pool;
  workload: "runtime_review" | "candidate_review" | "parser_patch";
  runId: string;
  model: "gpt-5.6-luna" | "gpt-5.6-sol";
  jsonl: string;
}): Promise<CodexUsageComparison> {
  const codex = parseCodexJsonlUsage(input.jsonl);
  const result = await input.database.query<{
    requestCount: number | string;
    uncertainCount: number | string;
    inputTokens: number | string | null;
    cachedInputTokens: number | string | null;
    outputTokens: number | string | null;
  }>(`
    SELECT count(*)::integer AS "requestCount",
           count(*) FILTER (WHERE status = 'uncertain')::integer AS "uncertainCount",
           sum(input_tokens) AS "inputTokens",
           sum(cached_input_tokens) AS "cachedInputTokens",
           sum(output_tokens) AS "outputTokens"
      FROM model_usage_reservations
     WHERE workload = $1 AND run_id = $2 AND model = $3
  `, [input.workload, input.runId, input.model]);
  const proxy = result.rows[0];
  const requestCount = Number(proxy?.requestCount ?? 0);
  const uncertainCount = Number(proxy?.uncertainCount ?? 0);
  const proxyInput = proxy?.inputTokens === null || proxy?.inputTokens === undefined
    ? null : Number(proxy.inputTokens);
  const proxyCached = proxy?.cachedInputTokens === null || proxy?.cachedInputTokens === undefined
    ? null : Number(proxy.cachedInputTokens);
  const proxyOutput = proxy?.outputTokens === null || proxy?.outputTokens === undefined
    ? null : Number(proxy.outputTokens);
  let status: CodexUsageComparison;
  if (!codex) status = "codex_usage_missing";
  else if (requestCount === 0) status = "proxy_usage_missing";
  else if (uncertainCount > 0 || proxyInput === null || proxyCached === null || proxyOutput === null) {
    status = "proxy_usage_uncertain";
  } else if (
    codex.inputTokens === proxyInput
    && codex.cachedInputTokens === proxyCached
    && codex.outputTokens === proxyOutput
  ) status = "matched";
  else status = "mismatch";

  await input.database.query(`
    INSERT INTO codex_usage_cross_checks (
      workload, run_id, model, codex_cli_version,
      codex_input_tokens, codex_cached_input_tokens, codex_output_tokens,
      proxy_input_tokens, proxy_cached_input_tokens, proxy_output_tokens,
      proxy_request_count, comparison_status, jsonl_sha256
    ) VALUES ($1, $2, $3, '0.152.1', $4, $5, $6, $7, $8, $9, $10, $11, $12)
  `, [
    input.workload,
    input.runId,
    input.model,
    codex?.inputTokens ?? null,
    codex?.cachedInputTokens ?? null,
    codex?.outputTokens ?? null,
    proxyInput,
    proxyCached,
    proxyOutput,
    requestCount,
    status,
    createHash("sha256").update(input.jsonl, "utf8").digest("hex")
  ]);
  return status;
}
