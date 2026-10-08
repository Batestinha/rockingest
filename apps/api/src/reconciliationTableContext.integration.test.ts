import {reviewedFixture} from './testing/reviewFixture.js';
import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import { CandidatePayloadSchema, type ReviewSubject } from "@topomare/rockingest-core";
import { ReconciliationService, reconciliationInternals } from "./reconciliationService.js";
import { applyFinalStampCandidateDecisionInTransaction, CodexCandidateDecisionSchema } from "./codexCandidateDecisions.js";

const databaseUrl = process.env.RECONCILIATION_TEST_DATABASE_URL;
const databaseTest = databaseUrl ? test : test.skip;

databaseTest("SQL candidate review retains conditional table cells and matching never selects a grade variant", async () => {
  const pool = new pg.Pool({ connectionString: databaseUrl });
  const actor = { topomareUserId: randomUUID(), displayName: "Isolated conditional table reviewer" };
  const service = new ReconciliationService(pool); const scope = randomUUID();
  const entries = [];
  try {
    for (const grades of [["6b+", "7a"], ["7b", "7c"]]) {
      const documentId = randomUUID(); const runId = randomUUID(); const pageId = randomUUID(); const candidateId = randomUUID();
      const tableContext = { subsector: "North wall", style: "Deep water solo", type: "Traverse", gradeVariants: [
        { columnIndex: 1, header: "Grade wet", rawValue: grades[0]!, grade: grades[0]! },
        { columnIndex: 2, header: "Grade dry", rawValue: grades[1]!, grade: grades[1]! },
        { columnIndex: 3, header: "Source repeat", rawValue: "=" }
      ] };
      const citation = { sourceDocumentId: documentId, sourcePageId: pageId, pageNumber: 1,
        sourceText: `Ref. and Name | Grade wet | Grade dry | Other Info\n2- North Face | ${grades[0]} | ${grades[1]} | =` };
      const parsed = CandidatePayloadSchema.parse({ entityType: "sport_route", name: { value: "North Face", citation }, sourceLabel: { value: "2", citation }, tableContext });
      assert.ok(parsed.entityType === "sport_route");
      const raw = { ...parsed,
        sourceIdentity: { hierarchy: [{ kind: "crag", name: scope }], hierarchyCertain: true, citationIds: [] } };
      const normalized = { extractionSource: "table_fixture", tableContext };
      await pool.query("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path) VALUES($1,'conditional-table.pdf','application/pdf',$2,'/isolated/conditional-table.pdf')",
        [documentId, createHash("sha256").update(documentId).digest("hex")]);
      await pool.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')", [runId, documentId]);
      await pool.query("INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content) VALUES($1,$2,$3,1,$4)", [pageId, documentId, runId, citation.sourceText]);
      await pool.query(`INSERT INTO candidate_entities(id,ingestion_run_id,source_document_id,source_page_id,entity_type,display_name,raw_payload,normalized_payload,source_citations)
        VALUES($1,$2,$3,$4,'sport_route','North Face',$5::jsonb,$6::jsonb,$7::jsonb)`, [candidateId, runId, documentId, pageId, JSON.stringify(raw), JSON.stringify(normalized), JSON.stringify([citation])]);
  await reviewedFixture(pool,runId);
      entries.push({ documentId, candidateId, raw, normalized, tableContext });
    }
    const matched = await service.match(actor, { requestId: randomUUID(), sourceDocumentIds: entries.map((entry) => entry.documentId), applyUniqueMatches: true });
    assert.equal((matched.matches as Array<{ status: string }>)[0]!.status, "unique_match");
    const clusters = matched.clusters as ReviewSubject[];
    assert.equal(clusters.length, 1); assert.equal(clusters[0]!.payload.sourceCount, 2);
    assert.equal("grade" in (clusters[0]!.payload.selectedValues as Record<string, unknown>), false);
    assert.equal(clusters[0]!.stamp, null);
    const candidateIds = entries.map((entry) => entry.candidateId);
    const records = await reconciliationInternals.candidates(pool, candidateIds);
    for (const entry of entries) assert.deepEqual(records.find((record) => record.id === entry.candidateId)!.payload.tableContext, entry.tableContext);
    const observations = (await pool.query("SELECT candidate_id,field_name,observation_json FROM reconciliation_field_observations WHERE candidate_id=ANY($1::uuid[])", [candidateIds])).rows;
    assert.equal(observations.some((row) => row.field_name === "grade"), false);
    for (const entry of entries) assert.deepEqual(observations.find((row) => row.candidate_id === entry.candidateId && row.field_name === "tableContext")!.observation_json.value, entry.tableContext);

    // The existing human edit implementation re-parses CandidatePayloadSchema before recording SQL.
    const edited = { ...entries[0]!.raw, name: { ...entries[0]!.raw.name, value: "North Face, reviewed spelling" } };
    const client = await pool.connect();
    try {
      await client.query("BEGIN");
      const applied = await applyFinalStampCandidateDecisionInTransaction({ client, topomareUserId: actor.topomareUserId, reviewerName: actor.displayName,
        decision: CodexCandidateDecisionSchema.parse({ candidateId: entries[0]!.candidateId, decision: "edited", editedPayload: edited,
          rationale: "Retain both explicitly named source conditions and the source repeat cell.", checkedCitations: true, riskClass: "low" }) });
      assert.equal(applied.status, "applied"); assert.equal(applied.appliedDecision, "edited");
      await client.query("COMMIT");
    } catch (error) { await client.query("ROLLBACK"); throw error; } finally { client.release(); }
    const review = (await pool.query("SELECT edited_payload FROM review_decisions WHERE candidate_entity_id=$1 ORDER BY created_at DESC LIMIT 1", [entries[0]!.candidateId])).rows[0].edited_payload;
    assert.deepEqual(review.tableContext, entries[0]!.tableContext); assert.equal("grade" in review, false);
    const retained = (await pool.query("SELECT id,raw_payload,normalized_payload FROM candidate_entities WHERE id=ANY($1::uuid[])", [candidateIds])).rows;
    for (const entry of entries) {
      assert.deepEqual(retained.find((row) => row.id === entry.candidateId)!.raw_payload, entry.raw);
      assert.deepEqual(retained.find((row) => row.id === entry.candidateId)!.normalized_payload, entry.normalized);
    }
  } finally { await pool.end(); }
});
