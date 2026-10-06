import { pool } from "./db.js";
import { lockDocument } from "./documentReview.js";
import { createQueuedIngestionRun } from "./routes/documents.js";

let running=false;

/** A verified deployed parser patch starts a new immutable extraction cycle. */
export async function advanceParserPatchReextractionOnce():Promise<void>{
  if(running)return;
  running=true;
  try{
    const candidate=(await pool.query(`SELECT d.decision_id,d.parser_gap_cluster_id,d.cycle_id,
      cycle.source_document_id,patch.id AS patch_id,patch.deployment_receipt_id
      FROM (SELECT d.decision_id,d.parser_gap_cluster_id,p.cycle_id FROM source_refusal_diagnoses d
        JOIN source_page_decisions p ON p.id=d.decision_id WHERE d.choice='parser_gap'
        UNION ALL SELECT b.id,p.parser_gap_cluster_id,b.ingestion_run_id FROM fact_feedback_patches p
        JOIN fact_feedback_batches b ON b.id=p.batch_id) d
      JOIN source_cycles cycle ON cycle.id=d.cycle_id
      JOIN auto_patch_runs patch ON patch.cluster_id=d.parser_gap_cluster_id
      WHERE patch.deployment_status='deployed'
        AND patch.deployment_receipt_id IS NOT NULL AND cycle.state='active'
        AND rockingest_automation_allowed()
        AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=cycle.source_document_id)
        AND NOT EXISTS(SELECT 1 FROM source_retirements t WHERE t.source_id=cycle.source_document_id
          OR EXISTS(SELECT 1 FROM web_snapshots s WHERE s.source_document_id=cycle.source_document_id
            AND s.web_source_id=t.source_id))
        AND NOT EXISTS(SELECT 1 FROM source_cycle_events e WHERE e.cycle_id=cycle.id
          AND e.event_kind='extraction_restarted')
      ORDER BY patch.deployment_completed_at,patch.id LIMIT 1`)).rows[0];
    if(!candidate)return;
    const client=await pool.connect();
    try{
      await client.query("BEGIN");
      await lockDocument(client,String(candidate.source_document_id));
      const automation=(await client.query("SELECT state FROM source_automation_controls WHERE singleton FOR SHARE")).rows[0];
      if(automation?.state!=="active"){await client.query("ROLLBACK");return;}
      const cycle=(await client.query(`SELECT state FROM source_cycles WHERE id=$1 FOR UPDATE`,
        [candidate.cycle_id])).rows[0];
      if(cycle?.state!=="active"){await client.query("ROLLBACK");return;}
      const active=(await client.query(`SELECT 1 FROM ingestion_runs WHERE source_document_id=$1
        AND status IN ('queued','processing') LIMIT 1`,[candidate.source_document_id])).rows.length;
      if(active){await client.query("ROLLBACK");return;}
      await client.query(`UPDATE source_cycles SET state='ended',ended_at=now() WHERE id=$1`,[candidate.cycle_id]);
      await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,details)
        VALUES($1,'patch_verified',$2::jsonb)`,[candidate.cycle_id,JSON.stringify({
          patchId:candidate.patch_id,deploymentReceiptId:candidate.deployment_receipt_id})]);
      const run=await createQueuedIngestionRun(client,String(candidate.source_document_id));
      await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,details)
        VALUES($1,'extraction_restarted',$2::jsonb)`,[candidate.cycle_id,
          JSON.stringify({nextCycleId:run.id,parserGapClusterId:candidate.parser_gap_cluster_id})]);
      await client.query("UPDATE source_documents SET status='queued',updated_at=now() WHERE id=$1",
        [candidate.source_document_id]);
      await client.query("COMMIT");
    }catch(error){await client.query("ROLLBACK");throw error;}
    finally{client.release();}
  }finally{running=false;}
}
