import { evidenceHash, EvidenceReviewError, type EvidenceClient, type EvidencePool } from './evidenceReviewStore.js';
import {createHash,randomUUID} from 'node:crypto';
import sharp from 'sharp';
import {aiExtractionReviewReadiness} from './aiExtractionReview.js';
import { documentSource } from './documentReview.js';
import { openStorageFileInsideRoot } from './routes/documents.js';
import { storageConfig } from './storageConfig.js';
import { TopoExportArtifactSchema } from '@topomare/rockingest-core';
import { automaticTopoIssues, enumerateTopoUnits, extractTopoRecords, independentlyVerifiedPageHashes, pageRecordsSha256, topoPdfLayout, verifyTopoRecords, type TopoIssue, type TopoPage } from './topoRecords.js';
import {citedImageLabelLinked,citedPrintedRouteLabelLinked,compareTopoPasses,planTopoDiscrepancyRetry,
  type TopoModelPass,type TopoImageAssessment} from './topoSourceVerifier.js';
import {webSourceContext} from './webSourceContextStore.js';
import {WEB_REVIEW_RECIPE} from './webSourceContext.js';
import {webTextUnits} from './webSemantics.js';
import {webReviewRecords} from './webReviewRecords.js';

type Row = Record<string, any>;

async function readable(path: unknown): Promise<boolean> {
  if(typeof path!=='string'||!path)return false;
  try {const handle=await openStorageFileInsideRoot(storageConfig.STORAGE_DIR,path);await handle.close();return true;}
  catch {return false;}
}
async function readableHash(path:unknown,expectedSha256:unknown):Promise<boolean> {
  if(typeof path!=='string'||typeof expectedSha256!=='string'||!path||!/^[a-f0-9]{64}$/u.test(expectedSha256))return false;
  return await storageSha256(path)===expectedSha256;
}
export async function storageSha256(path:unknown):Promise<string|null> {
  if(typeof path!=='string'||!path)return null;
  try {const handle=await openStorageFileInsideRoot(storageConfig.STORAGE_DIR,path);
    const hash=createHash('sha256');
    for await(const chunk of handle.createReadStream({autoClose:true}))hash.update(chunk);
    return hash.digest('hex');
  }catch{return null;}
}
async function readableImageHash(path:unknown,expectedSha256:unknown):Promise<boolean> {
  if(typeof path!=='string'||typeof expectedSha256!=='string')return false;
  let handle:Awaited<ReturnType<typeof openStorageFileInsideRoot>>|undefined;
  try {
    handle=await openStorageFileInsideRoot(storageConfig.STORAGE_DIR,path);
    const stat=await handle.stat();
    if(!stat.isFile()||stat.size<16||stat.size>64*1024*1024)return false;
    const bytes=await handle.readFile();
    if(createHash('sha256').update(bytes).digest('hex')!==expectedSha256)return false;
    const metadata=await sharp(bytes,{limitInputPixels:100_000_000}).metadata();
    if(!metadata.width||!metadata.height||metadata.width>20_000||metadata.height>20_000)return false;
    await sharp(bytes,{limitInputPixels:100_000_000}).stats();
    return true;
  }catch{return false;}finally{await handle?.close().catch(()=>undefined);}
}

export async function currentTopoSource(client: EvidenceClient,id:string,
  options:{verifySourceArchive?:boolean;includeRawHtmlForTextComparison?:boolean}={}) {
  const source=await documentSource(client,id);
  const run=(await client.query(`SELECT id,status,page_count,created_at FROM ingestion_runs
    WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0] as Row|undefined;
  const sourceMember=(await client.query(`SELECT origin->>'entryPath' AS "entryPath" FROM source_captures
    WHERE source_document_id=$1 AND origin ? 'entryPath' ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0]?.entryPath as string|undefined;
  const pages=run?(await client.query(`SELECT p.id,p.page_number AS "pageNumber",
    COALESCE(a.payload->>'textContent',p.text_content) AS text,
    COALESCE(p.image_storage_path,v.screenshot_storage_path) AS "imageStoragePath",
    CASE WHEN p.image_storage_path IS NULL THEN v.screenshot_sha256 ELSE NULL END AS "capturedImageSha256",
    p.source_url AS "sourceUrl",p.source_title AS "sourceTitle",
    v.content_storage_path AS "rawStoragePath",v.content_sha256 AS "rawSha256",
    COALESCE(a.payload->'artifact',p.artifact) AS artifact
    FROM source_pages p LEFT JOIN web_snapshot_pages wsp ON wsp.id=p.web_snapshot_page_id
    LEFT JOIN web_page_versions v ON v.id=wsp.web_page_version_id
    LEFT JOIN LATERAL (SELECT payload FROM extraction_artifacts
      WHERE source_page_id=p.id AND artifact_type='ocr_adjudicated_page_v1' ORDER BY created_at DESC,id DESC LIMIT 1) a ON true
    WHERE p.ingestion_run_id=$1 ORDER BY p.page_number,p.id`,[run.id])).rows.map(row=>{
      const artifact=(row.artifact??{}) as Row;
      return {...(row as unknown as TopoPage),sourceMember:String(artifact.sourceMember??artifact.archiveEntryPath??
        artifact.source?.entryPath??sourceMember??'')||null};
    }):[];
  const snapshot=source.source_kind==='web_snapshot'?(await client.query(`SELECT status,page_count,manifest_sha256
    FROM web_snapshots WHERE source_document_id=$1 ORDER BY captured_at DESC,id DESC LIMIT 1`,[source.id])).rows[0] as Row|undefined:undefined;
  // Progress reads still check that the stored source exists. The full archive
  // digest is required by enqueue, finalization, review, approval and export.
  const sourceReadable=!source.metadata?.originalDeletedAt && await (
    options.verifySourceArchive===false?readable(source.storage_path):readableHash(source.storage_path,source.sha256));
  const rawPagesReadable=source.source_kind==='web_snapshot'?(await Promise.all(pages.map(async p=>{
    if(p.rawStoragePath)return readableHash(p.rawStoragePath,p.rawSha256);
    const raw=(p.artifact as Row)?.webSnapshot?.rawHtml as Row|undefined;
    return typeof raw?.sha256==='string'&&/^[a-f0-9]{64}$/u.test(raw.sha256)&&
      raw.storagePath===`blobs/sha256/${raw.sha256.slice(0,2)}/${raw.sha256}`;
  }))).every(Boolean):true;
  const imageHashes=await Promise.all(pages.map(async p=>{
    const actual=await storageSha256(p.imageStoragePath);
    return (p as Row).capturedImageSha256&&actual!==(p as Row).capturedImageSha256?null:actual;
  }));
  const pageImagesReadable=source.media_type==='application/pdf'||source.media_type?.startsWith('image/')
    ?imageHashes.every(Boolean):true;
  if(options.includeRawHtmlForTextComparison&&source.source_kind==='web_snapshot')
    for(const page of pages) {
      if(!page.rawStoragePath)continue;
      let handle:Awaited<ReturnType<typeof openStorageFileInsideRoot>>|undefined;
      try {
        handle=await openStorageFileInsideRoot(storageConfig.STORAGE_DIR,page.rawStoragePath);
        const stat=await handle.stat();
        if(!stat.isFile()||stat.size>8*1024*1024)continue;
        const bytes=await handle.readFile();
        if(createHash('sha256').update(bytes).digest('hex')===page.rawSha256)page.rawHtmlBytes=bytes;
      }catch { /* Missing or changed bytes cannot supply a comparison variant. */ }
      finally {await handle?.close().catch(()=>undefined);}
    }
  const runEvidence={runId:run?.id??null,runStatus:run?.status??null,
    expectedPageCount:snapshot?.page_count??run?.page_count??null,snapshotStatus:snapshot?.status??null,
    sourceMember:sourceMember??null,
    snapshotManifestSha256:snapshot?.manifest_sha256??null,pages:pages.map((p,index)=>({id:p.id,pageNumber:p.pageNumber,
      sourceUrl:p.sourceUrl??null,text:p.text??null,artifact:p.artifact,rawStoragePath:p.rawStoragePath??null,
      rawSha256:p.rawSha256??(p.artifact as Row)?.webSnapshot?.rawHtml?.sha256??null,
      rawArchiveStoragePath:(p.artifact as Row)?.webSnapshot?.rawHtml?.storagePath??null,
      imageStoragePath:p.imageStoragePath??null,
      imageSha256:imageHashes[index]??null}))};
  const runEvidenceSha256=evidenceHash(runEvidence);
  return {source,run,pages,snapshot,sourceReadable:sourceReadable&&rawPagesReadable&&pageImagesReadable,
    imageSha256ByPage:Object.fromEntries(pages.map((p,index)=>[p.id,imageHashes[index]])) as Record<string,string|null>,
    sourceEvidenceSha256:evidenceHash({sourceSha256:source.sha256,runEvidenceSha256}),runEvidenceSha256,
    expectedPageCount:runEvidence.expectedPageCount as number|null,
    captureComplete:run?.status==='completed'&&(!snapshot||snapshot.status==='completed')};
}

export async function latestTopoRevision(client: EvidenceClient,documentId:string): Promise<Row|undefined> {
  return (await client.query(`SELECT r.*,a.id AS approval_id,a.artifact AS approved_artifact,a.artifact_sha256,a.review_set_sha256 AS approval_review_set_sha256
    FROM topo_record_revisions r LEFT JOIN topo_export_approvals a ON a.revision_id=r.id
    WHERE r.source_document_id=$1 ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[documentId])).rows[0] as Row|undefined;
}

export function topoReviewSetSha256(revision:Row):string {
  return evidenceHash({revisionId:revision.id,sourceEvidenceSha256:revision.source_evidence_sha256,
    inventorySha256:revision.inventory_sha256,recordsSha256:revision.records_sha256,
    verificationReceipt:revision.verification_receipt,
    ...(revision.ai_review_set_sha256?{aiExtractionReviewSha256:revision.ai_review_set_sha256}:{}),
    ...(revision.independent_receipt?{independentReceipt:revision.independent_receipt,
      imageAssessments:revision.image_assessments}: {})});
}

export function topoExportArtifact(revision:Row,reviewStatus:'pending'|'approved') {
  return TopoExportArtifactSchema.parse({schemaVersion:revision.independent_receipt?.recipe===WEB_REVIEW_RECIPE?'rockingest.topo-export.v3':revision.independent_receipt?'rockingest.topo-export.v2':'rockingest.topo-export.v1',revisionId:revision.id,
    source:{documentId:revision.source_document_id,sha256:revision.source_sha256,
      evidenceSha256:revision.source_evidence_sha256},run:{id:revision.ingestion_run_id,sha256:revision.run_sha256},
    inventory:{sha256:revision.inventory_sha256,units:revision.source_units},
    records:revision.records,recordsSha256:revision.records_sha256,
    verification:revision.verification_receipt,review:{status:reviewStatus,reviewSetSha256:topoReviewSetSha256(revision)},
    ...(revision.independent_receipt?{independentReceipt:revision.independent_receipt,
      imageAssessments:revision.image_assessments??[]}: {})});
}

export async function enqueueTopoRecords(client:EvidenceClient,id:string) {
  const current=await currentTopoSource(client,id);
  if(!current.run)throw new EvidenceReviewError(409,'topo_run_missing','No ingestion run exists for this source');
  if(!current.captureComplete||!current.sourceReadable||!current.pages.length||
    current.expectedPageCount!=null&&current.expectedPageCount!==current.pages.length||
    current.pages.some((page,index)=>page.pageNumber!==index+1||!current.imageSha256ByPage[page.id]))
    throw new EvidenceReviewError(409,'topo_source_incomplete',
      'A complete capture, exact original bytes and readable page images are required before extraction');
  for(let index=0;index<current.pages.length;index+=4) {
    const batch=current.pages.slice(index,index+4);
    const decoded=await Promise.all(batch.map(page=>readableImageHash(page.imageStoragePath,
      current.imageSha256ByPage[page.id])));
    if(decoded.some(value=>!value))throw new EvidenceReviewError(409,'topo_image_unreadable',
      'At least one source page image cannot be decoded or its bytes changed during preflight');
  }
  const units=enumerateTopoUnits(current.pages);
  const inventorySha256=evidenceHash(units);
  const context=current.source.source_kind==='web_snapshot'?await webSourceContext(client,String(current.run.id),String(current.source.sha256),current.pages,true):undefined;
  if(context?.issues.some(i=>i.code==='retained_links_unavailable'))throw new EvidenceReviewError(409,'topo_source_context_unavailable','Retained source HTML must be available before semantic extraction');
  if(current.source.source_kind==='web_snapshot'&&current.pages.some(page=>
    Array.isArray((page.artifact as Row)?.imageRegions)&&
    (page.artifact as Row).imageRegions.some((region:Row)=>
      typeof region.sourceUrl==='string'&&(!/^[a-f0-9]{64}$/u.test(String(region.sha256??''))||
        !/^blobs\/sha256\/[a-f0-9]{2}\/[a-f0-9]{64}$/u.test(String(region.archiveStoragePath??''))))))
    throw new EvidenceReviewError(409,'topo_image_asset_missing',
      'A referenced source image is absent from the immutable capture archive');
  const prior=(await client.query(`SELECT id,state,completed_pages AS "completedPages",total_pages AS "totalPages"
    FROM topo_record_jobs WHERE source_document_id=$1 AND source_evidence_sha256=$2
    AND COALESCE(input_json->>'recipe','')=$3
    AND state IN ('queued','running','passes_complete','finalizing')
    ORDER BY created_at DESC,id DESC LIMIT 1`,[current.source.id,current.sourceEvidenceSha256,context?WEB_REVIEW_RECIPE:''])).rows[0];
  if(prior)return prior;
  const pages=current.pages.map(page=>({id:page.id,pageNumber:page.pageNumber,sourceUrl:page.sourceUrl??null,
    sourceStoragePath:current.source.storage_path,sourceSha256:current.source.sha256,
    sourceMediaType:current.source.media_type,
    imageStoragePath:page.imageStoragePath,imageSha256:current.imageSha256ByPage[page.id],
    rawStoragePath:page.rawStoragePath??null,
    rawArchiveStoragePath:typeof (page.artifact as Row)?.webSnapshot?.rawHtml?.storagePath==='string'?
      (page.artifact as Row).webSnapshot.rawHtml.storagePath:null,
    rawSha256:page.rawSha256??(page.artifact as Row)?.webSnapshot?.rawHtml?.sha256??null,
    imageRegions:Array.isArray((page.artifact as Row)?.imageRegions)?(page.artifact as Row).imageRegions.map((region:Row,index:number)=>({
      regionKey:String(index),boundingBox:region.boundingBox??null,
      ...(typeof region.sha256==='string'&&typeof region.archiveStoragePath==='string'?{
        sha256:region.sha256,archiveStoragePath:region.archiveStoragePath,
        mediaType:region.mediaType??null,sourceUrl:region.sourceUrl??null}: {})})):[],
    layoutText:topoPdfLayout(page).text||page.text||'',units:units.filter(unit=>unit.pageId===page.id&&(!context||['route_row','place_heading','image_label'].includes(unit.kind))),...(context?{recipe:WEB_REVIEW_RECIPE,contextSha256:context.sha256,
        textUnits:webTextUnits(units.filter(unit=>unit.pageId===page.id)),
        linkedTables:current.pages.filter(target=>{
          const own=context.pages.find(p=>p.pageId===page.id)!,other=context.pages.find(p=>p.pageId===target.id)!;
          return other.language===own.language&&own.links.some(link=>context.pages.some(p=>p.familyKey===other.familyKey&&current.pages.find(raw=>raw.id===p.pageId)?.sourceUrl===link.url));
        }).map(target=>({pageId:target.id,sourceUrl:target.sourceUrl,headings:((target.artifact as Row)?.sections??[]).filter((s:Row)=>s.headingLevel<=3).map((s:Row)=>s.heading),
          tables:((target.artifact as Row)?.tables??[]).map((t:Row)=>({headers:t.headers,rows:(t.rows??[]).map((r:Row)=>r.text)}))})).filter(t=>t.tables.length),
        sourceContext:context.pages.filter(p=>p.groupKey===context.pages.find(p=>p.pageId===page.id)?.groupKey).map(p=>({
          ...p,sourceUrl:current.pages.find(page=>page.id===p.pageId)?.sourceUrl,
          headings:((current.pages.find(page=>page.id===p.pageId)?.artifact as Row)?.sections??[]).filter((s:Row)=>s.headingLevel<=3).map((s:Row)=>({level:s.headingLevel,text:s.heading}))}))}: {})}));
  if(context)pages.sort((a,b)=>context.pages.find(p=>p.pageId===a.id)!.order-context.pages.find(p=>p.pageId===b.id)!.order);
  const result=(await client.query(`INSERT INTO topo_record_jobs(source_document_id,ingestion_run_id,source_sha256,
    source_evidence_sha256,run_sha256,inventory_sha256,input_json,total_pages)
    VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8)
    RETURNING id,state,completed_pages AS "completedPages",total_pages AS "totalPages"`,
    [current.source.id,current.run.id,current.source.sha256,current.sourceEvidenceSha256,
      current.runEvidenceSha256,inventorySha256,JSON.stringify({pages,...(context?{recipe:WEB_REVIEW_RECIPE,contextSha256:context.sha256}: {})}),pages.length])).rows[0]!;
  if(context)await client.query(`UPDATE topo_record_jobs SET state='failed',error_code='superseded_topo_recipe',
    next_retry_at='infinity',lease_expires_at=NULL,updated_at=now() WHERE ingestion_run_id=$1 AND id<>$2
    AND COALESCE(input_json->>'recipe','')<>$3 AND state<>'succeeded'`,[current.run.id,result.id,WEB_REVIEW_RECIPE]);
  return result;
}

/** Enqueue complete sources without requiring a reviewer to start processing. */
export async function enqueueUnattendedTopoOnce(database:import('./evidenceReviewStore.js').EvidencePool,
  sourceDocumentIds?:readonly string[]){
  const client=await database.connect();
  try{
    await client.query('BEGIN');
    await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-unattended-topo'))");
    const source=(await client.query(`SELECT r.source_document_id FROM ingestion_runs r
      JOIN source_cycles cycle ON cycle.id=r.id WHERE r.status='completed' AND cycle.state='active'
      AND rockingest_page_adjudications_complete(r.id)
      AND ($1::uuid[] IS NULL OR r.source_document_id=ANY($1))
      AND rockingest_automation_allowed() AND NOT EXISTS(SELECT 1 FROM source_retirements WHERE source_id=r.source_document_id)
      AND NOT EXISTS(SELECT 1 FROM source_purge_intents WHERE source_document_id=r.source_document_id)
      AND NOT EXISTS(SELECT 1 FROM ingestion_runs newer WHERE newer.source_document_id=r.source_document_id AND newer.created_at>r.created_at)
      AND (NOT EXISTS(SELECT 1 FROM topo_record_jobs job WHERE job.ingestion_run_id=r.id)
        OR EXISTS(SELECT 1 FROM topo_record_jobs job WHERE job.ingestion_run_id=r.id
          AND job.state='failed' AND job.error_code IN('stale_topo_job','stale_topo_inventory')
          AND NOT EXISTS(SELECT 1 FROM topo_record_jobs newer WHERE newer.ingestion_run_id=r.id
            AND (newer.created_at,newer.id)>(job.created_at,job.id)))
        OR EXISTS(SELECT 1 FROM topo_record_jobs job
          JOIN topo_record_revisions revision ON revision.id=job.revision_id
          WHERE job.ingestion_run_id=r.id AND job.state='succeeded'
            AND revision.verification_receipt->>'ready'='false'
            AND NOT EXISTS(SELECT 1 FROM topo_record_jobs newer WHERE newer.ingestion_run_id=r.id
              AND (newer.created_at,newer.id)>(job.created_at,job.id))
            AND (job.updated_at<=now()-interval '24 hours' OR
              (SELECT revision FROM processing_settings WHERE singleton)>
                COALESCE((SELECT max(call.settings_revision) FROM agent_calls call WHERE call.job_id=job.id),0))))
      AND NOT EXISTS(SELECT 1 FROM source_pipeline_progress progress WHERE progress.ingestion_run_id=r.id AND progress.next_retry_at>now())
      ORDER BY r.created_at,r.id LIMIT 1`,[sourceDocumentIds??null])).rows[0];
    if(source){try{await enqueueTopoRecords(client,String(source.source_document_id));}
      catch(error){if(!(error instanceof EvidenceReviewError&&error.statusCode===409))throw error;
        await client.query(`INSERT INTO source_pipeline_progress(ingestion_run_id,next_retry_at,error_code)
          SELECT id,now()+interval '1 minute',$2 FROM ingestion_runs WHERE source_document_id=$1
          ORDER BY created_at DESC LIMIT 1 ON CONFLICT(ingestion_run_id) DO UPDATE
          SET next_retry_at=EXCLUDED.next_retry_at,error_code=EXCLUDED.error_code,updated_at=now()`,
          [source.source_document_id,error.code]);}}
    await client.query('COMMIT');
  }catch(error){await client.query('ROLLBACK').catch(()=>undefined);throw error;}finally{client.release();}
}

/** Called by the admitted finalizer after the immutable model passes exist. */
export async function materializeTopoJob(client:EvidenceClient,job:Row) {
  if((await client.query(`SELECT 1 FROM topo_record_jobs WHERE ingestion_run_id=$1
    AND (created_at,id)>(SELECT created_at,id FROM topo_record_jobs WHERE id=$2) LIMIT 1`,
    [job.ingestion_run_id,job.id])).rows.length)
    throw new EvidenceReviewError(409,'stale_topo_job','A successor extraction owns the current source review');
  const current=await currentTopoSource(client,String(job.source_document_id),
    {includeRawHtmlForTextComparison:true});
  if(!current.run||current.sourceEvidenceSha256!==job.source_evidence_sha256||current.runEvidenceSha256!==job.run_sha256||
    current.source.sha256!==job.source_sha256||!current.captureComplete||!current.sourceReadable)
    throw new EvidenceReviewError(409,'stale_topo_job','Source or run evidence changed while the topo job was queued');
  const units=enumerateTopoUnits(current.pages);
  const context=job.input_json?.recipe===WEB_REVIEW_RECIPE?await webSourceContext(client,String(current.run!.id),String(current.source.sha256),current.pages):undefined;
  if(context&&context.sha256!==job.input_json.contextSha256)throw new EvidenceReviewError(409,'stale_topo_job','Retained source context differs from the queued recipe');
  if(evidenceHash(units)!==job.inventory_sha256)
    throw new EvidenceReviewError(409,'stale_topo_inventory','Source inventory changed while the topo job was queued');
  const passes=(await client.query(`SELECT p.*,
    (c.state='succeeded' AND c.job_id=p.job_id AND c.model=p.model
      AND c.task IN('topo_extraction','topo_verification')
      AND receipt.output_sha256=p.agent_output_sha256) AS controller_verified
    FROM topo_model_passes p LEFT JOIN agent_calls c ON c.id=p.agent_call_id
    LEFT JOIN agent_attempt_receipts receipt ON receipt.call_id=c.id WHERE p.job_id=$1
    ORDER BY p.source_page_id,p.pass_kind,p.pass_number`,[job.id])).rows as unknown as TopoModelPass[];
  const comparison=compareTopoPasses({units,records:context?webReviewRecords(units,current.pages,context):extractTopoRecords(units,current.pages),pages:current.pages,
    ...(context?{webContext:context}:{}),
    passes,sourceEvidenceSha256:current.sourceEvidenceSha256,inventorySha256:job.inventory_sha256,
    sourceSha256:current.source.sha256,runSha256:current.runEvidenceSha256,
    imageSha256ByPage:current.imageSha256ByPage as Record<string,string>});
  const records=comparison.records;
  const independentReceipt={schemaVersion:1,jobId:job.id,sourceEvidenceSha256:current.sourceEvidenceSha256,
    sourceSha256:current.source.sha256,runSha256:current.runEvidenceSha256,
    inventorySha256:job.inventory_sha256,recordsSha256:evidenceHash(records),
    censusSha256:comparison.censusSha256,confirmedEmptyPageIds:comparison.confirmedEmptyPageIds,
    issues:comparison.issues,...(context?{recipe:WEB_REVIEW_RECIPE,contextSha256:context.sha256,context:comparison.context}: {})};
  const receipt=verifyTopoRecords(units,records,{expectedPageCount:current.expectedPageCount,
    actualPageCount:current.pages.length,captureComplete:current.captureComplete,sourceReadable:current.sourceReadable,
    pages:current.pages,independentSourceCheckPassed:comparison.issues.length===0,...(context?{semanticWebPageIds:current.pages.map(p=>p.id)}:{}),
    verifiedPageRecordHashes:independentlyVerifiedPageHashes(units,records,independentReceipt),
    externalIssues:comparison.issues,assessedPageImages:comparison.assessments.filter(a=>a.decision!=='unresolved').map(a=>a.pageId),
    confirmedEmptyPageIds:comparison.confirmedEmptyPageIds});
  const automaticIssues=automaticTopoIssues(receipt);
  if(automaticIssues.length){
    const retryPlan=planTopoDiscrepancyRetry(automaticIssues,units);
    if(!retryPlan.length)throw new EvidenceReviewError(409,'topo_automatic_verification_incomplete',
      'Source verification still requires automatic recovery: '+[...new Set(automaticIssues.map(issue=>issue.code))].join(', '));
    await client.query(`UPDATE topo_record_jobs SET state='queued',discrepancy_retry_count=discrepancy_retry_count+1,
      input_json=input_json || jsonb_build_object('retryPlan',$2::jsonb,'verificationIssues',$3::jsonb),
      next_retry_at=now(),updated_at=now() WHERE id=$1`,[job.id,JSON.stringify(retryPlan),JSON.stringify(automaticIssues)]);
    return null;
  }
  await client.query(`INSERT INTO topo_source_checks(job_id,source_evidence_sha256,source_sha256,
    run_sha256,inventory_sha256,records_sha256,census_sha256,issues)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb)`,
    [job.id,current.sourceEvidenceSha256,current.source.sha256,current.runEvidenceSha256,
      job.inventory_sha256,receipt.recordsSha256,comparison.censusSha256,
      JSON.stringify(comparison.issues)]);
  for(const assessment of comparison.assessments)await client.query(`INSERT INTO topo_image_assessments(
    job_id,source_page_id,image_sha256,region_key,decision,labels,source_pass_id,source_asset_sha256)
    VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8)`,[job.id,assessment.pageId,assessment.imageSha256,
      assessment.regionKey,assessment.decision,JSON.stringify(assessment.labels),assessment.sourcePassId,
      assessment.sourceAssetSha256??null]);
  const row=(await client.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,
    source_sha256,run_sha256,source_evidence_sha256,inventory_sha256,records_sha256,
    source_units,records,verification_receipt,topo_job_id,independent_receipt,image_assessments)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10::jsonb,$11,$12::jsonb,$13::jsonb)
    RETURNING id`,[current.source.id,current.run.id,current.source.sha256,current.runEvidenceSha256,
      current.sourceEvidenceSha256,receipt.inventorySha256,receipt.recordsSha256,JSON.stringify(units),
      JSON.stringify(records),JSON.stringify(receipt),job.id,JSON.stringify(independentReceipt),
      JSON.stringify(comparison.assessments)])).rows[0]!;
  await client.query(`UPDATE topo_record_jobs SET state='succeeded',revision_id=$2,
    lease_expires_at=NULL,updated_at=now() WHERE id=$1`,[job.id,row.id]);
  return row.id as string;
}

export async function advanceTopoJobsOnce(pool:EvidencePool):Promise<boolean> {
  const client=await pool.connect();
  let job:Row|undefined;
  try {
    await client.query('BEGIN');
    await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-evidence-review'))");
    job=(await client.query(`SELECT * FROM topo_record_jobs WHERE state='passes_complete'
      ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1`)).rows[0];
    if(!job) {await client.query('COMMIT');return false;}
    await client.query('SELECT id FROM source_documents WHERE id=$1 FOR UPDATE',[job.source_document_id]);
    await client.query(`UPDATE topo_record_jobs SET state='finalizing',updated_at=now() WHERE id=$1`,[job.id]);
    await materializeTopoJob(client,job);
    await client.query('COMMIT');
    return true;
  }catch(error) {
    await client.query('ROLLBACK').catch(()=>undefined);
    if(job)await client.query(`UPDATE topo_record_jobs SET state='failed',error_code=$2,
      lease_expires_at=NULL,updated_at=now() WHERE id=$1 AND state='passes_complete'`,
      [job.id,error instanceof EvidenceReviewError?error.code:'topo_verification_failed']).catch(()=>undefined);
    throw error;
  }finally{client.release();}
}

export async function rebuildTopoRecords(client: EvidenceClient,id:string) {
  const current=await currentTopoSource(client,id);
  if(!current.run)throw new EvidenceReviewError(409,'topo_run_missing','No ingestion run exists for this source');
  const units=enumerateTopoUnits(current.pages);
  const prior=await latestTopoRevision(client,String(current.source.id));
  const preserve=prior?.source_evidence_sha256===current.sourceEvidenceSha256&&
    prior.inventory_sha256===evidenceHash(units)&&prior.independent_receipt;
  const records=preserve?prior.records:extractTopoRecords(units,current.pages);
  const visualRows=(await client.query(`SELECT DISTINCT ON(source_page_id) source_page_id,page_records_sha256,decision
    FROM topo_page_visual_checks WHERE source_document_id=$1 AND source_evidence_sha256=$2
    ORDER BY source_page_id,created_at DESC,id DESC`,[current.source.id,current.sourceEvidenceSha256])).rows as Row[];
  const verifiedPageRecordHashes={...independentlyVerifiedPageHashes(units,records,preserve?prior.independent_receipt:null,prior?.records??records),
    ...Object.fromEntries(visualRows.filter(row=>row.decision==='verified'&&
      row.page_records_sha256===pageRecordsSha256(units,records,String(row.source_page_id)))
      .map(row=>[String(row.source_page_id),String(row.page_records_sha256)]))};
  const receipt=verifyTopoRecords(units,records,{expectedPageCount:current.expectedPageCount,
    actualPageCount:current.pages.length,captureComplete:current.captureComplete,
    sourceReadable:current.sourceReadable,pages:current.pages,verifiedPageRecordHashes,
    pagesNeedingCorrection:visualRows.filter(row=>row.decision==='needs_correction').map(row=>String(row.source_page_id)),
    independentSourceCheckPassed:preserve&&prior.independent_receipt.issues.length===0,
    externalIssues:preserve?prior.independent_receipt.issues:[],
    confirmedEmptyPageIds:preserve?prior.independent_receipt.confirmedEmptyPageIds??[]:[],
    assessedPageImages:preserve?prior.image_assessments.filter((a:Row)=>a.decision!=='unresolved').map((a:Row)=>a.pageId):[]});
  const row=(await client.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,source_sha256,run_sha256,
    source_evidence_sha256,inventory_sha256,records_sha256,source_units,records,verification_receipt,
    topo_job_id,independent_receipt,image_assessments)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10::jsonb,$11,$12::jsonb,$13::jsonb) RETURNING id,created_at`,
  [current.source.id,current.run.id,current.source.sha256,current.runEvidenceSha256,current.sourceEvidenceSha256,
    receipt.inventorySha256,receipt.recordsSha256,JSON.stringify(units),JSON.stringify(records),JSON.stringify(receipt),
    preserve?prior.topo_job_id:null,preserve?JSON.stringify(prior.independent_receipt):null,
    preserve?JSON.stringify(prior.image_assessments):null])).rows[0]!;
  return {id:row.id,createdAt:row.created_at,receipt,reviewSetSha256:topoReviewSetSha256({
    id:row.id,source_evidence_sha256:current.sourceEvidenceSha256,inventory_sha256:receipt.inventorySha256,
    records_sha256:receipt.recordsSha256,verification_receipt:receipt,
    independent_receipt:preserve?prior.independent_receipt:null,
    image_assessments:preserve?prior.image_assessments:null})};
}

export async function recordTopoVisualCheck(client:EvidenceClient,id:string,pageId:string,input:{
  requestId:string;revisionId:string;sourceEvidenceSha256:string;decision:'verified'|'needs_correction';note:string
},reviewerUserId:string) {
  const current=await currentTopoSource(client,id);
  const revision=await latestTopoRevision(client,String(current.source.id));
  if(!revision||revision.id!==input.revisionId||current.sourceEvidenceSha256!==input.sourceEvidenceSha256||
    revision.source_evidence_sha256!==current.sourceEvidenceSha256)
    throw new EvidenceReviewError(409,'stale_topo_review','Source or record revision changed; reload before checking the page');
  const page=current.pages.find(p=>p.id===pageId);
  if(!page||!page.imageStoragePath||!await readable(page.imageStoragePath))
    throw new EvidenceReviewError(409,'source_image_unavailable','The exact page image is unavailable for visual checking');
  if(input.decision==='verified') {
    const latest=(await client.query(`SELECT decision,created_at FROM topo_page_visual_checks
      WHERE source_document_id=$1 AND source_page_id=$2 ORDER BY created_at DESC,id DESC LIMIT 1`,
      [current.source.id,pageId])).rows[0];
    if(latest?.decision==='needs_correction') {
      const corrected=(await client.query(`SELECT 1 FROM topo_record_corrections c
        JOIN topo_record_revisions r ON r.id=c.to_revision_id
        WHERE r.source_document_id=$1 AND c.source_page_id=$2 AND c.created_at>$3 LIMIT 1`,
        [current.source.id,pageId,latest.created_at])).rows[0];
      if(!corrected)throw new EvidenceReviewError(409,'topo_correction_required',
        'A source-bound record correction is required before this page can be verified');
    }
  }
  const hash=pageRecordsSha256(revision.source_units,revision.records,pageId);
  const result=(await client.query(`INSERT INTO topo_page_visual_checks(revision_id,source_document_id,source_page_id,
    source_evidence_sha256,page_records_sha256,decision,note,reviewer_user_id,request_id)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id`,
    [revision.id,current.source.id,pageId,current.sourceEvidenceSha256,hash,input.decision,input.note,reviewerUserId,input.requestId])).rows[0]!;
  return {id:result.id,pageId,decision:input.decision,pageRecordsSha256:hash};
}

export async function resolveTopoIssue(client:EvidenceClient,id:string,input:{requestId:string;revisionId:string;
  sourceEvidenceSha256:string;issueSha256:string;recordKey:string;fieldName:string;
  correctedValue?:unknown;citedSourceUnitKey:string;reason:string},reviewerUserId:string) {
  if(input.correctedValue===undefined)throw new EvidenceReviewError(400,'topo_value_required','A corrected field value is required');
  const current=await currentTopoSource(client,id);
  const prior=await latestTopoRevision(client,String(current.source.id));
  if(!prior||prior.id!==input.revisionId||prior.source_evidence_sha256!==current.sourceEvidenceSha256||
    input.sourceEvidenceSha256!==current.sourceEvidenceSha256||!prior.independent_receipt)
    throw new EvidenceReviewError(409,'stale_topo_review','Source or record revision changed; reload before resolving the issue');
  const issues=prior.verification_receipt.issues as Row[];
  const target=issues.find(issue=>evidenceHash(issue)===input.issueSha256);
  const pageCorrection=target?.code==='page_needs_correction';
  if(!target||!pageCorrection&&(!target.field||!target.sourceUnitKey||target.field!==input.fieldName||
    target.recordKey&&target.recordKey!==input.recordKey))
    throw new EvidenceReviewError(409,'stale_topo_issue','The selected issue no longer matches this record field');
  const units=prior.source_units as ReturnType<typeof enumerateTopoUnits>;
  const cited=units.find(unit=>unit.key===input.citedSourceUnitKey);
  const records=structuredClone(prior.records) as ReturnType<typeof extractTopoRecords>;
  const record=records.find(candidate=>candidate.key===input.recordKey);
  if(!record||!pageCorrection&&record.sourceUnitKey!==target.sourceUnitKey||!cited||
    cited.pageId!==units.find(unit=>unit.key===record.sourceUnitKey)?.pageId||
    pageCorrection&&cited.pageId!==target.pageId)
    throw new EvidenceReviewError(400,'topo_citation_invalid','Correction must cite a source unit on the record page');
  if(!Object.prototype.hasOwnProperty.call(record.fields,input.fieldName)||
    evidenceHash(record.fields[input.fieldName])===evidenceHash(input.correctedValue))
    throw new EvidenceReviewError(400,'topo_correction_unchanged',
      'Choose an existing record field and change its value using the cited source');
  const previousValue=record.fields[input.fieldName];
  record.fields[input.fieldName]=input.correctedValue;
  record.citations[input.fieldName]={sourceUnitKey:cited.key,pageId:cited.pageId,
    sourceText:cited.rawText,locator:cited.locator};
  record.extraction='human';
  const independentIssues=(prior.independent_receipt.issues as Row[]).filter(issue=>evidenceHash(issue)!==input.issueSha256);
  const independentReceipt={...prior.independent_receipt,recordsSha256:evidenceHash(records),issues:independentIssues,
    resolvedIssueHashes:[...new Set([...(prior.independent_receipt.resolvedIssueHashes??[]),input.issueSha256])]};
  const visualRows=(await client.query(`SELECT DISTINCT ON(source_page_id) source_page_id,page_records_sha256,decision
    FROM topo_page_visual_checks WHERE source_document_id=$1 AND source_evidence_sha256=$2
    ORDER BY source_page_id,created_at DESC,id DESC`,[current.source.id,current.sourceEvidenceSha256])).rows as Row[];
  const verifiedPageRecordHashes={...independentlyVerifiedPageHashes(units,records,prior.independent_receipt,prior?.records??records),
    ...Object.fromEntries(visualRows.filter(row=>row.decision==='verified'&&
      row.page_records_sha256===pageRecordsSha256(units,records,String(row.source_page_id)))
      .map(row=>[String(row.source_page_id),String(row.page_records_sha256)]))};
  const receipt=verifyTopoRecords(units,records,{expectedPageCount:current.expectedPageCount,
    actualPageCount:current.pages.length,captureComplete:current.captureComplete,
    sourceReadable:current.sourceReadable,pages:current.pages,verifiedPageRecordHashes,
    pagesNeedingCorrection:visualRows.filter(row=>row.decision==='needs_correction').map(row=>String(row.source_page_id)),
    independentSourceCheckPassed:independentIssues.length===0,externalIssues:independentIssues as TopoIssue[],
    ...(prior.independent_receipt.recipe===WEB_REVIEW_RECIPE?{semanticWebPageIds:current.pages.map(p=>p.id)}:{}),
    confirmedEmptyPageIds:prior.independent_receipt.confirmedEmptyPageIds??[],
    assessedPageImages:(prior.image_assessments??[]).filter((a:Row)=>a.decision!=='unresolved').map((a:Row)=>a.pageId)});
  if(receipt.issues.some(issue=>issue.code==='field_mismatch'&&issue.recordKey===record.key&&issue.field===input.fieldName||
    issue.code==='unsupported_field_value'&&issue.recordKey===record.key&&issue.field===input.fieldName))
    throw new EvidenceReviewError(409,'topo_correction_unsupported','Corrected value does not match the cited original source');
  const row=(await client.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,
    source_sha256,run_sha256,source_evidence_sha256,inventory_sha256,records_sha256,source_units,
    records,verification_receipt,topo_job_id,independent_receipt,image_assessments)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10::jsonb,$11,$12::jsonb,$13::jsonb)
    RETURNING id`,[prior.source_document_id,prior.ingestion_run_id,prior.source_sha256,prior.run_sha256,
      prior.source_evidence_sha256,prior.inventory_sha256,receipt.recordsSha256,JSON.stringify(units),
      JSON.stringify(records),JSON.stringify(receipt),prior.topo_job_id,JSON.stringify(independentReceipt),
      JSON.stringify(prior.image_assessments??[])])).rows[0]!;
  await client.query(`INSERT INTO topo_record_corrections(from_revision_id,to_revision_id,
    source_evidence_sha256,issue_sha256,record_key,source_page_id,field_name,previous_value,corrected_value,
    cited_source_unit_key,reason,reviewer_user_id,request_id)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10,$11,$12,$13)`,
    [prior.id,row.id,current.sourceEvidenceSha256,input.issueSha256,input.recordKey,cited.pageId,input.fieldName,
      previousValue===undefined?null:JSON.stringify(previousValue),JSON.stringify(input.correctedValue),
      cited.key,input.reason,reviewerUserId,input.requestId]);
  return {revisionId:row.id,receipt};
}

export async function resolveTopoImageIssue(client:EvidenceClient,id:string,input:{requestId:string;
  revisionId:string;sourceEvidenceSha256:string;issueSha256:string;pageId:string;
  regionKey:string;decision:'cited_labels'|'no_route_labels'|'unlinked_labels';
  sourceAssetSha256?:string|undefined;labels:string[];reason:string},reviewerUserId:string) {
  const current=await currentTopoSource(client,id);
  const prior=await latestTopoRevision(client,String(current.source.id));
  if(!prior||prior.id!==input.revisionId||!prior.independent_receipt||
    prior.source_evidence_sha256!==current.sourceEvidenceSha256||
    input.sourceEvidenceSha256!==current.sourceEvidenceSha256)
    throw new EvidenceReviewError(409,'stale_topo_review','Source or record revision changed; reload before resolving the image');
  const target=(prior.verification_receipt.issues as TopoIssue[]).find(issue=>
    evidenceHash(issue)===input.issueSha256&&
    ['image_unresolved','image_assessment_contradiction','uncited_image_label','image_region_unassessed',
      'image_pass_disagreement','model_image_region_mismatch'].includes(issue.code)&&
    issue.pageId===input.pageId&&issue.field===input.regionKey);
  const assessment=(prior.image_assessments as TopoImageAssessment[]).find(item=>
    item.pageId===input.pageId&&item.regionKey===input.regionKey);
  // A model can call a gallery photo "no_route_labels" when it contains
  // numbered marks that are unrelated to the printed table. Let a reviewer
  // challenge that assessment by its hash after checking the original asset.
  const assessmentChallenge=!target&&input.decision==='unlinked_labels'&&
    assessment?.decision==='no_route_labels'&&evidenceHash(assessment)===input.issueSha256;
  const page=current.pages.find(item=>item.id===input.pageId);
  const units=prior.source_units as ReturnType<typeof enumerateTopoUnits>;
  const records=prior.records as ReturnType<typeof extractTopoRecords>;
  const expectedRegions=units
    .filter(unit=>unit.pageId===input.pageId&&unit.kind==='image_region')
    .map(unit=>String(unit.locator.imageRegionIndex));
  const regionExists=(expectedRegions.length?expectedRegions:['page']).includes(input.regionKey);
  if(!target&&!assessmentChallenge||!page||!regionExists||assessment?.humanCorrectionId||
    target&&(target.code==='image_region_unassessed')!==!assessment||
    assessment&&assessment.imageSha256!==current.imageSha256ByPage[input.pageId]||
    !await readableImageHash(current.pages.find(page=>page.id===input.pageId)?.imageStoragePath,
      current.imageSha256ByPage[input.pageId]))
    throw new EvidenceReviewError(409,'stale_topo_image','The selected image region or its exact pixels changed');
  if(input.decision==='cited_labels'||input.decision==='unlinked_labels') {
    const visual=(await client.query(`SELECT decision,source_evidence_sha256,page_records_sha256
      FROM topo_page_visual_checks WHERE source_document_id=$1 AND source_page_id=$2
      ORDER BY created_at DESC,id DESC LIMIT 1`,[current.source.id,input.pageId])).rows[0];
    if(visual?.decision!=='verified'||visual.source_evidence_sha256!==current.sourceEvidenceSha256||
      visual.page_records_sha256!==pageRecordsSha256(units,records,input.pageId))
      throw new EvidenceReviewError(409,'topo_visual_check_required',
        'Verify the exact page image and printed route records before assessing diagram labels');
  }
  const pageUnits=units.filter(unit=>unit.pageId===input.pageId);
  if(input.decision==='unlinked_labels') {
    const regionIndex=Number(input.regionKey);
    const region=Array.isArray((page.artifact as Row)?.imageRegions)&&
      Number.isSafeInteger(regionIndex)&&String(regionIndex)===input.regionKey?
      (page.artifact as Row).imageRegions[regionIndex] as Row|undefined:undefined;
    const assetSha256=region?.sha256;
    const assetPath=region?.archiveStoragePath;
    if(current.source.source_kind!=='web_snapshot'||!assetSha256||
      input.sourceAssetSha256!==assetSha256||
      assetPath!==`blobs/sha256/${assetSha256.slice(0,2)}/${assetSha256}`||
      !(await client.query(`SELECT 1 FROM source_asset_evidence
        WHERE source_document_id=$1 AND source_page_id=$2
        AND source_locator->>'originalAssetSha256'=$3 LIMIT 1`,
      [current.source.id,input.pageId,assetSha256])).rows.length)
      throw new EvidenceReviewError(409,'topo_image_asset_unbound',
        'The exact captured image asset is not bound to this page and region');
  }
  if(input.decision==='no_route_labels'&&(input.labels.length||input.regionKey==='page'&&
    units.some(unit=>
      unit.pageId===input.pageId&&unit.kind==='image_label'))||
    input.decision==='cited_labels'&&(!input.labels.length||
      new Set(input.labels).size!==input.labels.length||input.labels.some(label=>
        !label.trim()||!citedImageLabelLinked(pageUnits,records,label)&&
        !citedPrintedRouteLabelLinked(pageUnits,records,input.pageId,label)))||
    input.decision==='unlinked_labels'&&(!input.labels.length||
      input.labels.some(label=>!label.trim()))||
    input.decision!=='unlinked_labels'&&input.sourceAssetSha256!==undefined)
    throw new EvidenceReviewError(400,'topo_image_labels_invalid',
      'Image labels must be supported by the selected source image decision');
  const correctionId=randomUUID();
  const imageAssessments=assessment?(prior.image_assessments as TopoImageAssessment[]).map(item=>
    item===assessment?{...item,decision:input.decision,labels:input.labels,humanCorrectionId:correctionId,
      ...(input.sourceAssetSha256?{sourceAssetSha256:input.sourceAssetSha256}:{})}:item):
    [...(prior.image_assessments as TopoImageAssessment[]),{pageId:input.pageId,
      imageSha256:current.imageSha256ByPage[input.pageId]!,regionKey:input.regionKey,
      decision:input.decision,labels:input.labels,sourcePassId:null,humanCorrectionId:correctionId,
      ...(input.sourceAssetSha256?{sourceAssetSha256:input.sourceAssetSha256}:{})}];
  const correctedImageCodes=new Set(['image_unresolved','image_assessment_contradiction','uncited_image_label',
    'image_region_unassessed','image_pass_disagreement','model_image_region_mismatch']);
  const correctedIssueHashes=(prior.independent_receipt.issues as TopoIssue[]).filter(issue=>
    correctedImageCodes.has(issue.code)&&issue.pageId===input.pageId&&issue.field===input.regionKey)
    .map(evidenceHash);
  const independentIssues=(prior.independent_receipt.issues as TopoIssue[]).filter(issue=>
    !correctedIssueHashes.includes(evidenceHash(issue)));
  const independentReceipt={...prior.independent_receipt,issues:independentIssues,
    resolvedIssueHashes:[...new Set([...(prior.independent_receipt.resolvedIssueHashes??[]),...correctedIssueHashes])]};
  const visualRows=(await client.query(`SELECT DISTINCT ON(source_page_id) source_page_id,page_records_sha256,decision
    FROM topo_page_visual_checks WHERE source_document_id=$1 AND source_evidence_sha256=$2
    ORDER BY source_page_id,created_at DESC,id DESC`,[current.source.id,current.sourceEvidenceSha256])).rows as Row[];
  const verifiedPageRecordHashes={...independentlyVerifiedPageHashes(units,records,prior.independent_receipt,prior?.records??records),
    ...Object.fromEntries(visualRows.filter(row=>row.decision==='verified'&&
      row.page_records_sha256===pageRecordsSha256(units,records,String(row.source_page_id)))
      .map(row=>[String(row.source_page_id),String(row.page_records_sha256)]))};
  const receipt=verifyTopoRecords(units,records,{expectedPageCount:current.expectedPageCount,
    actualPageCount:current.pages.length,captureComplete:current.captureComplete,
    sourceReadable:current.sourceReadable,pages:current.pages,verifiedPageRecordHashes,
    pagesNeedingCorrection:visualRows.filter(row=>row.decision==='needs_correction').map(row=>String(row.source_page_id)),
    independentSourceCheckPassed:independentIssues.length===0,externalIssues:independentIssues,
    ...(prior.independent_receipt.recipe===WEB_REVIEW_RECIPE?{semanticWebPageIds:current.pages.map(p=>p.id)}:{}),
    confirmedEmptyPageIds:prior.independent_receipt.confirmedEmptyPageIds??[],
    assessedPageImages:imageAssessments.filter(item=>item.decision!=='unresolved').map(item=>item.pageId)});
  const row=(await client.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,
    source_sha256,run_sha256,source_evidence_sha256,inventory_sha256,records_sha256,source_units,
    records,verification_receipt,topo_job_id,independent_receipt,image_assessments)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10::jsonb,$11,$12::jsonb,$13::jsonb)
    RETURNING id`,[prior.source_document_id,prior.ingestion_run_id,prior.source_sha256,prior.run_sha256,
      prior.source_evidence_sha256,prior.inventory_sha256,receipt.recordsSha256,JSON.stringify(units),
      JSON.stringify(records),JSON.stringify(receipt),prior.topo_job_id,JSON.stringify(independentReceipt),
      JSON.stringify(imageAssessments)])).rows[0]!;
  await client.query(`INSERT INTO topo_image_corrections(id,from_revision_id,to_revision_id,
    source_evidence_sha256,issue_sha256,source_page_id,image_sha256,region_key,decision,labels,source_asset_sha256,
    reason,reviewer_user_id,request_id)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12,$13,$14)`,
    [correctionId,prior.id,row.id,current.sourceEvidenceSha256,input.issueSha256,input.pageId,
      current.imageSha256ByPage[input.pageId],input.regionKey,input.decision,JSON.stringify(input.labels),
      input.sourceAssetSha256??null,input.reason,
      reviewerUserId,input.requestId]);
  return {revisionId:row.id,receipt};
}

export async function topoWorkspaceProjection(client: EvidenceClient,id:string) {
  const source=await documentSource(client,id);
  const revision=await latestTopoRevision(client,String(source.id));
  const job=(await client.query(`SELECT id,state,completed_pages AS "completedPages",
    total_pages AS "totalPages",attempt_count AS "attemptCount",error_code AS "errorCode",
    created_at AS "createdAt" FROM topo_record_jobs WHERE source_document_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0]??null;
  const jobActive=Boolean(job&&['queued','running','passes_complete','finalizing'].includes(String(job.state)));
  const current=await currentTopoSource(client,id,{verifySourceArchive:Boolean(revision)&&!jobActive});
  const approvedRevisions=(await client.query(`SELECT revision_id AS "revisionId",artifact_sha256 AS "artifactSha256",
    created_at AS "createdAt" FROM topo_export_approvals WHERE source_document_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 20`,[current.source.id])).rows;
  const capturedAssets=current.source.source_kind==='web_snapshot'?(await client.query(`
    SELECT e.source_page_id AS "pageId",e.source_locator->>'originalAssetSha256' AS "sha256",
      e.source_asset_id AS "assetId"
    FROM source_asset_evidence e JOIN source_assets a ON a.id=e.source_asset_id
    WHERE e.source_document_id=$1 AND a.asset_type='captured_image'
      AND e.source_page_id=ANY($2::uuid[])
    ORDER BY e.source_page_id,e.source_locator->>'originalAssetSha256',e.source_locator->>'tileIndex',e.id`,
    [current.source.id,current.pages.map(page=>page.id)])).rows as Row[]:[];
  const assetIdsByRegion=new Map<string,string[]>();
  for(const asset of capturedAssets) {
    const key=`${asset.pageId}:${asset.sha256}`;
    assetIdsByRegion.set(key,[...(assetIdsByRegion.get(key)??[]),String(asset.assetId)]);
  }
  const aiReview=await aiExtractionReviewReadiness(client,current.run?.id??null);
  const blockers:string[]=[...aiReview.blockers];
  if(revision)revision.ai_review_set_sha256=aiReview.reviewSetSha256;
  if(revision?.approval_id&&!approvalMatchesReview(revision))
    blockers.push('AI Extraction Review changed since approval; rebuild and review the revision');
  if(!current.captureComplete)blockers.push('Source capture or ingestion run is incomplete');
  if(!current.sourceReadable)blockers.push('Original source bytes or captured page bytes are unreadable');
  const missingImages=current.pages.filter(page=>!current.imageSha256ByPage[page.id]);
  if(missingImages.length)blockers.push(`${missingImages.length} source page images are unavailable for extraction`);
  if(current.expectedPageCount!=null&&current.expectedPageCount!==current.pages.length)
    blockers.push(`Captured ${current.pages.length} of ${current.expectedPageCount} expected pages`);
  if(jobActive&&job)
    blockers.push(`Topo extraction is ${job.state} (${job.completedPages}/${job.totalPages} pages)`);
  if(job?.state==='failed')blockers.push(`Topo extraction failed: ${job.errorCode??'inspect the job'}`);
  if(!revision)blockers.push('Source inventory and records have not been built');
  else {
    if(revision.source_evidence_sha256!==current.sourceEvidenceSha256)blockers.push('Source evidence changed; rebuild the record revision');
    if(!revision.independent_receipt)blockers.push('Independent source census and image assessments are required');
    for(const issue of (revision.verification_receipt?.issues??[]) as {message:string}[])blockers.push(issue.message);
  }
  return {enabled:true,documentId:current.source.id,sourceKind:current.source.source_kind,
    extractionReady:current.captureComplete&&current.sourceReadable&&missingImages.length===0&&
      (current.expectedPageCount==null||current.expectedPageCount===current.pages.length),
    sourceSha256:current.source.sha256,
    sourceEvidenceSha256:current.sourceEvidenceSha256,
    pages:current.pages.map(page=>({id:page.id,pageNumber:page.pageNumber,
      imageRegions:Array.isArray((page.artifact as Row)?.imageRegions)?
        (page.artifact as Row).imageRegions.map((region:Row,index:number)=>({regionKey:String(index),
          sourceAssetSha256:region.sha256??null,
          assetIds:assetIdsByRegion.get(`${page.id}:${region.sha256}`)??[]})):[]})),
    revisionId:revision?.id??null,reviewSetSha256:revision?topoReviewSetSha256(revision):null,
    reviewStatus:revision?.approval_id?'approved':'pending',ready:blockers.length===0,
    exportReady:blockers.length===0&&Boolean(revision?.approval_id)&&approvalMatchesReview(revision!),blockers,
    job,issues:(revision?.verification_receipt?.issues??[]).map((issue:Row)=>({...issue,sha256:evidenceHash(issue)})),
    imageAssessments:(revision?.image_assessments??[]).map((assessment:Row)=>({
      ...assessment,sha256:evidenceHash(assessment)})),
    receipt:revision?.verification_receipt??null,units:revision?.source_units??[],records:revision?.records??[],
    approvedRevisions};
}

export async function readyTopoRevision(client: EvidenceClient,id:string):Promise<Row> {
  const current=await currentTopoSource(client,id);
  const revision=await latestTopoRevision(client,String(current.source.id));
  const aiReview=await aiExtractionReviewReadiness(client,current.run?.id??null);
  const blockers:string[]=[...aiReview.blockers];
  if(revision)revision.ai_review_set_sha256=aiReview.reviewSetSha256;
  if(!current.captureComplete)blockers.push('Source capture or ingestion run is incomplete');
  if(!current.sourceReadable||current.pages.some(page=>!current.imageSha256ByPage[page.id]))
    blockers.push('Original source bytes or page images are unavailable');
  if(current.expectedPageCount!=null&&current.expectedPageCount!==current.pages.length)
    blockers.push('Captured page count differs from the expected source');
  if(!revision)blockers.push('Source inventory and records have not been built');
  else {
    if(revision.source_evidence_sha256!==current.sourceEvidenceSha256)blockers.push('Source evidence changed; rebuild the record revision');
    if(revision.source_sha256!==current.source.sha256)blockers.push('Source version changed');
    if(!revision.independent_receipt)blockers.push('Independent source census and image assessments are required');
    else if(revision.independent_receipt.issues?.length)blockers.push('Independent source discrepancies remain unresolved');
    if(!revision.verification_receipt?.ready)blockers.push(...(revision.verification_receipt?.issues??[]).map((issue:Row)=>String(issue.message)));
  }
  if(blockers.length)throw new EvidenceReviewError(409,'topo_export_blocked',blockers.join('; '));
  return revision!;
}

function approvalMatchesReview(revision:Row):boolean {
  const legacy={...revision};delete legacy.ai_review_set_sha256;
  return revision.approval_review_set_sha256===topoReviewSetSha256(revision)||
    revision.approval_review_set_sha256===topoReviewSetSha256(legacy);
}
