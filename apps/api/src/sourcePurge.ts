import { lstat, realpath, unlink } from "node:fs/promises";
import { createReadStream } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, isAbsolute, resolve, sep } from "node:path";
import { pool } from "./db.js";
import { config } from "./config.js";
import { lockDocument } from "./documentReview.js";
import { groupedSubmissionBlockers, sourceDetail } from "./routes/sourceQueue.js";
import { defaultSourceGroups, type SourceFact } from "./sourceGroupPublication.js";

type Row = Record<string, any>;
let running = false;
let completedScanOffset = 0;

function inside(root: string, path: string): string {
  const candidate = resolve(root, path);
  if (!isAbsolute(path) || !candidate.startsWith(root + sep))
    throw new Error("Source purge path is outside the storage root");
  return candidate;
}

async function currentPaths(documentId: string): Promise<string[]> {
  const rows = (await pool.query(`SELECT DISTINCT path FROM (
    SELECT storage_path AS path FROM source_documents WHERE id=$1
    UNION ALL SELECT received_path FROM source_captures WHERE source_document_id=$1
      AND deletion_state<>'deleted'
    UNION ALL SELECT image_storage_path FROM source_pages WHERE source_document_id=$1
    UNION ALL SELECT storage_path FROM source_assets WHERE source_document_id=$1
    UNION ALL SELECT a.storage_path FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id
      WHERE r.source_document_id=$1
    UNION ALL SELECT path FROM processing_checkpoints c JOIN ingestion_runs r ON r.id=c.resource_id
      CROSS JOIN LATERAL (VALUES(c.evidence#>>'{result,storagePath}'),(c.evidence#>>'{result,imageStoragePath}')) saved(path)
      WHERE r.source_document_id=$1 AND c.resource_type='ingestion' AND c.state='verified'
        AND c.evidence->>'stage' IN('pdf_layout','pdf_tables','pdf_ocr')
    UNION ALL SELECT manifest_storage_path FROM web_snapshots WHERE source_document_id=$1
    UNION ALL SELECT archive_storage_path FROM web_snapshots WHERE source_document_id=$1
    UNION ALL SELECT v.content_storage_path FROM web_page_versions v JOIN web_snapshot_pages p ON p.web_page_version_id=v.id
      JOIN web_snapshots s ON s.id=p.web_snapshot_id WHERE s.source_document_id=$1
    UNION ALL SELECT v.screenshot_storage_path FROM web_page_versions v JOIN web_snapshot_pages p ON p.web_page_version_id=v.id
      JOIN web_snapshots s ON s.id=p.web_snapshot_id WHERE s.source_document_id=$1
  ) paths WHERE path IS NOT NULL AND path<>''`, [documentId])).rows as Row[];
  return rows.map(row => String(row.path));
}

async function hasOtherLiveReference(path: string, documentId: string): Promise<boolean> {
  const result = await pool.query(`WITH referenced AS (
    SELECT d.id AS document_id FROM source_documents d WHERE d.storage_path=$1
    UNION ALL SELECT c.source_document_id FROM source_captures c WHERE c.received_path=$1
      AND c.deletion_state<>'deleted'
    UNION ALL SELECT p.source_document_id FROM source_pages p WHERE p.image_storage_path=$1
    UNION ALL SELECT a.source_document_id FROM source_assets a WHERE a.storage_path=$1
    UNION ALL SELECT r.source_document_id FROM extraction_artifacts a JOIN ingestion_runs r ON r.id=a.ingestion_run_id
      WHERE a.storage_path=$1
    UNION ALL SELECT r.source_document_id FROM processing_checkpoints c JOIN ingestion_runs r ON r.id=c.resource_id
      WHERE c.resource_type='ingestion' AND c.state='verified' AND c.evidence->>'stage' IN('pdf_layout','pdf_tables','pdf_ocr')
        AND (c.evidence#>>'{result,storagePath}'=$1 OR c.evidence#>>'{result,imageStoragePath}'=$1)
    UNION ALL SELECT COALESCE(s.source_document_id,discarded.source_document_id) FROM web_snapshots s
      LEFT JOIN source_snapshot_maintenance_discards discarded ON discarded.snapshot_id=s.id
      WHERE s.manifest_storage_path=$1 OR s.archive_storage_path=$1
    UNION ALL SELECT COALESCE(s.source_document_id,discarded.source_document_id) FROM web_page_versions v JOIN web_snapshot_pages p ON p.web_page_version_id=v.id
      JOIN web_snapshots s ON s.id=p.web_snapshot_id
      LEFT JOIN source_snapshot_maintenance_discards discarded ON discarded.snapshot_id=s.id
      WHERE v.content_storage_path=$1 OR v.screenshot_storage_path=$1
  ) SELECT EXISTS(SELECT 1 FROM referenced r WHERE r.document_id IS DISTINCT FROM $2::uuid
    AND (r.document_id IS NULL OR NOT EXISTS(SELECT 1 FROM source_purge_receipts done
      WHERE done.source_document_id=r.document_id))) AS shared`, [path, documentId]);
  return Boolean(result.rows[0]?.shared);
}

async function makeRetirementIntent(): Promise<void> {
  const row = (await pool.query(`SELECT d.id,ret.actor_user_id FROM source_documents d
    JOIN source_retirements ret ON ret.source_id=d.id OR EXISTS(
      SELECT 1 FROM web_snapshots s WHERE s.source_document_id=d.id AND s.web_source_id=ret.source_id)
    WHERE NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=d.id)
    ORDER BY ret.created_at,d.created_at LIMIT 1`)).rows[0] as Row|undefined;
  if (!row) return;
  await pool.query(`INSERT INTO source_purge_intents(source_document_id,source_copy_receipt_id,reason,actor_user_id)
    VALUES($1,(SELECT id FROM source_copy_receipts WHERE source_document_id=$1 ORDER BY verified_at DESC LIMIT 1),
      'admin_removed',$2) ON CONFLICT(source_document_id) DO NOTHING`, [row.id,row.actor_user_id]);
}

async function makeCompletedIntent(): Promise<void> {
  const candidates = (await pool.query(`SELECT d.id,COALESCE((SELECT s.web_source_id FROM web_snapshots s
      WHERE s.source_document_id=d.id LIMIT 1),d.id) AS source_id,copy.id AS copy_id
    FROM source_documents d JOIN source_copy_receipts copy
      ON copy.source_document_id=d.id AND copy.prepared_sha256=d.sha256
    WHERE d.status='processed' AND rockingest_automation_allowed()
      AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=d.id)
      AND NOT EXISTS(SELECT 1 FROM approved_delivery_outbox o WHERE o.state<>'delivered'
        AND (o.source_document_id=d.id OR EXISTS(SELECT 1 FROM jsonb_array_elements(o.payload_json->'facts') f
          WHERE f->'approval'->>'documentId'=d.id::text OR f->'citation'->>'sourceDocumentId'=d.id::text)))
      AND NOT EXISTS(SELECT 1 FROM source_retirements ret WHERE ret.source_id=d.id OR EXISTS(
        SELECT 1 FROM web_snapshots s WHERE s.source_document_id=d.id AND s.web_source_id=ret.source_id))
    ORDER BY d.created_at,d.id LIMIT 20 OFFSET $1`,[completedScanOffset])).rows as Row[];
  if(!candidates.length){completedScanOffset=0;return;}
  for(const candidate of candidates){
   const client = await pool.connect();
   try {
    await client.query("BEGIN");
    await lockDocument(client,String(candidate.id));
    const source = await sourceDetail(client,String(candidate.source_id),String(candidate.id));
    if (!source.cycle || source.cycle.runStatus!=="completed" || !source.copyReady ||
      !source.pages.length || source.pages.some(page=>page.decision!=="approved") ||
      groupedSubmissionBlockers(source).length) {
      await client.query("ROLLBACK");continue;
    }
    const facts=[...new Map(source.pages.flatMap(page=>page.facts.map(fact=>[fact.id,fact] as const))).values()] as SourceFact[];
    const expectedGroups=Array.isArray((source.grouping as Row|null)?.groups)
      ? ((source.grouping as Row).groups as unknown[]).length : defaultSourceGroups(facts).length;
    if(source.batches.length!==expectedGroups||source.batches.some(batch=>Number(batch.succeeded)!==1)){
      await client.query("ROLLBACK");continue;
    }
    await client.query(`INSERT INTO source_purge_intents(source_document_id,source_copy_receipt_id,reason)
      VALUES($1,$2,'completed') ON CONFLICT(source_document_id) DO NOTHING`,[candidate.id,candidate.copy_id]);
    const ended=(await client.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE source_document_id=$1 AND state<>'ended' RETURNING id",[candidate.id])).rows;
    for(const cycle of ended)await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,details)
      VALUES($1,'ended',jsonb_build_object('reason','completed'))`,[cycle.id]);
    await client.query("COMMIT");
    completedScanOffset=0;
    return;
   } catch(error){await client.query("ROLLBACK");throw error;}
   finally{client.release();}
  }
  completedScanOffset+=candidates.length;
}

async function applyOneIntent(): Promise<void> {
  const intent=(await pool.query(`SELECT i.* FROM source_purge_intents i
    WHERE NOT EXISTS(SELECT 1 FROM source_purge_receipts r WHERE r.source_document_id=i.source_document_id)
      AND (i.reason<>'completed' OR rockingest_automation_allowed())
      AND NOT EXISTS(SELECT 1 FROM ingestion_runs r WHERE r.source_document_id=i.source_document_id AND r.status='processing')
      AND NOT EXISTS(SELECT 1 FROM web_source_checks c JOIN web_snapshots s ON s.web_source_check_id=c.id
        WHERE s.source_document_id=i.source_document_id AND c.status='processing')
    ORDER BY i.created_at LIMIT 1`)).rows[0] as Row|undefined;
  if(!intent)return;
  const guard=await pool.connect();
  let transactionOpen=false;
  try{
  await guard.query("SELECT pg_advisory_lock(hashtext('source-purge'),hashtext($1))",[intent.source_document_id]);
  const busy=(await guard.query(`SELECT 1 FROM ingestion_runs WHERE source_document_id=$1 AND status='processing'
    UNION ALL SELECT 1 FROM web_source_checks c JOIN web_snapshots s ON s.web_source_check_id=c.id
      WHERE s.source_document_id=$1 AND c.status='processing' LIMIT 1`,[intent.source_document_id])).rows.length;
  if(busy)return;
  await guard.query("BEGIN");
  transactionOpen=true;
  // Preparation cleanup takes this row lock before checking and deleting a
  // replaced input. Keep it until the purge receipt and capture marker commit.
  await guard.query("SELECT id FROM source_captures WHERE source_document_id=$1 FOR UPDATE",[intent.source_document_id]);
  const root=await realpath(config.STORAGE_DIR);
  const paths=await currentPaths(String(intent.source_document_id));
  const deletion: Array<{path:string;sizeBytes:number;state:"deleted"|"already_absent"|"shared"}> = [];
  for(const path of paths){
    const location=inside(root,path);
    if(await hasOtherLiveReference(path,String(intent.source_document_id))){
      deletion.push({path,sizeBytes:0,state:"shared"});continue;
    }
    const info=await lstat(location).catch(error=>{
      if((error as NodeJS.ErrnoException).code==="ENOENT")return null;
      throw error;
    });
    if(!info){deletion.push({path,sizeBytes:0,state:"already_absent"});continue;}
    const parent=await realpath(dirname(location));
    if(parent!==root&&!parent.startsWith(root+sep))throw new Error("Source purge path escapes through a parent symlink");
    if(!info.isFile()||info.isSymbolicLink())throw new Error("Source purge target is not a regular file");
    await unlink(location);
    deletion.push({path,sizeBytes:info.size,state:"deleted"});
  }
    const inserted=(await guard.query(`INSERT INTO source_purge_receipts(source_document_id,source_copy_receipt_id,
      reason,deletion,actor_user_id) VALUES($1,$2,$3,$4::jsonb,$5)
      ON CONFLICT(source_document_id) DO NOTHING
      RETURNING id,deletion`,[intent.source_document_id,intent.source_copy_receipt_id,intent.reason,
        JSON.stringify({deletedAt:new Date().toISOString(),files:deletion}),intent.actor_user_id])).rows[0] as Row|undefined;
    const receipt=inserted??(await guard.query(`SELECT id,deletion FROM source_purge_receipts WHERE source_document_id=$1`,
      [intent.source_document_id])).rows[0] as Row;
    await guard.query(`UPDATE source_pages SET image_storage_path=NULL,text_content=NULL,artifact='{}'::jsonb
      WHERE source_document_id=$1 AND (image_storage_path IS NOT NULL OR text_content IS NOT NULL OR artifact<>'{}'::jsonb)`,
      [intent.source_document_id]);
    await guard.query(`UPDATE extraction_artifacts SET storage_path=NULL,payload='{}'::jsonb
      WHERE ingestion_run_id IN (SELECT id FROM ingestion_runs WHERE source_document_id=$1)
        AND (storage_path IS NOT NULL OR payload<>'{}'::jsonb)`,[intent.source_document_id]);
    await guard.query(`UPDATE rendered_page_tables SET rows_json='[]'::jsonb,payload_json='{}'::jsonb
      WHERE source_document_id=$1 AND (rows_json<>'[]'::jsonb OR payload_json<>'{}'::jsonb)`,
      [intent.source_document_id]);
    await guard.query(`UPDATE source_captures SET deletion_state='deleted',deletion_receipt=jsonb_build_object(
      'policy','source-purge-v1','purgeReceiptId',$2::text,'deletedAt',$3::text,
      'inputSha256',input_sha256),updated_at=now()
      WHERE source_document_id=$1 AND deletion_state<>'deleted'`,
      [intent.source_document_id,receipt.id,receipt.deletion.deletedAt]);
    await guard.query(`UPDATE source_documents SET metadata=metadata || jsonb_build_object(
      'originalDeletedAt',$2::text),updated_at=now() WHERE id=$1 AND NOT (metadata ? 'originalDeletedAt')`,
      [intent.source_document_id,receipt.deletion.deletedAt]);
    await guard.query("COMMIT");
    transactionOpen=false;
  }catch(error){if(transactionOpen)await guard.query("ROLLBACK").catch(()=>undefined);throw error;}
  finally{
    try{await guard.query("SELECT pg_advisory_unlock(hashtext('source-purge'),hashtext($1))",[intent.source_document_id]);}
    finally{guard.release();}
  }
}

async function applyCaptureRemovalIntent():Promise<void>{
  const pending=(await pool.query(`SELECT i.capture_id FROM source_capture_removal_intents i
    WHERE NOT EXISTS(SELECT 1 FROM source_capture_removal_receipts r WHERE r.capture_id=i.capture_id)
    ORDER BY i.created_at LIMIT 1`)).rows[0] as Row|undefined;
  if(!pending)return;
  const client=await pool.connect();
  try{
    await client.query("BEGIN");
    await client.query("SELECT id FROM capture_preparation_jobs WHERE capture_id=$1 AND state IN('queued','running') FOR UPDATE",
      [pending.capture_id]);
    const capture=(await client.query(`SELECT c.id,c.state,c.source_document_id,c.received_path,c.input_sha256,i.actor_user_id
      FROM source_captures c JOIN source_capture_removal_intents i ON i.capture_id=c.id
      WHERE c.id=$1 FOR UPDATE`,[pending.capture_id])).rows[0] as Row|undefined;
    if(!capture||capture.source_document_id||capture.state!=="cancelled"){
      await client.query("ROLLBACK");return;
    }
    if((await client.query("SELECT 1 FROM source_capture_removal_receipts WHERE capture_id=$1",[capture.id])).rows.length){
      await client.query("ROLLBACK");return;
    }
    if((await client.query("SELECT 1 FROM capture_preparation_jobs WHERE capture_id=$1 AND state IN('queued','running')",
      [capture.id])).rows.length){await client.query("ROLLBACK");return;}
    if((await client.query("SELECT 1 FROM source_documents WHERE storage_path=$1",[capture.received_path])).rows.length)
      throw new Error("Cancelled capture path is still a source document");
    const root=await realpath(config.STORAGE_DIR),location=inside(root,String(capture.received_path));
    const info=await lstat(location).catch(error=>{
      if((error as NodeJS.ErrnoException).code==="ENOENT")return null;
      throw error;
    });
    let state:"deleted"|"already_absent"="already_absent",sizeBytes=0;
    if(info){
      const parent=await realpath(dirname(location));
      if(parent!==root&&!parent.startsWith(root+sep))throw new Error("Capture removal path escapes through a parent symlink");
      if(!info.isFile()||info.isSymbolicLink())throw new Error("Capture removal target is not a regular file");
      const hash=createHash("sha256");
      for await(const chunk of createReadStream(location))hash.update(chunk);
      if(hash.digest("hex")!==capture.input_sha256)throw new Error("Capture removal input hash changed");
      await unlink(location);state="deleted";sizeBytes=info.size;
    }
    const deletion={deletedAt:new Date().toISOString(),files:[{path:capture.received_path,sizeBytes,state}]};
    const receipt=(await client.query(`INSERT INTO source_capture_removal_receipts(capture_id,input_sha256,deletion,actor_user_id)
      VALUES($1,$2,$3::jsonb,$4) RETURNING id`,[capture.id,capture.input_sha256,JSON.stringify(deletion),
      capture.actor_user_id])).rows[0] as Row;
    await client.query(`UPDATE source_captures SET deletion_state='deleted',deletion_receipt=jsonb_build_object(
      'policy','source-removal-v1','removalReceiptId',$2::text,'deletedAt',$3::text,
      'inputSha256',input_sha256),updated_at=now() WHERE id=$1`,
      [capture.id,receipt.id,deletion.deletedAt]);
    await client.query("COMMIT");
  }catch(error){await client.query("ROLLBACK").catch(()=>undefined);throw error;}
  finally{client.release();}
}

/** One bounded step; repeated calls recover interrupted unlink/receipt work. */
export async function advanceSourcePurgeOnce(autoCompleted:boolean):Promise<void>{
  if(running)return;
  running=true;
  try{
    await makeRetirementIntent();
    if(autoCompleted)await makeCompletedIntent();
    await applyOneIntent();
    await applyCaptureRemovalIntent();
  }finally{running=false;}
}
