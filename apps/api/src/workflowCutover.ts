import {createHash} from 'node:crypto';
import {constants} from 'node:fs';
import {copyFile,chmod,mkdir,rm,rmdir,lstat,open} from 'node:fs/promises';
import path from 'node:path';
import type {Pool,PoolClient} from 'pg';
import {z} from 'zod';
import {receiveCapture} from './captureService.js';
import {openStorageFileInsideRoot} from './routes/documents.js';
import {transition} from './workflow.js';

export const WorkflowCutoverSchema=z.object({cutoverId:z.string().uuid(),
  captureIds:z.array(z.string().uuid()).max(100),webSourceIds:z.array(z.string().uuid()).max(100)}).strict()
  .refine(value=>value.captureIds.length+value.webSourceIds.length>0,'At least one retained source is required');
type Cutover=z.infer<typeof WorkflowCutoverSchema>;
function identity(cutover:string,source:string):string{
  const hex=createHash('sha256').update(cutover+':'+source).digest('hex');
  return hex.slice(0,8)+'-'+hex.slice(8,12)+'-5'+hex.slice(13,16)+'-a'+hex.slice(17,20)+'-'+hex.slice(20,32);
}
async function verify(root:string,file:string,sha256:string,size:number):Promise<void>{
  const handle=await openStorageFileInsideRoot(root,file);
  try{
    const stat=await handle.stat();if(stat.size!==size)throw new Error('retained_original_size_changed');
    const hash=createHash('sha256');for await(const bytes of handle.createReadStream({autoClose:false}))hash.update(bytes);
    if(hash.digest('hex')!==sha256)throw new Error('retained_original_hash_changed');
  }finally{await handle.close();}
}
async function endDocuments(client:PoolClient,ids:string[]):Promise<void>{
  if(!ids.length)return;
  await client.query(`UPDATE source_cycles SET state='ended',ended_at=GREATEST(clock_timestamp(),created_at+interval '1 microsecond')
    WHERE source_document_id=ANY($1::uuid[]) AND state<>'ended'`,[ids]);
  await client.query(`UPDATE ingestion_runs SET status='failed',completed_at=now(),lease_expires_at=NULL,
    error_message='superseded_by_retained_original_reprocessing'
    WHERE source_document_id=ANY($1::uuid[]) AND status IN('queued','processing')`,[ids]);
  const runs=(await client.query(`SELECT DISTINCT w.id FROM workflow_runs w JOIN workflow_tasks t ON t.run_id=w.id
    WHERE w.state IN('active','suspended') AND t.input->>'sourceDocumentId'=ANY($1::text[])`,[ids])).rows;
  for(const run of runs)await transition(client,'supersede',{runId:run.id,reason:'retained_original_reprocessing'});
}

/** Explicit maintenance cutover. Keeps originals, all results, approvals and credentials.
 * Its deterministic identities make a lost acknowledgment safe to replay.
 * The application must be globally paused before execution; workers remain fenced.
 */
export async function reprocessRetainedSources(pool:Pool,storageRoot:string,raw:unknown,execute=false){
  const request:Cutover=WorkflowCutoverSchema.parse(raw);
  const client=await pool.connect();const results:Record<string,unknown>[]=[];
  const ownedFiles:string[]=[];const stagingFiles:string[]=[];let committed=false;let commitAttempted=false;
  try{
    await client.query('BEGIN');
    await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-workflow-cutover'),0)");
    const control=(await client.query('SELECT state FROM source_automation_controls WHERE singleton FOR SHARE')).rows[0];
    if(execute&&control?.state!=='suspended')throw new Error('workflow_cutover_requires_global_pause');
    for(const id of new Set(request.captureIds)){
      const original=(await client.query(`SELECT c.*,d.storage_path AS prepared_path,d.sha256 AS prepared_sha256
        FROM source_captures c LEFT JOIN source_documents d ON d.id=c.source_document_id WHERE c.id=$1 FOR UPDATE OF c`,[id])).rows[0];
      if(!original||original.parent_capture_id||original.origin?.kind==='web_attachment')
        throw new Error('cutover_requires_an_original_root_capture');
      if(original.media_type!=='application/pdf')throw new Error('cutover_original_type_not_supported');
      const newId=identity(request.cutoverId,id);
      const previous=(await client.query('SELECT id,workflow_run_id FROM source_captures WHERE id=$1',[newId])).rows[0];
      if(previous){results.push({originalCaptureId:id,captureId:newId,workflowRunId:previous.workflow_run_id,replayed:true});continue;}
      const input=await lstat(original.received_path).then(()=>original.received_path).catch(error=>{
        if(error.code!=='ENOENT')throw error;
        if(original.prepared_sha256!==original.input_sha256)throw new Error('retained_exact_original_unavailable');
        return original.prepared_path;
      });
      await verify(storageRoot,input,original.input_sha256,Number(original.size_bytes));
      const entry:Record<string,unknown>={originalCaptureId:id,captureId:newId,sha256:original.input_sha256,
        originalAcceptedAt:original.created_at,verifiedOriginal:true};results.push(entry);
      if(!execute)continue;
      const old=(await client.query(`SELECT id FROM workflow_runs WHERE state IN('active','suspended')
        AND subject_kind='capture' AND subject_id=COALESCE((SELECT subject_id FROM workflow_runs WHERE id=$2),$1::uuid)`,
        [id,original.workflow_run_id])).rows;
      for(const run of old)await transition(client,'supersede',{runId:run.id,reason:'retained_original_reprocessing'});
      await endDocuments(client,original.source_document_id?[original.source_document_id]:[]);
      await client.query(`UPDATE processing_generations SET state='superseded'
        WHERE workspace_document_id=$1 AND state IN('provisional','testing_improvement','finalizing')`,[original.workspace_document_id]);
      const stagingDir=path.join(storageRoot,'reprocessing',request.cutoverId);
      await mkdir(stagingDir,{recursive:true,mode:0o700});
      const staging=path.join(stagingDir,id+'.input');stagingFiles.push(staging);
      await copyFile(input,staging,constants.COPYFILE_EXCL).catch(error=>{if(error.code!=='EEXIST')throw error;});
      const staged=await lstat(staging);if(!staged.isFile()||staged.isSymbolicLink())throw new Error('unsafe_cutover_staging_file');
      await chmod(staging,0o400);await verify(storageRoot,staging,original.input_sha256,Number(original.size_bytes));
      const handle=await open(staging,'r');try{await handle.sync();}finally{await handle.close();}
      const directory=path.join(storageRoot,'captures',newId);ownedFiles.push(directory);
      await receiveCapture(client,storageRoot,{originalFilename:original.filename,mediaType:'application/pdf',
        sha256:original.input_sha256,sizeBytes:Number(original.size_bytes),stagingPath:staging,storagePath:path.join(directory,'received')},
        {captureId:newId,ownerId:original.owner_user_id??undefined,batchId:original.batch_id??undefined,
          workspaceDocumentId:original.workspace_document_id??undefined,contentHint:original.content_hint,
          origin:{...original.origin,originalCaptureId:id,cutoverId:request.cutoverId,reason:'durable_workflow_reprocessing'}});
      entry.workflowRunId=(await client.query('SELECT workflow_run_id FROM source_captures WHERE id=$1',[newId])).rows[0].workflow_run_id;
    }
    for(const id of new Set(request.webSourceIds)){
      const source=(await client.query('SELECT * FROM web_sources WHERE id=$1 FOR UPDATE',[id])).rows[0];
      if(!source)throw new Error('cutover_web_source_missing');
      const checkId=identity(request.cutoverId,id);
      const previous=(await client.query('SELECT workflow_run_id FROM web_source_checks WHERE id=$1',[checkId])).rows[0];
      const entry:Record<string,unknown>={webSourceId:id,checkId,url:source.start_url,originalAcceptedAt:source.created_at};results.push(entry);
      if(previous){Object.assign(entry,{workflowRunId:previous.workflow_run_id,replayed:true});continue;}
      if(!execute)continue;
      const old=(await client.query(`WITH RECURSIVE scope(id) AS(
        SELECT id FROM workflow_runs WHERE subject_kind='web_source' AND subject_id=$1 AND state IN('active','suspended')
        UNION SELECT c.child_id FROM workflow_current_children c JOIN scope parent ON parent.id=c.parent_id)
        SELECT r.id FROM scope JOIN workflow_runs r ON r.id=scope.id WHERE r.state IN('active','suspended')`,[id])).rows;
      for(const run of old)await transition(client,'supersede',{runId:run.id,reason:'retained_original_reprocessing'});
      const documents=(await client.query(`SELECT source_document_id FROM web_snapshots WHERE web_source_id=$1
        UNION SELECT source_document_id FROM source_captures WHERE origin->>'webSourceId'=$1::text AND source_document_id IS NOT NULL`,[id])).rows;
      await endDocuments(client,documents.map(row=>row.source_document_id));
      await client.query(`UPDATE web_source_checks SET status='cancelled',completed_at=now(),updated_at=now(),
        error_message='superseded_by_retained_original_reprocessing' WHERE web_source_id=$1 AND status IN('queued','processing')`,[id]);
      const check=(await client.query(`INSERT INTO web_source_checks(id,web_source_id,trigger_kind,settings_snapshot_json)
        VALUES($1,$2,'manual',$3) RETURNING workflow_run_id`,[checkId,id,{startUrl:source.start_url,
          normalizedUrl:source.normalized_url,crawlConfig:source.crawl_config_json,sourceRights:source.source_rights,
          freshProcessingRun:true,cutoverId:request.cutoverId}])).rows[0];
      entry.workflowRunId=check.workflow_run_id;
    }
    commitAttempted=execute;await client.query(execute?'COMMIT':'ROLLBACK');committed=true;
    return {schemaVersion:'rockingest.workflow-cutover.v1',cutoverId:request.cutoverId,executed:execute,sources:results};
  }catch(error){await client.query('ROLLBACK');throw error;}
  finally{
    client.release();
    for(const file of stagingFiles)await rm(file,{force:true});
    // An uncertain COMMIT may already reference these immutable bytes. Replay
    // the same manifest to resolve it; never remove them on a lost acknowledgment.
    if(!committed&&!commitAttempted)for(const directory of ownedFiles){
      await rm(path.join(directory,'received'),{force:true});
      await rmdir(directory).catch(error=>{if(!['ENOENT','ENOTEMPTY'].includes(error.code))throw error;});
    }
    if(stagingFiles.length)await rmdir(path.join(storageRoot,'reprocessing',request.cutoverId))
      .catch(error=>{if(!['ENOENT','ENOTEMPTY'].includes(error.code))throw error;});
  }
}
