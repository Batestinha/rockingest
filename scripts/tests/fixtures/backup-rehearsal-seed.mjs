import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import pg from "pg";
import { catalogPublicationInternals } from "/app/apps/api/dist/catalogPublication.js";

const databaseUrl = process.env.DATABASE_URL;
const storageRoot = process.env.STORAGE_DIR ?? "/app/storage";
if (!databaseUrl) {
  throw new Error("DATABASE_URL is required");
}
if (storageRoot !== "/app/storage") {
  throw new Error("The rehearsal storage root must be exactly /app/storage");
}

const ids = Object.freeze({
  sourceDocument: "10000000-0000-4000-8000-000000000001",
  ingestionRun: "10000000-0000-4000-8000-000000000002",
  sourcePage: "10000000-0000-4000-8000-000000000003",
  extractionArtifact: "10000000-0000-4000-8000-000000000004",
  candidate: "10000000-0000-4000-8000-000000000005",
  actor: "10000000-0000-4000-8000-000000000006",
  decision: "10000000-0000-4000-8000-000000000007",
  finalStampProposal: "10000000-0000-4000-8000-000000000008",
  centralProposal: "10000000-0000-4000-8000-000000000009"
});
const capturedAt = "2026-08-18T10:11:12.123456Z";
const sourceRelativePath = "originals/rehearsal-source.bin";
const pageRelativePath = "pages/rehearsal/page-1.png";
const artifactRelativePath = "artifacts/rehearsal/extraction.json";
const sourceBytes = Buffer.from("topomare climbing ingest backup rehearsal source v1\n", "utf8");
const pageBytes = Buffer.from("topomare deterministic page-image fixture v1\n", "utf8");
const artifactBytes = Buffer.from('{"fixture":"backup-restore","version":1}\n', "utf8");
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");

for (const relativePath of [sourceRelativePath, pageRelativePath, artifactRelativePath]) {
  await mkdir(path.join(storageRoot, path.dirname(relativePath)), { recursive: true });
}
await writeFile(path.join(storageRoot, sourceRelativePath), sourceBytes, { flag: "wx", mode: 0o640 });
await writeFile(path.join(storageRoot, pageRelativePath), pageBytes, { flag: "wx", mode: 0o640 });
await writeFile(path.join(storageRoot, artifactRelativePath), artifactBytes, { flag: "wx", mode: 0o640 });

const pool = new pg.Pool({ connectionString: databaseUrl, max: 1 });
const client = await pool.connect();
try {
  await client.query("BEGIN");
  await client.query(
    `
      INSERT INTO source_documents (
        id, original_filename, media_type, sha256, storage_path, source_rights,
        status, metadata, source_kind, captured_at, created_at, updated_at
      ) VALUES ($1, 'rehearsal-source.bin', 'application/octet-stream', $2, $3,
                'personal_use', 'processed', '{}'::jsonb, 'file_upload', $4, $4, $4)
    `,
    [ids.sourceDocument, sha256(sourceBytes), `/app/storage/${sourceRelativePath}`, capturedAt]
  );
  await client.query(
    `
      INSERT INTO ingestion_runs (
        id, source_document_id, status, parser_plan, started_at, completed_at, created_at
      ) VALUES ($1, $2, 'completed', '{"fixture":"backup-restore"}'::jsonb, $3, $3, $3)
    `,
    [ids.ingestionRun, ids.sourceDocument, capturedAt]
  );
  await client.query(
    `
      INSERT INTO source_pages (
        id, source_document_id, ingestion_run_id, page_number, width, height,
        image_storage_path, text_content, artifact, created_at
      ) VALUES ($1, $2, $3, 1, 1, 1, $4, 'Rehearsal Area',
                '{"render":"deterministic-rehearsal"}'::jsonb, $5)
    `,
    [ids.sourcePage, ids.sourceDocument, ids.ingestionRun, `/app/storage/${pageRelativePath}`, capturedAt]
  );
  await client.query(
    `
      INSERT INTO extraction_artifacts (
        id, ingestion_run_id, source_page_id, artifact_type, extractor_name,
        extractor_version, storage_path, payload, confidence, created_at
      ) VALUES ($1, $2, $3, 'structured_candidate', 'backup-rehearsal', '1', $4,
                '{"fixture":"backup-restore","version":1}'::jsonb, 1, $5)
    `,
    [ids.extractionArtifact, ids.ingestionRun, ids.sourcePage, `/app/storage/${artifactRelativePath}`, capturedAt]
  );
  const citation = {
    sourceDocumentId: ids.sourceDocument,
    sourcePageId: ids.sourcePage,
    pageNumber: 1,
    sourceText: "Rehearsal Area"
  };
  const candidatePayload = {
    entityType: "area",
    name: { value: "Rehearsal Area", citation }
  };
  await client.query(
    `
      INSERT INTO candidate_entities (
        id, ingestion_run_id, source_document_id, source_page_id, entity_type,
        display_name, raw_payload, normalized_payload, source_citations,
        confidence, review_state, created_at, updated_at
      ) VALUES ($1, $2, $3, $4, 'area', 'Rehearsal Area', $5::jsonb,
                '{}'::jsonb, $6::jsonb, 1, 'approved', $7, $7)
    `,
    [
      ids.candidate,
      ids.ingestionRun,
      ids.sourceDocument,
      ids.sourcePage,
      JSON.stringify(candidatePayload),
      JSON.stringify([citation]),
      capturedAt
    ]
  );
  await client.query(
    `
      INSERT INTO reviewers (id, display_name, email, created_at)
      VALUES ($1, 'Backup rehearsal reviewer', NULL, $2)
    `,
    [ids.actor, capturedAt]
  );
  await client.query(
    `
      INSERT INTO review_decisions (
        id, candidate_entity_id, reviewer_id, decision, notes, created_at
      ) VALUES ($1, $2, $3, 'approved', 'Reviewed backup rehearsal fixture', $4)
    `,
    [ids.decision, ids.candidate, ids.actor, capturedAt]
  );
  await client.query(
    `
      INSERT INTO codex_candidate_decision_proposals (
        id, candidate_entity_id, status, requested_decision, applied_decision,
        proposed_decision_json, rationale, checked_citations, risk_class,
        requires_human, confidence, safety_report_json, reviewer_name,
        final_reviewer_id, final_decision_id, created_at, finalized_at
      ) VALUES ($1, $2, 'applied', 'approved', 'approved', $3::jsonb,
                'Reviewed backup rehearsal fixture', true, 'low', false, 1,
                '{"warnings":[]}'::jsonb, 'Backup rehearsal reviewer',
                $4, $5, $6, $6)
    `,
    [
      ids.finalStampProposal,
      ids.candidate,
      JSON.stringify({
        candidateId: ids.candidate,
        decision: "approved",
        rationale: "Reviewed backup rehearsal fixture",
        checkedCitations: true,
        riskClass: "low",
        requiresHuman: false
      }),
      ids.actor,
      ids.decision,
      capturedAt
    ]
  );
  await client.query(
    `
      INSERT INTO runtime_settings (key, value_json, sensitivity, description)
      VALUES ('backup_restore_rehearsal_sentinel',
              '{"schemaVersion":1,"value":"retained"}'::jsonb,
              'plain', 'Backup/restore rehearsal sentinel')
    `
  );

  const publication = await catalogPublicationInternals.buildPublication(
    client,
    ids.finalStampProposal,
    { selection: { visibility: "PRIVATE" } },
    ids.actor
  );
  const snapshot = await catalogPublicationInternals.sealSnapshot(client, publication, ids.actor);
  await client.query(
    `
      INSERT INTO catalog_proposal_submission_receipts (
        snapshot_id, central_proposal_id, central_state,
        central_payload_sha256, central_created, submitted_at
      ) VALUES ($1, $2, 'SUBMITTED', $3, true, $4)
    `,
    [snapshot.snapshotId, ids.centralProposal, publication.envelopeSha256, capturedAt]
  );
  await client.query(
    `
      INSERT INTO catalog_proposal_audit_events (
        snapshot_id, actor_topomare_user_id, action, detail_json, created_at
      ) VALUES ($1, $2, 'catalog.proposal.submitted', $3::jsonb, $4)
    `,
    [
      snapshot.snapshotId,
      ids.actor,
      JSON.stringify({
        centralProposalId: ids.centralProposal,
        centralState: "SUBMITTED",
        payloadSha256: publication.envelopeSha256,
        centralCreated: true
      }),
      capturedAt
    ]
  );
  await client.query("COMMIT");
  process.stdout.write(`${JSON.stringify({
    snapshotId: snapshot.snapshotId,
    sourceSha256: sha256(sourceBytes),
    pageSha256: sha256(pageBytes),
    artifactSha256: sha256(artifactBytes)
  })}\n`);
} catch (error) {
  await client.query("ROLLBACK").catch(() => undefined);
  throw error;
} finally {
  client.release();
  await pool.end();
}
