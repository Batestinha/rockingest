import assert from "node:assert/strict";
import { generateKeyPairSync, randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import { ModelBudgetError, ModelBudgetStore } from "./modelBudgetStore.js";
import { encryptModelCredential } from "./modelCredentialCrypto.js";
import { loadModelPriceCatalog } from "./modelPriceCatalog.js";
import { buildModelProxyApp } from "./modelProxyServer.js";

const databaseUrl = process.env.MODEL_CONTROL_PLANE_TEST_DATABASE_URL;
const adminDatabaseUrl = process.env.MODEL_CONTROL_PLANE_ADMIN_DATABASE_URL;

test("serializes simultaneous workers at both ledgers and fully charges abandoned usage", {
  skip: databaseUrl && adminDatabaseUrl
    ? false
    : "MODEL_CONTROL_PLANE_TEST_DATABASE_URL and MODEL_CONTROL_PLANE_ADMIN_DATABASE_URL are not configured"
}, async () => {
  const database = new pg.Pool({ connectionString: databaseUrl, max: 6 });
  const adminDatabase = new pg.Pool({ connectionString: adminDatabaseUrl, max: 2 });
  try {
    const recipient = generateKeyPairSync("x25519");
    const encrypted = encryptModelCredential(
      "sk-model-control-plane-integration-credential",
      recipient.publicKey
    );
    const active = await adminDatabase.query<{ id: string }>(`
      INSERT INTO model_credential_versions (
        provider, ciphertext_envelope_json, recipient_key_fingerprint,
        credential_fingerprint, status, validation_status, validation_code,
        request_generation, created_by_user_id, validated_at, activated_at
      ) VALUES (
        'openai', $1::jsonb, $2, $3, 'active', 'valid', 'validated', 1,
        'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', now(), now()
      ) RETURNING id
    `, [
      JSON.stringify(encrypted.envelope),
      encrypted.envelope.recipientKeyFingerprint,
      encrypted.credentialFingerprint
    ]);
    await adminDatabase.query(`
      UPDATE model_provider_state
         SET paused = false, pause_reason = NULL,
             mutation_generation = 1, active_credential_version_id = $1
       WHERE provider = 'openai'
    `, [active.rows[0]!.id]);

    const catalog = await loadModelPriceCatalog(new URL(
      "../../../ops/production/model-price-catalog.v1.json",
      import.meta.url
    ).pathname);
    const now = new Date();
    const dateParts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Europe/Lisbon", year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(now);
    const part = (name: Intl.DateTimeFormatPartTypes) => dateParts.find((item) => item.type === name)!.value;
    const day = `${part("year")}-${part("month")}-${part("day")}`;
    const month = `${part("year")}-${part("month")}-01`;
    await adminDatabase.query(`
      INSERT INTO model_budget_ledgers (
        period_kind, period_start, ceiling_micro_eur, spent_micro_eur
      ) VALUES
        ('day', $1, 20000000, 0),
        ('month', $2, 200000000, 190000000)
    `, [day, month]);

    const budget = new ModelBudgetStore(database);
    const reserve = () => budget.reserve({
      requestId: randomUUID(),
      workload: "runtime_review",
      runId: randomUUID(),
      model: "gpt-5.6-luna",
      inputTokens: 100,
      maxOutputTokens: 8000,
      reservedCostMicroEur: 6_000_000,
      priceCatalog: catalog,
      now
    });
    const concurrent = await Promise.allSettled([reserve(), reserve()]);
    const accepted = concurrent.filter(
      (result): result is PromiseFulfilledResult<Awaited<ReturnType<typeof reserve>>> => result.status === "fulfilled"
    );
    const rejected = concurrent.filter((result): result is PromiseRejectedResult => result.status === "rejected");
    assert.equal(accepted.length, 1);
    assert.equal(rejected.length, 1);
    assert.equal(rejected[0]!.reason instanceof ModelBudgetError, true);
    assert.equal((rejected[0]!.reason as ModelBudgetError).code, "monthly_budget_exhausted");

    await assert.rejects(adminDatabase.query(`
      UPDATE model_usage_reservations
         SET created_at = $2::timestamptz - interval '36 minutes',
             settled_cost_micro_eur = reserved_cost_micro_eur,
             status = 'uncertain',
             raw_usage_sha256 = repeat('0', 64),
             settled_at = $2
       WHERE id = $1
    `, [accepted[0]!.value.reservationId, now.toISOString()]));
    await assert.rejects(database.query(`
      UPDATE model_usage_reservations
         SET response_id = 'response-before-terminal-usage'
       WHERE id = $1
    `, [accepted[0]!.value.reservationId]));
    const abandonmentTime = new Date(now.getTime() + 36 * 60 * 1000);
    assert.equal(await budget.settleAbandoned(abandonmentTime), 1);
    const accounting = await adminDatabase.query<{
      spent: string;
      reserved: string;
      status: string;
      charged: string;
      usageHash: string;
    }>(`
      SELECT ledger.spent_micro_eur::text AS spent,
             ledger.reserved_micro_eur::text AS reserved,
             reservation.status,
             reservation.settled_cost_micro_eur::text AS charged,
             reservation.raw_usage_sha256 AS "usageHash"
        FROM model_budget_ledgers ledger
        JOIN model_usage_reservations reservation ON reservation.id = $1
       WHERE ledger.period_kind = 'month' AND ledger.period_start = $2
    `, [accepted[0]!.value.reservationId, month]);
    assert.deepEqual(accounting.rows[0], {
      spent: "196000000",
      reserved: "0",
      status: "uncertain",
      charged: "6000000",
      usageHash: "6c47e7232066a36a14743d3334c78893995dd0430d57edc18cb23d6120e720b7"
    });
    await assert.rejects(database.query(`
      UPDATE model_usage_reservations
         SET response_id = 'rewritten-terminal-usage'
       WHERE id = $1
    `, [accepted[0]!.value.reservationId]));

    await assert.rejects(reserve(), (error: unknown) => error instanceof ModelBudgetError
      && error.code === "monthly_budget_exhausted");

    // Rebase only the isolated test ledgers to exercise the independent daily
    // boundary with the same active credential. Production code cannot expose
    // this SQL mutation path to a browser or worker.
    await adminDatabase.query(`
      UPDATE model_budget_ledgers
         SET spent_micro_eur = CASE period_kind WHEN 'day' THEN 14000000 ELSE 0 END,
             reserved_micro_eur = 0
       WHERE (period_kind = 'day' AND period_start = $1)
          OR (period_kind = 'month' AND period_start = $2)
    `, [day, month]);
    const dailyConcurrent = await Promise.allSettled([reserve(), reserve()]);
    const dailyAccepted = dailyConcurrent.find(
      (result): result is PromiseFulfilledResult<Awaited<ReturnType<typeof reserve>>> =>
        result.status === "fulfilled"
    );
    assert.ok(dailyAccepted);
    const dailyRejected = dailyConcurrent.find((result) => result.status === "rejected");
    assert.equal(dailyRejected?.status, "rejected");
    assert.equal(dailyRejected?.reason instanceof ModelBudgetError, true);
    assert.equal((dailyRejected?.reason as ModelBudgetError).code, "daily_budget_exhausted");

    await budget.settle({
      reservationId: dailyAccepted.value.reservationId,
      responseId: null,
      usage: null,
      settledCostMicroEur: null,
      rawUsageBytes: Buffer.from("daily-race-missing-usage")
    });
    await adminDatabase.query(`
      UPDATE model_budget_ledgers
         SET spent_micro_eur = 0, reserved_micro_eur = 0
       WHERE (period_kind = 'day' AND period_start = $1)
          OR (period_kind = 'month' AND period_start = $2)
    `, [day, month]);

    let upstreamAttempt = 0;
    const reflectedCredential = "sk-model-control-plane-integration-credential";
    const fetcher = (async () => {
      upstreamAttempt += 1;
      if (upstreamAttempt === 1) {
        let delivered = false;
        return new Response(new ReadableStream<Uint8Array>({
          pull(controller) {
            if (!delivered) {
              delivered = true;
              controller.enqueue(Buffer.from(
                'event: response.output_text.delta\ndata: {"type":"response.output_text.delta"}\n\n'
              ));
              return;
            }
            controller.error(new Error("simulated upstream stream failure"));
          }
        }), { status: 200, headers: { "content-type": "text/event-stream" } });
      }
      if (upstreamAttempt === 2) {
        return new Response(JSON.stringify({ id: "resp_without_usage", output: [] }), {
          status: 200,
          headers: { "content-type": "application/json" }
        });
      }
      return new Response(JSON.stringify({
        error: { message: `reflected authorization: Bearer ${reflectedCredential}` }
      }), {
        status: 401,
        headers: { "content-type": "application/json", "x-request-id": "upstream-secret-reflection" }
      });
    }) as typeof fetch;
    const proxy = buildModelProxyApp({
      database,
      recipientPrivateKey: recipient.privateKey,
      controlToken: "integration-control-token",
      clientToken: "integration-client-token",
      loadPriceCatalog: async () => catalog,
      openAiOrigin: "https://model.invalid",
      fetcher
    });
    try {
      const proxyRequest = (requestId: string, stream: boolean) => proxy.inject({
        method: "POST",
        url: "/v1/responses",
        headers: {
          authorization: "Bearer integration-client-token",
          "x-rockingest-workload": "runtime_review",
          "x-rockingest-run-id": randomUUID(),
          "x-rockingest-request-id": requestId
        },
        payload: {
          model: "gpt-5.6-luna",
          input: "self-contained integration evidence",
          stream
        }
      });
      const failedStreamRequestId = randomUUID();
      const failedStream = await proxyRequest(failedStreamRequestId, true);
      assert.equal(failedStream.statusCode, 502);
      assert.deepEqual(JSON.parse(failedStream.body), {
        error: "model_proxy_failed",
        message: "The metered model request could not be completed."
      });

      const missingUsageRequestId = randomUUID();
      const missingUsage = await proxyRequest(missingUsageRequestId, false);
      assert.equal(missingUsage.statusCode, 200);
      assert.equal(JSON.parse(missingUsage.body).id, "resp_without_usage");

      const reflectedErrorRequestId = randomUUID();
      const reflectedError = await proxyRequest(reflectedErrorRequestId, false);
      assert.equal(reflectedError.statusCode, 401);
      assert.equal(reflectedError.body.includes(reflectedCredential), false);
      assert.deepEqual(JSON.parse(reflectedError.body), {
        error: "model_upstream_rejected",
        message: "The upstream model request was rejected."
      });
      assert.equal(reflectedError.headers["x-openai-request-id"], "upstream-secret-reflection");

      const uncertain = await adminDatabase.query<{
        requestId: string;
        reserved: string;
        settled: string;
        status: string;
      }>(`
        SELECT request_id AS "requestId", reserved_cost_micro_eur::text AS reserved,
               settled_cost_micro_eur::text AS settled, status
          FROM model_usage_reservations
         WHERE request_id = ANY($1::uuid[])
         ORDER BY request_id
      `, [[failedStreamRequestId, missingUsageRequestId, reflectedErrorRequestId]]);
      assert.equal(uncertain.rows.length, 3);
      for (const row of uncertain.rows) {
        assert.equal(row.status, "uncertain");
        assert.equal(row.settled, row.reserved);
      }

      const boundedLedgers = await adminDatabase.query<{
        ceiling: string;
        spent: string;
        reserved: string;
      }>(`
        SELECT ceiling_micro_eur::text AS ceiling, spent_micro_eur::text AS spent,
               reserved_micro_eur::text AS reserved
          FROM model_budget_ledgers
         WHERE (period_kind = 'day' AND period_start = $1)
            OR (period_kind = 'month' AND period_start = $2)
      `, [day, month]);
      assert.equal(boundedLedgers.rows.length, 2);
      for (const row of boundedLedgers.rows) {
        assert.equal(Number(row.reserved), 0);
        assert.ok(Number(row.spent) + Number(row.reserved) <= Number(row.ceiling));
      }
    } finally {
      await proxy.close();
    }
  } finally {
    await Promise.all([database.end(), adminDatabase.end()]);
  }
});
