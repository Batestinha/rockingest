import { createHash, randomUUID } from "node:crypto";
import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import test from "node:test";
import Fastify from "fastify";
import pg from "pg";
import {
  CatalogProposalApiClient,
  CatalogPublicationError,
  CatalogPublicationService,
  catalogPublicationInternals
} from "./catalogPublication.js";
import {
  type TopomareBrowserRequestContext,
  TopomareBrowserUpstream
} from "./topomareBrowser.js";

const databaseUrl = process.env.CATALOG_PUBLICATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;
const browserContext: TopomareBrowserRequestContext = {
  host: "rockingest.topomare.de",
  expectedOrigin: "https://rockingest.topomare.de",
  origin: "https://rockingest.topomare.de",
  cookie: "__Host-topomare-session=session-token; __Host-topomare-csrf=csrf-token",
  csrf: "csrf-token",
  browserAuthorizationPresent: false
};

function catalogClient(fetcher: typeof fetch): CatalogProposalApiClient {
  return new CatalogProposalApiClient(
    new TopomareBrowserUpstream({
      provider: "platform",
      origin: "https://platform.topomare.test",
      browserOrigins: ["https://rockingest.topomare.de"],
      fetcher
    }),
    new TopomareBrowserUpstream({
      provider: "rockdb",
      origin: "https://rockdb.topomare.test",
      browserOrigins: ["https://rockingest.topomare.de"],
      fetcher
    })
  );
}

databaseTest("recovers the exact sealed snapshot after a post-Catalog transport loss", async () => {
  assert.ok(databaseUrl);
  process.env.DATABASE_URL ??= databaseUrl;
  const storageDir = await mkdtemp("/tmp/climbing-catalog-integration-");
  process.env.STORAGE_DIR = storageDir;
  const { closeDb } = await import("./db.js");
  const { lockDocumentForDeletion, registerDocumentRoutes } = await import("./routes/documents.js");
  const { Pool } = pg;
  const pool = new Pool({ connectionString: databaseUrl });
  const sourceDocumentId = randomUUID();
  const ingestionRunId = randomUUID();
  const sourcePageId = randomUUID();
  const candidateId = randomUUID();
  const reviewerId = randomUUID();
  const decisionId = randomUUID();
  const proposalId = randomUUID();
  const submittedByUserId = randomUUID();
  const centralProposalId = randomUUID();
  const sourceSha256 = createHash("sha256").update(sourceDocumentId).digest("hex");
  const capturedAt = "2026-08-18T11:22:33.123456Z";

  try {
    await pool.query(
      `
        INSERT INTO source_documents (
          id, original_filename, media_type, sha256, storage_path,
          source_rights, source_kind, captured_at, created_at, metadata
        ) VALUES ($1, 'integration.pdf', 'application/pdf', $2, $3,
                  'personal_use', 'file_upload', $4, $5, '{}'::jsonb)
      `,
      [sourceDocumentId, sourceSha256, `/integration/${sourceDocumentId}.pdf`, capturedAt, capturedAt]
    );
    await pool.query(
      "INSERT INTO ingestion_runs (id, source_document_id, status) VALUES ($1, $2, 'completed')",
      [ingestionRunId, sourceDocumentId]
    );
    await pool.query(
      `
        INSERT INTO source_pages (
          id, ingestion_run_id, source_document_id, page_number, text_content, artifact
        ) VALUES ($1, $2, $3, 1, 'Integration Area', '{}'::jsonb)
      `,
      [sourcePageId, ingestionRunId, sourceDocumentId]
    );
    await pool.query(
      `
        INSERT INTO candidate_entities (
          id, ingestion_run_id, source_document_id, source_page_id,
          entity_type, raw_payload, normalized_payload, source_citations, review_state
        ) VALUES ($1, $2, $3, $4, 'area', $5::jsonb, '{}'::jsonb, $6::jsonb, 'approved')
      `,
      [
        candidateId,
        ingestionRunId,
        sourceDocumentId,
        sourcePageId,
        JSON.stringify({
          entityType: "area",
          name: {
            value: "Integration Area",
            citation: { sourceDocumentId, sourcePageId, pageNumber: 1, sourceText: "Integration Area" }
          }
        }),
        JSON.stringify([{ sourceDocumentId, sourcePageId, pageNumber: 1, sourceText: "Integration Area" }])
      ]
    );
    await pool.query("INSERT INTO reviewers (id, display_name) VALUES ($1, 'Integration reviewer')", [reviewerId]);
    await pool.query(
      `
        INSERT INTO review_decisions (id, candidate_entity_id, reviewer_id, decision, notes)
        VALUES ($1, $2, $3, 'approved', 'Reviewed integration fixture')
      `,
      [decisionId, candidateId, reviewerId]
    );
    await pool.query(
      `
        INSERT INTO codex_candidate_decision_proposals (
          id, candidate_entity_id, status, requested_decision, applied_decision,
          proposed_decision_json, rationale, checked_citations, risk_class,
          requires_human, reviewer_name, final_reviewer_id, final_decision_id, finalized_at
        ) VALUES ($1, $2, 'applied', 'approved', 'approved', $3::jsonb,
                  'Reviewed integration fixture', true, 'low', false,
                  'Integration reviewer', $4, $5, now())
      `,
      [
        proposalId,
        candidateId,
        JSON.stringify({
          candidateId,
          decision: "approved",
          rationale: "Reviewed integration fixture",
          checkedCitations: true,
          riskClass: "low",
          requiresHuman: false
        }),
        reviewerId,
        decisionId
      ]
    );

    // Reproduce the sealing-vs-deletion ordering that used to be unsafe under
    // READ COMMITTED. The deletion statement begins while the sealer holds a
    // source-document row lock. Only a second statement after that wait may
    // decide whether Catalog evidence exists.
    const sealer = await pool.connect();
    const deleter = await pool.connect();
    let documentLock: ReturnType<typeof lockDocumentForDeletion> | null = null;
    try {
      await sealer.query("BEGIN");
      const publication = await catalogPublicationInternals.buildPublication(
        sealer,
        proposalId,
        { selection: { visibility: "MEMBERS" } },
        submittedByUserId
      );
      const deleterPid = Number((await deleter.query("SELECT pg_backend_pid() AS pid")).rows[0]?.pid);
      await deleter.query("BEGIN");
      documentLock = lockDocumentForDeletion(deleter, sourceDocumentId);
      await waitForDatabaseLock(pool, deleterPid);

      await catalogPublicationInternals.sealSnapshot(sealer, publication, submittedByUserId);
      await sealer.query("COMMIT");
      const deletionView = await documentLock;
      assert.equal(deletionView?.catalogSnapshotSealed, true);
      await deleter.query("ROLLBACK");
    } catch (error) {
      await sealer.query("ROLLBACK").catch(() => undefined);
      await deleter.query("ROLLBACK").catch(() => undefined);
      await documentLock?.catch(() => undefined);
      throw error;
    } finally {
      sealer.release();
      deleter.release();
    }

    // Exercise every v1-supported mapping through the real trigger, including
    // an edited boulder problem. This proves the SQL-derived change is exactly
    // the same as the TypeScript-derived envelope for all supported branches.
    const supportedMappings = [
      {
        entityType: "crag",
        rawPayload: { entityType: "crag", name: { value: "Integration Crag" } },
        decision: "approved",
        editedPayload: null,
        selection: { visibility: "MEMBERS" as const, parentCatalogEntityId: randomUUID() }
      },
      {
        entityType: "sector",
        rawPayload: { entityType: "sector", name: { value: "Integration Sector" } },
        decision: "approved",
        editedPayload: null,
        selection: { visibility: "PRIVATE" as const, parentCatalogEntityId: randomUUID() }
      },
      {
        entityType: "boulder_problem",
        rawPayload: {
          entityType: "boulder_problem",
          name: { value: "Unedited Problem" },
          gradeSystem: "font_boulder"
        },
        decision: "edited",
        editedPayload: {
          entityType: "boulder_problem",
          name: { value: "Edited Problem" },
          grade: { value: "7A" },
          description: { value: "Reviewed start on the rail." },
          gradeSystem: "font_boulder"
        },
        selection: { visibility: "PUBLIC" as const, boulderCatalogEntityId: randomUUID() }
      }
    ];
    for (const mapping of supportedMappings) {
      const mappedCandidateId = randomUUID();
      const mappedDecisionId = randomUUID();
      const mappedProposalId = randomUUID();
      await pool.query(
        `
          INSERT INTO candidate_entities (
            id, ingestion_run_id, source_document_id, source_page_id,
            entity_type, raw_payload, normalized_payload, source_citations, review_state
          ) VALUES ($1, $2, $3, $4, $5, $6::jsonb, '{}'::jsonb, $7::jsonb, $8)
        `,
        [
          mappedCandidateId,
          ingestionRunId,
          sourceDocumentId,
          sourcePageId,
          mapping.entityType,
          JSON.stringify(mapping.rawPayload),
          JSON.stringify([{ sourceDocumentId, sourcePageId, pageNumber: 1 }]),
          mapping.decision
        ]
      );
      await pool.query(
        `
          INSERT INTO review_decisions (
            id, candidate_entity_id, reviewer_id, decision, edited_payload, notes
          ) VALUES ($1, $2, $3, $4, $5::jsonb, 'Reviewed supported mapping')
        `,
        [
          mappedDecisionId,
          mappedCandidateId,
          reviewerId,
          mapping.decision,
          mapping.editedPayload === null ? null : JSON.stringify(mapping.editedPayload)
        ]
      );
      await pool.query(
        `
          INSERT INTO codex_candidate_decision_proposals (
            id, candidate_entity_id, status, requested_decision, applied_decision,
            proposed_decision_json, rationale, checked_citations, risk_class,
            requires_human, reviewer_name, final_reviewer_id, final_decision_id, finalized_at
          ) VALUES ($1, $2, 'applied', $3, $3, $4::jsonb,
                    'Reviewed supported mapping', true, 'low', false,
                    'Integration reviewer', $5, $6, now())
        `,
        [
          mappedProposalId,
          mappedCandidateId,
          mapping.decision,
          JSON.stringify({ candidateId: mappedCandidateId, decision: mapping.decision }),
          reviewerId,
          mappedDecisionId
        ]
      );
      const mappingClient = await pool.connect();
      try {
        await mappingClient.query("BEGIN");
        const publication = await catalogPublicationInternals.buildPublication(
          mappingClient,
          mappedProposalId,
          { selection: mapping.selection },
          submittedByUserId
        );
        await catalogPublicationInternals.sealSnapshot(mappingClient, publication, submittedByUserId);
        await mappingClient.query("COMMIT");
      } catch (error) {
        await mappingClient.query("ROLLBACK").catch(() => undefined);
        throw error;
      } finally {
        mappingClient.release();
      }
    }

    let persistedEnvelope: unknown;
    const interrupted = new CatalogPublicationService(
      pool,
      catalogClient(async (input, init) => {
        if (String(input).endsWith("/v1/integrations/climbing-ingest/submission-authorization")) {
          return submissionAuthorization(submittedByUserId);
        }
        persistedEnvelope = JSON.parse(String(init?.body));
        throw new Error("simulated response loss after central persistence");
      })
    );
    const request = { selection: { visibility: "MEMBERS" as const } };
    await assert.rejects(
      () => interrupted.submit(proposalId, request, browserContext),
      (error: unknown) => error instanceof CatalogPublicationError && error.code === "central_rejected"
    );

    const afterLoss = await pool.query(
      `
        SELECT
          snapshot.id::text AS "snapshotId",
          snapshot.envelope_json AS envelope,
          snapshot.envelope_canonical_json AS "envelopeCanonicalJson",
          snapshot.envelope_sha256 AS "envelopeSha256",
          snapshot.evidence_json AS evidence,
          snapshot.evidence_canonical_json AS "evidenceCanonicalJson",
          snapshot.evidence_sha256 AS "evidenceSha256",
          receipt.snapshot_id AS "receiptSnapshotId"
        FROM catalog_proposal_snapshots snapshot
        LEFT JOIN catalog_proposal_submission_receipts receipt ON receipt.snapshot_id = snapshot.id
        WHERE snapshot.final_stamp_proposal_id = $1
      `,
      [proposalId]
    );
    assert.equal(afterLoss.rowCount, 1);
    assert.equal(afterLoss.rows[0]?.receiptSnapshotId, null);
    assert.deepEqual(afterLoss.rows[0]?.envelope, persistedEnvelope);
    assert.equal(
      afterLoss.rows[0]?.envelopeCanonicalJson,
      catalogPublicationInternals.canonicalJson(persistedEnvelope)
    );
    assert.equal(
      afterLoss.rows[0]?.envelopeSha256,
      catalogPublicationInternals.sha256(persistedEnvelope)
    );
    assert.equal(
      afterLoss.rows[0]?.evidenceCanonicalJson,
      catalogPublicationInternals.canonicalJson(afterLoss.rows[0]?.evidence)
    );
    assert.equal(
      afterLoss.rows[0]?.evidenceSha256,
      catalogPublicationInternals.sha256(afterLoss.rows[0]?.evidence)
    );

    const recovered = new CatalogPublicationService(
      pool,
      catalogClient(async (input, init) => {
        if (String(input).endsWith("/v1/integrations/climbing-ingest/submission-authorization")) {
          return submissionAuthorization(submittedByUserId);
        }
        const envelope: unknown = JSON.parse(String(init?.body));
        assert.deepEqual(envelope, persistedEnvelope);
        return new Response(JSON.stringify({
          id: centralProposalId,
          state: "SUBMITTED",
          payloadSha256: catalogPublicationInternals.sha256(envelope),
          created: false
        }), { status: 200, headers: { "content-type": "application/json" } });
      })
    );
    const result = await recovered.submit(proposalId, request, browserContext);
    assert.equal(result.replayed, true);
    assert.equal(result.snapshotId, afterLoss.rows[0]?.snapshotId);
    assert.equal(result.centralProposalId, centralProposalId);

    const finalEvidence = await pool.query(
      `
        SELECT
          (SELECT count(*)::int FROM catalog_proposal_submission_receipts WHERE snapshot_id = $1) AS receipts,
          (SELECT count(*)::int FROM catalog_proposal_audit_events WHERE snapshot_id = $1) AS audit_events
      `,
      [result.snapshotId]
    );
    assert.deepEqual(finalEvidence.rows[0], { receipts: 1, audit_events: 2 });

    await pool.query(
      "UPDATE source_documents SET status = 'processed', updated_at = now() WHERE id = $1",
      [sourceDocumentId]
    );
    await assert.rejects(
      () => pool.query("UPDATE source_documents SET source_rights = 'mutated' WHERE id = $1", [sourceDocumentId]),
      /sealed Catalog source evidence is immutable/u
    );

    const pendingDeletionDocumentId = randomUUID();
    const pendingDeletionPath = `${storageDir}/pending-delete-directory`;
    await mkdir(pendingDeletionPath);
    const completedDeletionDocumentId = randomUUID();
    const completedDeletionPath = `${storageDir}/${completedDeletionDocumentId}.pdf`;
    await writeFile(completedDeletionPath, "durable deletion integration fixture", { flag: "wx" });
    await pool.query(
      `
        INSERT INTO source_documents (
          id, original_filename, media_type, sha256, storage_path,
          source_rights, source_kind, metadata
        ) VALUES ($1, 'pending-delete.pdf', 'application/pdf', $2, $3,
                  'personal_use', 'file_upload', '{}'::jsonb)
      `,
      [
        pendingDeletionDocumentId,
        createHash("sha256").update(pendingDeletionDocumentId).digest("hex"),
        pendingDeletionPath
      ]
    );
    await pool.query(
      `
        INSERT INTO source_documents (
          id, original_filename, media_type, sha256, storage_path,
          source_rights, source_kind, metadata
        ) VALUES ($1, 'completed-delete.pdf', 'application/pdf', $2, $3,
                  'personal_use', 'file_upload', '{}'::jsonb)
      `,
      [
        completedDeletionDocumentId,
        createHash("sha256").update(completedDeletionDocumentId).digest("hex"),
        completedDeletionPath
      ]
    );
    const app = Fastify();
    await registerDocumentRoutes(app);
    try {
      const completedDeletion = await app.inject({
        method: "DELETE",
        url: `/api/documents/${completedDeletionDocumentId}`,
        payload: { mode: "original_only" }
      });
      assert.equal(completedDeletion.statusCode, 200);
      const completedMetadata = (
        (completedDeletion.json() as Record<string, unknown>).document as Record<string, unknown>
      ).metadata as Record<string, unknown>;
      assert.equal(completedMetadata.originalDeletionStatus, "completed");
      assert.equal(typeof completedMetadata.originalDeletedAt, "string");
      assert.equal(typeof completedMetadata.originalDeletionCompletedAt, "string");
      await assert.rejects(
        () => stat(completedDeletionPath),
        (error: unknown) => (error as NodeJS.ErrnoException).code === "ENOENT"
      );

      const firstDeletion = await app.inject({
        method: "DELETE",
        url: `/api/documents/${pendingDeletionDocumentId}`,
        payload: { mode: "original_only" }
      });
      assert.equal(firstDeletion.statusCode, 500);
      const firstBody = firstDeletion.json() as Record<string, unknown>;
      const firstDocument = firstBody.document as Record<string, unknown>;
      const firstMetadata = firstDocument.metadata as Record<string, unknown>;
      assert.equal(firstMetadata.originalDeletionStatus, "pending");
      assert.equal(typeof firstMetadata.originalDeletedAt, "string");

      const durableIntent = await pool.query<{ metadata: Record<string, unknown> }>(
        "SELECT metadata FROM source_documents WHERE id = $1",
        [pendingDeletionDocumentId]
      );
      assert.equal(durableIntent.rows[0]?.metadata.originalDeletionStatus, "pending");
      assert.equal(durableIntent.rows[0]?.metadata.originalDeletedAt, firstMetadata.originalDeletedAt);

      const retryDeletion = await app.inject({
        method: "DELETE",
        url: `/api/documents/${pendingDeletionDocumentId}`,
        payload: { mode: "original_only" }
      });
      assert.equal(retryDeletion.statusCode, 500);
      const retryMetadata = (
        (retryDeletion.json() as Record<string, unknown>).document as Record<string, unknown>
      ).metadata as Record<string, unknown>;
      assert.equal(retryMetadata.originalDeletedAt, firstMetadata.originalDeletedAt);
      assert.equal(retryMetadata.originalDeletionStatus, "pending");
    } finally {
      await app.close();
    }
  } finally {
    await pool.end();
    await closeDb();
    await rm(storageDir, { recursive: true, force: true });
  }
});

function submissionAuthorization(topomareUserId: string): Response {
  return new Response(JSON.stringify({
    schemaVersion: 1,
    authorized: true,
    applicationKey: "climbing-ingest",
    permissionKey: "climbing_ingest.submit",
    accountStatus: "ACTIVE",
    topomareUserId
  }), { status: 200, headers: { "content-type": "application/json" } });
}

async function waitForDatabaseLock(pool: pg.Pool, backendPid: number): Promise<void> {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    const state = await pool.query<{ wait_event_type: string | null }>(
      "SELECT wait_event_type FROM pg_stat_activity WHERE pid = $1",
      [backendPid]
    );
    if (state.rows[0]?.wait_event_type === "Lock") {
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error("Timed out waiting for the deletion transaction to block on the source-document lock.");
}
