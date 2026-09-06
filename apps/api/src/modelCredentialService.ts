import type { KeyObject } from "node:crypto";
import type { Pool, PoolClient } from "pg";
import { z } from "zod";
import {
  encryptModelCredential,
  ModelCredentialEnvelopeSchema,
  type ModelCredentialEnvelope
} from "./modelCredentialCrypto.js";

const UuidSchema = z.string().uuid();
export const MODEL_CREDENTIAL_COMMISSIONER = "rockingest-production-commissioner-v1" as const;
const ModelCredentialActorSchema = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("human_browser"), userId: UuidSchema }).strict(),
  z.object({
    kind: z.literal("machine"),
    principal: z.literal(MODEL_CREDENTIAL_COMMISSIONER)
  }).strict()
]);
export type ModelCredentialActor = z.infer<typeof ModelCredentialActorSchema>;
const ValidationResponseSchema = z.discriminatedUnion("valid", [
  z.object({ valid: z.literal(true), code: z.literal("validated") }).strict(),
  z.object({
    valid: z.literal(false),
    code: z.enum([
      "credential_rejected",
      "model_access_missing",
      "upstream_unavailable",
      "invalid_envelope"
    ])
  }).strict()
]);

export type ModelCredentialValidationResult = z.infer<typeof ValidationResponseSchema>;

export interface ModelCredentialValidator {
  validate(envelope: ModelCredentialEnvelope): Promise<ModelCredentialValidationResult>;
}

export class ModelCredentialServiceError extends Error {
  constructor(
    readonly code:
      | "credential_validation_failed"
      | "credential_validation_unavailable"
      | "credential_state_conflict",
    message: string,
    readonly statusCode: number
  ) {
    super(message);
  }
}

interface CredentialRow {
  id: string;
  version: string | number;
  fingerprint: string;
  status: string;
  validationStatus: string;
  validationCode: string | null;
  createdAt: Date | string;
  validatedAt: Date | string | null;
  activatedAt: Date | string | null;
  revokedAt: Date | string | null;
}

interface StateRow {
  paused: boolean;
  pauseReason: string | null;
  activeId: string | null;
  mutationGeneration: string | number;
  updatedAt: Date | string;
}

interface AssignmentRow {
  workload: "runtime_review" | "candidate_review" | "parser_patch";
  model: "gpt-5.6-luna" | "gpt-5.6-sol";
  maxOutputTokens: number;
}

interface CompletedAtRow {
  completedAt: Date | string | null;
}

function iso(value: Date | string | null): string | null {
  return value === null ? null : new Date(value).toISOString();
}

function publicCredential(row: CredentialRow | undefined): Record<string, unknown> | null {
  if (!row) return null;
  return {
    version: Number(row.version),
    fingerprint: row.fingerprint,
    status: row.status,
    validationStatus: row.validationStatus,
    validationCode: row.validationCode,
    createdAt: iso(row.createdAt),
    validatedAt: iso(row.validatedAt),
    activatedAt: iso(row.activatedAt),
    revokedAt: iso(row.revokedAt)
  };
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

export class ModelProxyValidationClient implements ModelCredentialValidator {
  constructor(
    private readonly origin: string,
    private readonly controlToken: string,
    private readonly timeoutMs = 30_000,
    private readonly fetcher: typeof fetch = fetch
  ) {}

  async validate(envelope: ModelCredentialEnvelope): Promise<ModelCredentialValidationResult> {
    try {
      const response = await this.fetcher(`${this.origin}/internal/model-credentials/openai/validate`, {
        method: "POST",
        headers: {
          authorization: `Bearer ${this.controlToken}`,
          "content-type": "application/json"
        },
        body: JSON.stringify({ envelope: ModelCredentialEnvelopeSchema.parse(envelope) }),
        redirect: "error",
        signal: AbortSignal.timeout(this.timeoutMs)
      });
      const parsed = ValidationResponseSchema.safeParse(await response.json().catch(() => null));
      if (!response.ok || !parsed.success) return { valid: false, code: "upstream_unavailable" };
      return parsed.data;
    } catch {
      return { valid: false, code: "upstream_unavailable" };
    }
  }
}

export class ModelCredentialService {
  constructor(
    private readonly database: Pool,
    private readonly recipientPublicKey: KeyObject | string | Buffer,
    private readonly validator: ModelCredentialValidator
  ) {}

  async state(): Promise<Record<string, unknown>> {
    const [stateResult, credentialsResult, activeResult, assignmentsResult, backupResult, restoreResult]
      = await Promise.all([
      this.database.query<StateRow>(`
        SELECT paused, pause_reason AS "pauseReason",
               active_credential_version_id AS "activeId",
               mutation_generation AS "mutationGeneration", updated_at AS "updatedAt"
          FROM model_provider_state
         WHERE provider = 'openai'
      `),
      this.database.query<CredentialRow>(`
        SELECT id, version, credential_fingerprint AS fingerprint, status,
               validation_status AS "validationStatus", validation_code AS "validationCode",
               created_at AS "createdAt", validated_at AS "validatedAt",
               activated_at AS "activatedAt", revoked_at AS "revokedAt"
          FROM model_credential_versions
         WHERE provider = 'openai'
         ORDER BY version DESC
         LIMIT 5
      `),
      this.database.query<CredentialRow>(`
        SELECT id, version, credential_fingerprint AS fingerprint, status,
               validation_status AS "validationStatus", validation_code AS "validationCode",
               created_at AS "createdAt", validated_at AS "validatedAt",
               activated_at AS "activatedAt", revoked_at AS "revokedAt"
          FROM model_credential_versions
         WHERE id = (
           SELECT active_credential_version_id
             FROM model_provider_state
            WHERE provider = 'openai'
         )
           AND status = 'active'
      `),
      this.database.query<AssignmentRow>(`
        SELECT workload, model, max_output_tokens AS "maxOutputTokens"
          FROM model_workload_assignments
         ORDER BY workload
      `),
      this.database.query<CompletedAtRow>(`
        SELECT completed_at AS "completedAt"
          FROM backup_recovery_sets
         WHERE status = 'completed'
         ORDER BY completed_at DESC
         LIMIT 1
      `),
      this.database.query<CompletedAtRow>(`
        SELECT completed_at AS "completedAt"
          FROM restore_rehearsal_receipts
         ORDER BY completed_at DESC
         LIMIT 1
      `)
    ]);
    const state = stateResult.rows[0];
    if (!state) throw new ModelCredentialServiceError(
      "credential_state_conflict",
      "OpenAI credential state is not initialized.",
      503
    );
    const active = activeResult.rows[0];
    const assignments = assignmentsResult.rows;
    const assignmentsReady = assignments.length === 3
      && assignments.some((row) => row.workload === "runtime_review"
        && row.model === "gpt-5.6-luna" && row.maxOutputTokens === 8000)
      && assignments.some((row) => row.workload === "candidate_review"
        && row.model === "gpt-5.6-luna" && row.maxOutputTokens === 8000)
      && assignments.some((row) => row.workload === "parser_patch"
        && row.model === "gpt-5.6-sol" && row.maxOutputTokens === 16000);
    const backupCompletedAt = iso(backupResult.rows[0]?.completedAt ?? null);
    const restoreRehearsalCompletedAt = iso(restoreResult.rows[0]?.completedAt ?? null);
    const now = Date.now();
    const fresh = (value: string | null, maximumAgeMs: number) => value !== null
      && now - Date.parse(value) >= 0
      && now - Date.parse(value) <= maximumAgeMs;
    const blockers = [
      ...(active ? [] : ["validated_openai_credential_missing"]),
      ...(state.paused ? ["model_work_paused"] : []),
      ...(assignmentsReady ? [] : ["model_assignments_invalid"]),
      ...(fresh(backupCompletedAt, 36 * 60 * 60 * 1000) ? [] : ["backup_stale_or_missing"]),
      ...(fresh(restoreRehearsalCompletedAt, 35 * 24 * 60 * 60 * 1000)
        ? [] : ["restore_rehearsal_stale_or_missing"])
    ];
    return {
      provider: "openai",
      configured: active !== undefined,
      paused: state.paused,
      pauseReason: state.pauseReason,
      updatedAt: iso(state.updatedAt),
      active: publicCredential(active),
      recentVersions: credentialsResult.rows.map(publicCredential),
      assignments,
      recovery: {
        backupCompletedAt,
        restoreRehearsalCompletedAt
      },
      automation: {
        activationReady: blockers.length === 0,
        blockers
      }
    };
  }

  async rotate(actorInput: ModelCredentialActor, apiKey: string): Promise<Record<string, unknown>> {
    const actor = ModelCredentialActorSchema.parse(actorInput);
    const actorUserId = actor.kind === "human_browser" ? actor.userId : null;
    const actorMachinePrincipal = actor.kind === "machine" ? actor.principal : null;
    const { envelope, credentialFingerprint } = encryptModelCredential(apiKey, this.recipientPublicKey);
    const client = await this.database.connect();
    let credentialId: string;
    try {
      credentialId = await transaction(client, async () => {
        const generationResult = await client.query<{ generation: string | number }>(`
          UPDATE model_provider_state
             SET mutation_generation = mutation_generation + 1, updated_at = now()
           WHERE provider = 'openai'
           RETURNING mutation_generation AS generation
        `);
        const generation = generationResult.rows[0]?.generation;
        if (generation === undefined) {
          throw new ModelCredentialServiceError(
            "credential_state_conflict",
            "OpenAI credential state is not initialized.",
            503
          );
        }
        const inserted = await client.query<{ id: string }>(`
          INSERT INTO model_credential_versions (
            provider, ciphertext_envelope_json, recipient_key_fingerprint,
            credential_fingerprint, status, validation_status,
            request_generation, created_by_user_id, created_by_machine_principal
          ) VALUES ('openai', $1::jsonb, $2, $3, 'pending_validation', 'pending', $4, $5, $6)
          RETURNING id
        `, [
          JSON.stringify(envelope), envelope.recipientKeyFingerprint,
          credentialFingerprint, generation, actorUserId, actorMachinePrincipal
        ]);
        const id = inserted.rows[0]?.id;
        if (!id) throw new Error("Credential version insert returned no identifier.");
        await client.query(`
          INSERT INTO model_credential_audit_events (
            provider, credential_version_id, actor_user_id, actor_machine_principal,
            action, credential_fingerprint
          ) VALUES ('openai', $1, $2, $3, 'rotation_requested', $4)
        `, [id, actorUserId, actorMachinePrincipal, credentialFingerprint]);
        return id;
      });
    } finally {
      client.release();
    }

    const validation = await this.validator.validate(envelope);
    const activationClient = await this.database.connect();
    let supersededByNewerMutation = false;
    try {
      await transaction(activationClient, async () => {
        const provider = await activationClient.query<{ generation: string | number }>(`
          SELECT mutation_generation AS generation
            FROM model_provider_state
           WHERE provider = 'openai'
           FOR UPDATE
        `);
        const current = await activationClient.query<{
          status: string;
          requestGeneration: string | number;
        }>(`
          SELECT status, request_generation AS "requestGeneration"
            FROM model_credential_versions
           WHERE id = $1
           FOR UPDATE
        `, [credentialId]);
        if (current.rows[0]?.status !== "pending_validation") {
          throw new ModelCredentialServiceError(
            "credential_state_conflict",
            "Credential rotation state changed during validation.",
            409
          );
        }
        if (!validation.valid) {
          await activationClient.query(`
            UPDATE model_credential_versions
               SET status = 'invalid',
                   validation_status = $2,
                   validation_code = $3,
                   validated_at = now()
             WHERE id = $1
          `, [credentialId,
            validation.code === "upstream_unavailable" ? "unavailable" : "invalid",
            validation.code]);
          await activationClient.query(`
            INSERT INTO model_credential_audit_events (
              provider, credential_version_id, actor_user_id, actor_machine_principal,
              action, credential_fingerprint
            ) VALUES ('openai', $1, $2, $3, 'validation_failed', $4)
          `, [credentialId, actorUserId, actorMachinePrincipal, credentialFingerprint]);
          return;
        }

        if (String(provider.rows[0]?.generation) !== String(current.rows[0].requestGeneration)) {
          supersededByNewerMutation = true;
          await activationClient.query(`
            UPDATE model_credential_versions
               SET status = 'superseded', validation_status = 'valid',
                   validation_code = 'validated', validated_at = now()
             WHERE id = $1
          `, [credentialId]);
          await activationClient.query(`
            INSERT INTO model_credential_audit_events (
              provider, credential_version_id, actor_user_id, actor_machine_principal,
              action, credential_fingerprint
            ) VALUES ('openai', $1, $2, $3, 'rotation_superseded', $4)
          `, [credentialId, actorUserId, actorMachinePrincipal, credentialFingerprint]);
          return;
        }

        await activationClient.query(`
          UPDATE model_credential_versions
             SET status = 'superseded', revoked_at = now()
           WHERE provider = 'openai' AND status = 'active'
        `);
        await activationClient.query(`
          UPDATE model_credential_versions
             SET status = 'active', validation_status = 'valid', validation_code = 'validated',
                 validated_at = now(), activated_at = now()
           WHERE id = $1
        `, [credentialId]);
        await activationClient.query(`
          UPDATE model_provider_state
             SET paused = false, pause_reason = NULL,
                 active_credential_version_id = $1, updated_at = now()
           WHERE provider = 'openai'
        `, [credentialId]);
        await activationClient.query(`
          INSERT INTO model_credential_audit_events (
            provider, credential_version_id, actor_user_id, actor_machine_principal,
            action, credential_fingerprint
          ) VALUES
            ('openai', $1, $2, $3, 'validation_succeeded', $4),
            ('openai', $1, $2, $3, 'credential_activated', $4)
        `, [credentialId, actorUserId, actorMachinePrincipal, credentialFingerprint]);
      });
    } finally {
      activationClient.release();
    }

    if (!validation.valid) {
      throw new ModelCredentialServiceError(
        validation.code === "upstream_unavailable"
          ? "credential_validation_unavailable"
          : "credential_validation_failed",
        validation.code === "upstream_unavailable"
          ? "OpenAI validation is unavailable; the existing credential remains active."
          : "OpenAI rejected the replacement or required model access is missing; the existing credential remains active.",
        validation.code === "upstream_unavailable" ? 503 : 422
      );
    }
    if (supersededByNewerMutation) {
      throw new ModelCredentialServiceError(
        "credential_state_conflict",
        "A newer credential rotation or revocation completed while validation was running.",
        409
      );
    }
    return this.state();
  }

  async revoke(actorUserId: string): Promise<Record<string, unknown>> {
    UuidSchema.parse(actorUserId);
    const client = await this.database.connect();
    try {
      await transaction(client, async () => {
        const state = await client.query<{ activeId: string | null }>(`
          SELECT active_credential_version_id AS "activeId"
            FROM model_provider_state
           WHERE provider = 'openai'
           FOR UPDATE
        `);
        const activeId = state.rows[0]?.activeId ?? null;
        let fingerprint: string | null = null;
        if (activeId) {
          const revoked = await client.query<{ fingerprint: string }>(`
            UPDATE model_credential_versions
               SET status = 'revoked', revoked_at = now()
             WHERE id = $1 AND status = 'active'
             RETURNING credential_fingerprint AS fingerprint
          `, [activeId]);
          fingerprint = revoked.rows[0]?.fingerprint ?? null;
        }
        await client.query(`
          UPDATE model_provider_state
             SET paused = true,
                 pause_reason = 'The active OpenAI credential was revoked by an administrator.',
                 active_credential_version_id = NULL,
                 mutation_generation = mutation_generation + 1,
                 updated_at = now()
           WHERE provider = 'openai'
        `);
        await client.query(`
          INSERT INTO model_credential_audit_events (
            provider, credential_version_id, actor_user_id, action, credential_fingerprint
          ) VALUES ('openai', $1, $2, 'credential_revoked', $3)
        `, [activeId, actorUserId, fingerprint]);
      });
    } finally {
      client.release();
    }
    return this.state();
  }
}
