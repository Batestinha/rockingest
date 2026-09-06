import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { test } from "node:test";
import type { Pool } from "pg";
import {
  ModelCredentialService,
  ModelCredentialServiceError,
  MODEL_CREDENTIAL_COMMISSIONER,
  ModelProxyValidationClient,
  type ModelCredentialValidationResult,
  type ModelCredentialValidator
} from "./modelCredentialService.js";
import {
  encryptModelCredential,
  modelCredentialDisplayFingerprint,
  type ModelCredentialEnvelope
} from "./modelCredentialCrypto.js";

interface StoredCredential {
  id: string;
  version: number;
  fingerprint: string;
  envelope: unknown;
  status: string;
  validationStatus: string;
  validationCode: string | null;
  requestGeneration: number;
  createdAt: string;
  validatedAt: string | null;
  activatedAt: string | null;
  revokedAt: string | null;
}

class FakeCredentialDatabase {
  generation = 0;
  paused = false;
  pauseReason: string | null = null;
  activeId: string | null = "00000000-0000-4000-8000-000000000001";
  audits: Array<{ sql: string; parameters: unknown[] }> = [];
  credentials: StoredCredential[] = [{
    id: "00000000-0000-4000-8000-000000000001",
    version: 1,
    fingerprint: modelCredentialDisplayFingerprint("sk-existing-working-credential"),
    envelope: {},
    status: "active",
    validationStatus: "valid",
    validationCode: "validated",
    requestGeneration: 0,
    createdAt: "2026-09-03T10:00:00.000Z",
    validatedAt: "2026-09-03T10:00:01.000Z",
    activatedAt: "2026-09-03T10:00:01.000Z",
    revokedAt: null
  }];

  readonly pool = {
    connect: async () => ({
      query: this.query.bind(this),
      release() {}
    }),
    query: this.query.bind(this)
  } as unknown as Pool;

  private row(credential: StoredCredential) {
    return {
      id: credential.id,
      version: credential.version,
      fingerprint: credential.fingerprint,
      status: credential.status,
      validationStatus: credential.validationStatus,
      validationCode: credential.validationCode,
      createdAt: credential.createdAt,
      validatedAt: credential.validatedAt,
      activatedAt: credential.activatedAt,
      revokedAt: credential.revokedAt
    };
  }

  async query(sql: string, parameters: unknown[] = []): Promise<{ rows: any[]; rowCount?: number }> {
    const statement = sql.replace(/\s+/gu, " ").trim();
    if (["BEGIN", "COMMIT", "ROLLBACK"].includes(statement)) return { rows: [] };

    if (statement.includes("INSERT INTO model_credential_audit_events")) {
      this.audits.push({ sql: statement, parameters });
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_provider_state") && statement.includes("SET paused = true")) {
      this.paused = true;
      this.pauseReason = "The active OpenAI credential was revoked by an administrator.";
      this.activeId = null;
      this.generation += 1;
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_provider_state")
        && statement.includes("mutation_generation = mutation_generation + 1")) {
      this.generation += 1;
      return { rows: [{ generation: this.generation }] };
    }
    if (statement.includes("INSERT INTO model_credential_versions")) {
      const version = this.credentials.length + 1;
      const credential: StoredCredential = {
        id: `00000000-0000-4000-8000-${String(version).padStart(12, "0")}`,
        version,
        envelope: JSON.parse(String(parameters[0])),
        fingerprint: String(parameters[2]),
        status: "pending_validation",
        validationStatus: "pending",
        validationCode: null,
        requestGeneration: Number(parameters[3]),
        createdAt: `2026-09-03T10:00:0${version}.000Z`,
        validatedAt: null,
        activatedAt: null,
        revokedAt: null
      };
      this.credentials.push(credential);
      return { rows: [{ id: credential.id }] };
    }
    if (statement.startsWith("SELECT mutation_generation AS generation")) {
      return { rows: [{ generation: this.generation }] };
    }
    if (statement.startsWith("SELECT status, request_generation")) {
      const credential = this.credentials.find((candidate) => candidate.id === parameters[0]);
      return { rows: credential ? [{
        status: credential.status,
        requestGeneration: credential.requestGeneration
      }] : [] };
    }
    if (statement.startsWith("UPDATE model_credential_versions")
        && statement.includes("SET status = 'invalid'")) {
      const credential = this.credentials.find((candidate) => candidate.id === parameters[0])!;
      credential.status = "invalid";
      credential.validationStatus = String(parameters[1]);
      credential.validationCode = String(parameters[2]);
      credential.validatedAt = "2026-09-03T10:01:00.000Z";
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_credential_versions")
        && statement.includes("validation_status = 'valid'")
        && statement.includes("status = 'superseded'")) {
      const credential = this.credentials.find((candidate) => candidate.id === parameters[0])!;
      credential.status = "superseded";
      credential.validationStatus = "valid";
      credential.validationCode = "validated";
      credential.validatedAt = "2026-09-03T10:01:00.000Z";
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_credential_versions")
        && statement.includes("WHERE provider = 'openai' AND status = 'active'")) {
      for (const credential of this.credentials.filter((candidate) => candidate.status === "active")) {
        credential.status = "superseded";
        credential.revokedAt = "2026-09-03T10:01:00.000Z";
      }
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_credential_versions")
        && statement.includes("SET status = 'active'")) {
      const credential = this.credentials.find((candidate) => candidate.id === parameters[0])!;
      credential.status = "active";
      credential.validationStatus = "valid";
      credential.validationCode = "validated";
      credential.validatedAt = "2026-09-03T10:01:00.000Z";
      credential.activatedAt = "2026-09-03T10:01:00.000Z";
      credential.revokedAt = null;
      return { rows: [] };
    }
    if (statement.startsWith("UPDATE model_provider_state") && statement.includes("SET paused = false")) {
      this.paused = false;
      this.pauseReason = null;
      this.activeId = String(parameters[0]);
      return { rows: [] };
    }
    if (statement.startsWith("SELECT active_credential_version_id AS \"activeId\"")
        && statement.includes("FOR UPDATE")) {
      return { rows: [{ activeId: this.activeId }] };
    }
    if (statement.startsWith("UPDATE model_credential_versions")
        && statement.includes("SET status = 'revoked'")) {
      const credential = this.credentials.find((candidate) => candidate.id === parameters[0]);
      if (!credential || credential.status !== "active") return { rows: [] };
      credential.status = "revoked";
      credential.revokedAt = "2026-09-03T10:01:00.000Z";
      return { rows: [{ fingerprint: credential.fingerprint }] };
    }

    if (statement.startsWith("SELECT paused, pause_reason")) {
      return { rows: [{
        paused: this.paused,
        pauseReason: this.pauseReason,
        activeId: this.activeId,
        mutationGeneration: this.generation,
        updatedAt: "2026-09-03T10:01:00.000Z"
      }] };
    }
    if (statement.startsWith("SELECT id, version") && statement.includes("WHERE id = (")) {
      const credential = this.credentials.find((candidate) => candidate.id === this.activeId
        && candidate.status === "active");
      return { rows: credential ? [this.row(credential)] : [] };
    }
    if (statement.startsWith("SELECT id, version") && statement.includes("ORDER BY version DESC")) {
      return { rows: [...this.credentials].reverse().slice(0, 5).map((credential) => this.row(credential)) };
    }
    if (statement.startsWith("SELECT workload, model, max_output_tokens")) {
      return { rows: [
        { workload: "candidate_review", model: "gpt-5.6-luna", maxOutputTokens: 8000 },
        { workload: "parser_patch", model: "gpt-5.6-sol", maxOutputTokens: 16000 },
        { workload: "runtime_review", model: "gpt-5.6-luna", maxOutputTokens: 8000 }
      ] };
    }
    if (statement.includes("FROM backup_recovery_sets")) {
      return { rows: [{ completedAt: new Date().toISOString() }] };
    }
    if (statement.includes("FROM restore_rehearsal_receipts")) {
      return { rows: [{ completedAt: new Date().toISOString() }] };
    }
    throw new Error(`Unexpected fake credential query: ${statement}`);
  }
}

test("credential validation rejects internally inconsistent proxy results", async () => {
  const recipient = generateKeyPairSync("x25519");
  const envelope = encryptModelCredential(
    "sk-validation-contract-test-credential",
    recipient.publicKey
  ).envelope;
  for (const payload of [
    { valid: false, code: "validated" },
    { valid: true, code: "credential_rejected" }
  ]) {
    const client = new ModelProxyValidationClient(
      "https://model-proxy.invalid",
      "test-control-token",
      1_000,
      (async () => new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "content-type": "application/json" }
      })) as typeof fetch
    );
    assert.deepEqual(await client.validate(envelope), {
      valid: false,
      code: "upstream_unavailable"
    });
  }
});

class QueuedValidator implements ModelCredentialValidator {
  readonly pending: Array<{
    envelope: ModelCredentialEnvelope;
    resolve: (result: ModelCredentialValidationResult) => void;
  }> = [];

  validate(envelope: ModelCredentialEnvelope): Promise<ModelCredentialValidationResult> {
    return new Promise((resolve) => this.pending.push({ envelope, resolve }));
  }
}

async function waitForPending(validator: QueuedValidator, count: number): Promise<void> {
  for (let attempt = 0; attempt < 20 && validator.pending.length < count; attempt += 1) {
    await new Promise<void>((resolve) => setImmediate(resolve));
  }
  assert.equal(validator.pending.length, count);
}

test("an invalid replacement cannot displace the active credential", async () => {
  const database = new FakeCredentialDatabase();
  const validator: ModelCredentialValidator = {
    validate: async () => ({ valid: false, code: "credential_rejected" })
  };
  const service = new ModelCredentialService(
    database.pool,
    generateKeyPairSync("x25519").publicKey,
    validator
  );
  const existing = database.activeId;
  const replacement = "sk-invalid-replacement-that-is-long-enough";

  await assert.rejects(
    service.rotate({
      kind: "human_browser",
      userId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    }, replacement),
    (error: unknown) => error instanceof ModelCredentialServiceError
      && error.code === "credential_validation_failed"
  );
  assert.equal(database.activeId, existing);
  assert.equal(database.credentials.at(-1)?.status, "invalid");
  assert.equal(JSON.stringify({ credentials: database.credentials, audits: database.audits }).includes(replacement), false);
});

test("the newest validated rotation wins when validation responses arrive out of order", async () => {
  const database = new FakeCredentialDatabase();
  const validator = new QueuedValidator();
  const service = new ModelCredentialService(
    database.pool,
    generateKeyPairSync("x25519").publicKey,
    validator
  );
  const firstKey = "sk-first-concurrent-replacement-is-long-enough";
  const secondKey = "sk-second-concurrent-replacement-is-long-enough";
  const firstOutcome = service.rotate({
    kind: "human_browser",
    userId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
  }, firstKey)
    .then((value) => value, (error: unknown) => error);
  await waitForPending(validator, 1);
  const secondOutcome = service.rotate({
    kind: "human_browser",
    userId: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
  }, secondKey)
    .then((value) => value, (error: unknown) => error);
  await waitForPending(validator, 2);

  validator.pending[1]!.resolve({ valid: true, code: "validated" });
  const second = await secondOutcome;
  assert.equal(second instanceof Error, false);
  validator.pending[0]!.resolve({ valid: true, code: "validated" });
  const first = await firstOutcome;

  assert.equal(first instanceof ModelCredentialServiceError, true);
  assert.equal((first as ModelCredentialServiceError).code, "credential_state_conflict");
  const active = database.credentials.find((candidate) => candidate.id === database.activeId);
  assert.equal(active?.fingerprint, modelCredentialDisplayFingerprint(secondKey));
  assert.equal(database.credentials.find((candidate) => candidate.fingerprint
    === modelCredentialDisplayFingerprint(firstKey))?.status, "superseded");
});

test("revocation wins over an in-flight successful validation", async () => {
  const database = new FakeCredentialDatabase();
  const validator = new QueuedValidator();
  const service = new ModelCredentialService(
    database.pool,
    generateKeyPairSync("x25519").publicKey,
    validator
  );
  const outcome = service.rotate(
    { kind: "human_browser", userId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" },
    "sk-in-flight-replacement-that-is-long-enough"
  ).then((value) => value, (error: unknown) => error);
  await waitForPending(validator, 1);
  await service.revoke("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb");
  validator.pending[0]!.resolve({ valid: true, code: "validated" });
  const result = await outcome;

  assert.equal(result instanceof ModelCredentialServiceError, true);
  assert.equal(database.activeId, null);
  assert.equal(database.paused, true);
  assert.equal(database.credentials.at(-1)?.status, "superseded");
});

test("machine commissioning is attributed to its explicit principal without a user UUID", async () => {
  const database = new FakeCredentialDatabase();
  const service = new ModelCredentialService(
    database.pool,
    generateKeyPairSync("x25519").publicKey,
    { validate: async () => ({ valid: true, code: "validated" }) }
  );
  const plaintext = "sk-machine-commissioned-credential-is-long-enough";

  await service.rotate({
    kind: "machine",
    principal: MODEL_CREDENTIAL_COMMISSIONER
  }, plaintext);

  const rotationAudit = database.audits.find(({ sql }) => sql.includes("rotation_requested"));
  assert.deepEqual(rotationAudit?.parameters.slice(1, 3), [null, MODEL_CREDENTIAL_COMMISSIONER]);
  assert.equal(JSON.stringify(database.audits).includes(plaintext), false);
});
