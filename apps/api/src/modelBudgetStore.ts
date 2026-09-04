import { createHash } from "node:crypto";
import type { Pool, PoolClient } from "pg";
import { z } from "zod";
import { ModelCredentialEnvelopeSchema, type ModelCredentialEnvelope } from "./modelCredentialCrypto.js";
import type { LoadedModelPriceCatalog, MeteredModel, TerminalModelUsage } from "./modelPriceCatalog.js";

export const ModelWorkloadSchema = z.enum(["runtime_review", "candidate_review", "parser_patch"]);
export type ModelWorkload = z.infer<typeof ModelWorkloadSchema>;

const DAILY_CEILING_MICRO_EUR = 20_000_000;
const MONTHLY_CEILING_MICRO_EUR = 200_000_000;
const ABANDONED_RESERVATION_AFTER_MINUTES = 35;
const ABANDONED_USAGE_SHA256 = createHash("sha256")
  .update("proxy-restarted-without-terminal-usage", "utf8")
  .digest("hex");

export class ModelBudgetError extends Error {
  constructor(
    readonly code:
      | "model_work_paused"
      | "model_assignment_invalid"
      | "daily_budget_exhausted"
      | "monthly_budget_exhausted"
      | "reservation_not_found",
    message: string,
    readonly statusCode: number
  ) {
    super(message);
  }
}

export function lisbonPeriodStarts(now = new Date()): { day: string; month: string } {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Lisbon",
    year: "numeric",
    month: "2-digit",
    day: "2-digit"
  }).formatToParts(now);
  const value = (type: Intl.DateTimeFormatPartTypes): string => {
    const found = parts.find((part) => part.type === type)?.value;
    if (!found) throw new Error(`Could not derive Lisbon ${type}.`);
    return found;
  };
  const year = value("year");
  const month = value("month");
  const day = value("day");
  return { day: `${year}-${month}-${day}`, month: `${year}-${month}-01` };
}

interface ReserveInput {
  requestId: string;
  workload: ModelWorkload;
  runId: string;
  model: MeteredModel;
  inputTokens: number;
  maxOutputTokens: number;
  reservedCostMicroEur: number;
  priceCatalog: LoadedModelPriceCatalog;
  now?: Date;
}

export interface ReservedModelRequest {
  reservationId: string;
  credentialVersionId: string;
  credentialEnvelope: ModelCredentialEnvelope;
  dayPeriodStart: string;
  monthPeriodStart: string;
}

interface LedgerRow {
  periodKind: "day" | "month";
  ceiling: string | number;
  reserved: string | number;
  spent: string | number;
}

async function transaction<T>(client: PoolClient, operation: () => Promise<T>): Promise<T> {
  await client.query("BEGIN");
  try {
    const result = await operation();
    await client.query("COMMIT");
    return result;
  } catch (error) {
    await client.query("ROLLBACK").catch(() => undefined);
    throw error;
  }
}

function number(value: string | number): number {
  const parsed = Number(value);
  if (!Number.isSafeInteger(parsed)) throw new Error("Model budget ledger value is outside the safe integer range.");
  return parsed;
}

export class ModelBudgetStore {
  constructor(private readonly database: Pool) {}

  private async settleAbandonedOnClient(client: PoolClient, now: Date): Promise<number> {
    const abandoned = await client.query<{
      id: string;
      reservedCost: string | number;
      day: string;
      month: string;
    }>(`
      SELECT id, reserved_cost_micro_eur AS "reservedCost",
             day_period_start::text AS day, month_period_start::text AS month
        FROM model_usage_reservations
       WHERE status = 'reserved'
         AND created_at <= $1::timestamptz - ($2::text || ' minutes')::interval
       ORDER BY created_at, id
       FOR UPDATE SKIP LOCKED
       LIMIT 100
    `, [now.toISOString(), String(ABANDONED_RESERVATION_AFTER_MINUTES)]);
    for (const reservation of abandoned.rows) {
      const reservedCost = number(reservation.reservedCost);
      await client.query(`
        SELECT period_kind
          FROM model_budget_ledgers
         WHERE (period_kind = 'day' AND period_start = $1)
            OR (period_kind = 'month' AND period_start = $2)
         ORDER BY period_kind
         FOR UPDATE
      `, [reservation.day, reservation.month]);
      await client.query(`
        UPDATE model_budget_ledgers
           SET reserved_micro_eur = reserved_micro_eur - $3,
               spent_micro_eur = spent_micro_eur + $3,
               updated_at = $4
         WHERE (period_kind = 'day' AND period_start = $1)
            OR (period_kind = 'month' AND period_start = $2)
      `, [reservation.day, reservation.month, reservedCost, now.toISOString()]);
      await client.query(`
        UPDATE model_usage_reservations
           SET response_id = NULL,
               settled_cost_micro_eur = reserved_cost_micro_eur,
               status = 'uncertain',
               raw_usage_sha256 = $2,
               settled_at = $3
         WHERE id = $1 AND status = 'reserved'
      `, [reservation.id, ABANDONED_USAGE_SHA256, now.toISOString()]);
    }
    return abandoned.rows.length;
  }

  async settleAbandoned(now = new Date()): Promise<number> {
    const client = await this.database.connect();
    try {
      return await transaction(client, () => this.settleAbandonedOnClient(client, now));
    } finally {
      client.release();
    }
  }

  async reserve(input: ReserveInput): Promise<ReservedModelRequest> {
    const requestId = z.string().uuid().parse(input.requestId);
    const workload = ModelWorkloadSchema.parse(input.workload);
    const runId = z.string().trim().min(1).max(200).parse(input.runId);
    if (!Number.isSafeInteger(input.inputTokens) || input.inputTokens < 0
      || !Number.isSafeInteger(input.maxOutputTokens) || input.maxOutputTokens <= 0
      || !Number.isSafeInteger(input.reservedCostMicroEur) || input.reservedCostMicroEur <= 0) {
      throw new Error("Invalid model reservation bounds.");
    }
    const periods = lisbonPeriodStarts(input.now);
    const client = await this.database.connect();
    try {
      return await transaction(client, async () => {
        await this.settleAbandonedOnClient(client, input.now ?? new Date());
        // The release-owned assignment table is trigger-immutable. A plain
        // read keeps the proxy role from needing unrelated UPDATE authority.
        const assignment = await client.query<{ model: string; maxOutputTokens: number }>(`
          SELECT model, max_output_tokens AS "maxOutputTokens"
            FROM model_workload_assignments
           WHERE workload = $1
        `, [workload]);
        const expected = assignment.rows[0];
        if (!expected || expected.model !== input.model || expected.maxOutputTokens !== input.maxOutputTokens) {
          throw new ModelBudgetError(
            "model_assignment_invalid",
            "The requested model or output cap does not match the release-owned workload assignment.",
            409
          );
        }

        const provider = await client.query<{
          paused: boolean;
          activeId: string | null;
          envelope: unknown;
        }>(`
          SELECT state.paused,
                 state.active_credential_version_id AS "activeId",
                 credential.ciphertext_envelope_json AS envelope
            FROM model_provider_state state
            LEFT JOIN model_credential_versions credential
              ON credential.id = state.active_credential_version_id
             AND credential.status = 'active'
           WHERE state.provider = 'openai'
           FOR UPDATE OF state
        `);
        const providerState = provider.rows[0];
        if (!providerState || providerState.paused || !providerState.activeId || !providerState.envelope) {
          throw new ModelBudgetError(
            "model_work_paused",
            "New model work is paused until a validated OpenAI credential is active.",
            503
          );
        }

        await client.query(`
          INSERT INTO model_budget_ledgers (period_kind, period_start, ceiling_micro_eur)
          VALUES ('day', $1, $3), ('month', $2, $4)
          ON CONFLICT (period_kind, period_start) DO NOTHING
        `, [periods.day, periods.month, DAILY_CEILING_MICRO_EUR, MONTHLY_CEILING_MICRO_EUR]);
        const ledgers = await client.query<LedgerRow>(`
          SELECT period_kind AS "periodKind", ceiling_micro_eur AS ceiling,
                 reserved_micro_eur AS reserved, spent_micro_eur AS spent
            FROM model_budget_ledgers
           WHERE (period_kind = 'day' AND period_start = $1)
              OR (period_kind = 'month' AND period_start = $2)
           ORDER BY period_kind
           FOR UPDATE
        `, [periods.day, periods.month]);
        for (const ledger of ledgers.rows) {
          if (number(ledger.reserved) + number(ledger.spent) + input.reservedCostMicroEur > number(ledger.ceiling)) {
            const daily = ledger.periodKind === "day";
            throw new ModelBudgetError(
              daily ? "daily_budget_exhausted" : "monthly_budget_exhausted",
              daily
                ? "The Europe/Lisbon calendar-day model budget is exhausted."
                : "The Europe/Lisbon calendar-month model budget is exhausted.",
              429
            );
          }
        }
        if (ledgers.rows.length !== 2) throw new Error("Model budget ledgers were not initialized.");
        await client.query(`
          UPDATE model_budget_ledgers
             SET reserved_micro_eur = reserved_micro_eur + $3, updated_at = now()
           WHERE (period_kind = 'day' AND period_start = $1)
              OR (period_kind = 'month' AND period_start = $2)
        `, [periods.day, periods.month, input.reservedCostMicroEur]);
        const inserted = await client.query<{ id: string }>(`
          INSERT INTO model_usage_reservations (
            request_id, workload, run_id, model, credential_version_id,
            price_catalog_version, price_catalog_sha256,
            reserved_input_tokens, reserved_output_tokens, reserved_cost_micro_eur,
            day_period_start, month_period_start
          ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
          RETURNING id
        `, [
          requestId,
          workload,
          runId,
          input.model,
          providerState.activeId,
          input.priceCatalog.catalog.version,
          input.priceCatalog.sha256,
          input.inputTokens,
          input.maxOutputTokens,
          input.reservedCostMicroEur,
          periods.day,
          periods.month
        ]);
        const reservationId = inserted.rows[0]?.id;
        if (!reservationId) throw new Error("Model reservation insert returned no identifier.");
        return {
          reservationId,
          credentialVersionId: providerState.activeId,
          credentialEnvelope: ModelCredentialEnvelopeSchema.parse(providerState.envelope),
          dayPeriodStart: periods.day,
          monthPeriodStart: periods.month
        };
      });
    } finally {
      client.release();
    }
  }

  async settle(input: {
    reservationId: string;
    responseId: string | null;
    usage: TerminalModelUsage | null;
    settledCostMicroEur: number | null;
    rawUsageBytes: Buffer;
  }): Promise<void> {
    const reservationId = z.string().uuid().parse(input.reservationId);
    const rawUsageSha256 = createHash("sha256").update(input.rawUsageBytes).digest("hex");
    const client = await this.database.connect();
    try {
      await transaction(client, async () => {
        const result = await client.query<{
          status: string;
          reservedCost: string | number;
          day: string;
          month: string;
        }>(`
          SELECT status, reserved_cost_micro_eur AS "reservedCost",
                 day_period_start::text AS day, month_period_start::text AS month
            FROM model_usage_reservations
           WHERE id = $1
           FOR UPDATE
        `, [reservationId]);
        const reservation = result.rows[0];
        if (!reservation) {
          throw new ModelBudgetError("reservation_not_found", "Model reservation was not found.", 500);
        }
        if (reservation.status !== "reserved") return;
        const reservedCost = number(reservation.reservedCost);
        const usageIsCertain = input.usage !== null
          && input.settledCostMicroEur !== null
          && Number.isSafeInteger(input.settledCostMicroEur)
          && input.settledCostMicroEur >= 0
          && input.settledCostMicroEur <= reservedCost;
        const charged = usageIsCertain ? input.settledCostMicroEur as number : reservedCost;
        const status = usageIsCertain ? "settled" : "uncertain";
        await client.query(`
          SELECT period_kind
            FROM model_budget_ledgers
           WHERE (period_kind = 'day' AND period_start = $1)
              OR (period_kind = 'month' AND period_start = $2)
           ORDER BY period_kind
           FOR UPDATE
        `, [reservation.day, reservation.month]);
        await client.query(`
          UPDATE model_budget_ledgers
             SET reserved_micro_eur = reserved_micro_eur - $3,
                 spent_micro_eur = spent_micro_eur + $4,
                 updated_at = now()
           WHERE (period_kind = 'day' AND period_start = $1)
              OR (period_kind = 'month' AND period_start = $2)
        `, [reservation.day, reservation.month, reservedCost, charged]);
        await client.query(`
          UPDATE model_usage_reservations
             SET response_id = $2,
                 input_tokens = $3,
                 cached_input_tokens = $4,
                 cache_write_tokens = $5,
                 output_tokens = $6,
                 reasoning_tokens = $7,
                 settled_cost_micro_eur = $8,
                 status = $9,
                 raw_usage_sha256 = $10,
                 settled_at = now()
           WHERE id = $1
        `, [
          reservationId,
          input.responseId,
          input.usage?.inputTokens ?? null,
          input.usage?.cachedInputTokens ?? null,
          input.usage?.cacheWriteTokens ?? null,
          input.usage?.outputTokens ?? null,
          input.usage?.reasoningTokens ?? null,
          charged,
          status,
          rawUsageSha256
        ]);
      });
    } finally {
      client.release();
    }
  }

  async summary(now = new Date()): Promise<Record<string, unknown>> {
    const periods = lisbonPeriodStarts(now);
    const [ledgers, recent] = await Promise.all([
      this.database.query<LedgerRow & { periodStart: string }>(`
        SELECT period_kind AS "periodKind", period_start::text AS "periodStart",
               ceiling_micro_eur AS ceiling, reserved_micro_eur AS reserved,
               spent_micro_eur AS spent
          FROM model_budget_ledgers
         WHERE (period_kind = 'day' AND period_start = $1)
            OR (period_kind = 'month' AND period_start = $2)
         ORDER BY period_kind
      `, [periods.day, periods.month]),
      this.database.query<{
        requestId: string;
        workload: string;
        runId: string;
        model: string;
        responseId: string | null;
        reserved: string | number;
        settled: string | number | null;
        status: string;
        createdAt: Date | string;
      }>(`
        SELECT request_id AS "requestId", workload, run_id AS "runId", model,
               response_id AS "responseId", reserved_cost_micro_eur AS reserved,
               settled_cost_micro_eur AS settled, status, created_at AS "createdAt"
          FROM model_usage_reservations
         ORDER BY created_at DESC
         LIMIT 25
      `)
    ]);
    const values = new Map(ledgers.rows.map((row) => [row.periodKind, row]));
    const period = (kind: "day" | "month", start: string, ceiling: number) => {
      const row = values.get(kind);
      const spent = row ? number(row.spent) : 0;
      const reserved = row ? number(row.reserved) : 0;
      return {
        periodStart: start,
        ceilingMicroEur: ceiling,
        spentMicroEur: spent,
        reservedMicroEur: reserved,
        remainingMicroEur: ceiling - spent - reserved
      };
    };
    return {
      timezone: "Europe/Lisbon",
      daily: period("day", periods.day, DAILY_CEILING_MICRO_EUR),
      monthly: period("month", periods.month, MONTHLY_CEILING_MICRO_EUR),
      recentUsage: recent.rows.map((row) => ({
        ...row,
        reservedMicroEur: number(row.reserved),
        settledMicroEur: row.settled === null ? null : number(row.settled),
        createdAt: new Date(row.createdAt).toISOString(),
        reserved: undefined,
        settled: undefined
      })).map(({ reserved: _reserved, settled: _settled, ...row }) => row)
    };
  }
}
