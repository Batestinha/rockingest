import { evidenceHash, EvidenceReviewError, type EvidenceClient } from './evidenceReviewStore.js';
import {createHash} from 'node:crypto';
import { documentSource } from './documentReview.js';
import { openStorageFileInsideRoot } from './routes/documents.js';
import { config } from './config.js';
import { TopoExportArtifactSchema } from '@topomare/rockingest-core';
import { enumerateTopoUnits, extractTopoRecords, pageRecordsSha256, verifyTopoRecords, type TopoPage } from './topoRecords.js';

type Row = Record<string, any>;

async function readable(path: unknown): Promise<boolean> {
  if(typeof path!=='string'||!path)return false;
  try {const handle=await openStorageFileInsideRoot(config.STORAGE_DIR,path);await handle.close();return true;}
  catch {return false;}
}
async function readableHash(path:unknown,expectedSha256:unknown):Promise<boolean> {
  if(typeof path!=='string'||typeof expectedSha256!=='string'||!path||!/^[a-f0-9]{64}$/u.test(expectedSha256))return false;
  return await storageSha256(path)===expectedSha256;
}
async function storageSha256(path:unknown):Promise<string|null> {
  if(typeof path!=='string'||!path)return null;
  try {const handle=await openStorageFileInsideRoot(config.STORAGE_DIR,path);
    const hash=createHash('sha256');
    for await(const chunk of handle.createReadStream({autoClose:true}))hash.update(chunk);
    return hash.digest('hex');
  }catch{return null;}
}

export async function currentTopoSource(client: EvidenceClient,id:string) {
  const source=await documentSource(client,id);
  const run=(await client.query(`SELECT id,status,page_count,created_at FROM ingestion_runs
    WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0] as Row|undefined;
  const sourceMember=(await client.query(`SELECT origin->>'entryPath' AS "entryPath" FROM source_captures
    WHERE source_document_id=$1 AND origin ? 'entryPath' ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0]?.entryPath as string|undefined;
  const pages=run?(await client.query(`SELECT p.id,p.page_number AS "pageNumber",
    COALESCE(a.payload->>'textContent',p.text_content) AS text,
    p.image_storage_path AS "imageStoragePath",p.source_url AS "sourceUrl",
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
  const sourceReadable=!source.metadata?.originalDeletedAt && await readableHash(source.storage_path,source.sha256);
  const rawPagesReadable=source.source_kind==='web_snapshot'?(await Promise.all(pages.map(p=>readableHash(p.rawStoragePath,p.rawSha256)))).every(Boolean):true;
  const imageHashes=await Promise.all(pages.map(p=>storageSha256(p.imageStoragePath)));
  const pageImagesReadable=source.media_type==='application/pdf'||source.media_type?.startsWith('image/')
    ?imageHashes.every(Boolean):true;
  const runEvidence={runId:run?.id??null,runStatus:run?.status??null,
    expectedPageCount:snapshot?.page_count??run?.page_count??null,snapshotStatus:snapshot?.status??null,
    sourceMember:sourceMember??null,
    snapshotManifestSha256:snapshot?.manifest_sha256??null,pages:pages.map((p,index)=>({id:p.id,pageNumber:p.pageNumber,
      sourceUrl:p.sourceUrl??null,text:p.text??null,artifact:p.artifact,rawStoragePath:p.rawStoragePath??null,
      rawSha256:p.rawSha256??null,imageStoragePath:p.imageStoragePath??null,
      imageSha256:imageHashes[index]??null}))};
  const runEvidenceSha256=evidenceHash(runEvidence);
  return {source,run,pages,snapshot,sourceReadable:sourceReadable&&rawPagesReadable&&pageImagesReadable,
    sourceEvidenceSha256:evidenceHash({sourceSha256:source.sha256,runEvidenceSha256}),runEvidenceSha256,
    expectedPageCount:runEvidence.expectedPageCount as number|null,
    captureComplete:run?.status==='completed'&&(!snapshot||snapshot.status==='completed')};
}

export async function latestTopoRevision(client: EvidenceClient,documentId:string): Promise<Row|undefined> {
  return (await client.query(`SELECT r.*,a.id AS approval_id,a.artifact AS approved_artifact,a.artifact_sha256
    FROM topo_record_revisions r LEFT JOIN topo_export_approvals a ON a.revision_id=r.id
    WHERE r.source_document_id=$1 ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[documentId])).rows[0] as Row|undefined;
}

export function topoReviewSetSha256(revision:Row):string {
  return evidenceHash({revisionId:revision.id,sourceEvidenceSha256:revision.source_evidence_sha256,
    inventorySha256:revision.inventory_sha256,recordsSha256:revision.records_sha256,
    verificationReceipt:revision.verification_receipt});
}

export function topoExportArtifact(revision:Row,reviewStatus:'pending'|'approved') {
  return TopoExportArtifactSchema.parse({schemaVersion:'rockingest.topo-export.v1',revisionId:revision.id,
    source:{documentId:revision.source_document_id,sha256:revision.source_sha256,
      evidenceSha256:revision.source_evidence_sha256},run:{id:revision.ingestion_run_id,sha256:revision.run_sha256},
    inventory:{sha256:revision.inventory_sha256,units:revision.source_units},
    records:revision.records,recordsSha256:revision.records_sha256,
    verification:revision.verification_receipt,review:{status:reviewStatus,reviewSetSha256:topoReviewSetSha256(revision)}});
}

export async function rebuildTopoRecords(client: EvidenceClient,id:string) {
  const current=await currentTopoSource(client,id);
  if(!current.run)throw new EvidenceReviewError(409,'topo_run_missing','No ingestion run exists for this source');
  const units=enumerateTopoUnits(current.pages);
  const records=extractTopoRecords(units,current.pages);
  const visualRows=(await client.query(`SELECT DISTINCT ON(source_page_id) source_page_id,page_records_sha256,decision
    FROM topo_page_visual_checks WHERE source_document_id=$1 AND source_evidence_sha256=$2
    ORDER BY source_page_id,created_at DESC,id DESC`,[current.source.id,current.sourceEvidenceSha256])).rows as Row[];
  const verifiedPageRecordHashes=Object.fromEntries(visualRows.filter(row=>row.decision==='verified'&&
    row.page_records_sha256===pageRecordsSha256(units,records,String(row.source_page_id)))
    .map(row=>[String(row.source_page_id),String(row.page_records_sha256)]));
  const receipt=verifyTopoRecords(units,records,{expectedPageCount:current.expectedPageCount,
    actualPageCount:current.pages.length,captureComplete:current.captureComplete,
    sourceReadable:current.sourceReadable,pages:current.pages,verifiedPageRecordHashes,
    pagesNeedingCorrection:visualRows.filter(row=>row.decision==='needs_correction').map(row=>String(row.source_page_id))});
  const row=(await client.query(`INSERT INTO topo_record_revisions(source_document_id,ingestion_run_id,source_sha256,run_sha256,
    source_evidence_sha256,inventory_sha256,records_sha256,source_units,records,verification_receipt)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb,$10::jsonb) RETURNING id,created_at`,
  [current.source.id,current.run.id,current.source.sha256,current.runEvidenceSha256,current.sourceEvidenceSha256,
    receipt.inventorySha256,receipt.recordsSha256,JSON.stringify(units),JSON.stringify(records),JSON.stringify(receipt)])).rows[0]!;
  return {id:row.id,createdAt:row.created_at,receipt,reviewSetSha256:evidenceHash({revisionId:row.id,
    sourceEvidenceSha256:current.sourceEvidenceSha256,inventorySha256:receipt.inventorySha256,
    recordsSha256:receipt.recordsSha256,verificationReceipt:receipt})};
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
  const hash=pageRecordsSha256(revision.source_units,revision.records,pageId);
  const result=(await client.query(`INSERT INTO topo_page_visual_checks(revision_id,source_document_id,source_page_id,
    source_evidence_sha256,page_records_sha256,decision,note,reviewer_user_id,request_id)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id`,
    [revision.id,current.source.id,pageId,current.sourceEvidenceSha256,hash,input.decision,input.note,reviewerUserId,input.requestId])).rows[0]!;
  return {id:result.id,pageId,decision:input.decision,pageRecordsSha256:hash};
}

export async function topoWorkspaceProjection(client: EvidenceClient,id:string) {
  const current=await currentTopoSource(client,id);
  const revision=await latestTopoRevision(client,String(current.source.id));
  const approvedRevisions=(await client.query(`SELECT revision_id AS "revisionId",artifact_sha256 AS "artifactSha256",
    created_at AS "createdAt" FROM topo_export_approvals WHERE source_document_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 20`,[current.source.id])).rows;
  const blockers:string[]=[];
  if(!revision)blockers.push('Source inventory and records have not been built');
  else {
    if(revision.source_evidence_sha256!==current.sourceEvidenceSha256)blockers.push('Source evidence changed; rebuild the record revision');
    for(const issue of (revision.verification_receipt?.issues??[]) as {message:string}[])blockers.push(issue.message);
  }
  return {enabled:true,documentId:current.source.id,sourceSha256:current.source.sha256,
    sourceEvidenceSha256:current.sourceEvidenceSha256,
    revisionId:revision?.id??null,reviewSetSha256:revision?topoReviewSetSha256(revision):null,
    reviewStatus:revision?.approval_id?'approved':'pending',ready:blockers.length===0,blockers,
    receipt:revision?.verification_receipt??null,units:revision?.source_units??[],records:revision?.records??[],
    approvedRevisions};
}

export async function readyTopoRevision(client: EvidenceClient,id:string):Promise<Row> {
  const current=await currentTopoSource(client,id);
  const revision=await latestTopoRevision(client,String(current.source.id));
  const blockers:string[]=[];
  if(!revision)blockers.push('Source inventory and records have not been built');
  else {
    if(revision.source_evidence_sha256!==current.sourceEvidenceSha256)blockers.push('Source evidence changed; rebuild the record revision');
    if(revision.source_sha256!==current.source.sha256)blockers.push('Source version changed');
    if(!revision.verification_receipt?.ready)blockers.push(...(revision.verification_receipt?.issues??[]).map((issue:Row)=>String(issue.message)));
  }
  if(blockers.length)throw new EvidenceReviewError(409,'topo_export_blocked',blockers.join('; '));
  return revision!;
}
