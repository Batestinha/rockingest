import {aiExtractionReviewReadiness} from '../aiExtractionReview.js';
import { randomUUID } from 'node:crypto';
import type { FastifyInstance, FastifyReply, FastifyRequest } from 'fastify';
import { z } from 'zod';
import { CandidateEntityTypeSchema } from '@topomare/rockingest-core';
import { config } from '../config.js';
import { receiveCapture } from '../captureService.js';
import { stageDocumentUpload, discardStagedDocumentUpload } from '../documentUpload.js';
import { openStorageFileInsideRoot } from './documents.js';
import { pool } from '../db.js';
import { documentSource, loadReviewWorkspace, lockDocument, MappingSchema, resolveDocumentIssue, stampDocument } from '../documentReview.js';
import { evidenceActor, evidenceHandler } from './reconciliation.js';
import { evidenceHash, evidenceOperation, EvidenceReviewError } from '../evidenceReviewStore.js';
import type { CatalogPublicationService } from '../catalogPublication.js';
import type { SubjectPublicationService } from '../subjectPublicationService.js';
import type { TopomareBrowserRequestContext, TopomareBrowserUpstream } from '../topomareBrowser.js';
import { authorizeWorkspaceRequest, type WorkspacePermission } from '../workspaceAuthorization.js';
import type { WorkspaceActor } from '../workspaceAuthorization.js';
import { enqueueTopoRecords, rebuildTopoRecords, readyTopoRevision, recordTopoVisualCheck, resolveTopoImageIssue, resolveTopoIssue, topoExportArtifact, topoReviewSetSha256,
  topoWorkspaceProjection } from '../topoRecordStore.js';

type Row = Record<string, any>;
const Id = z.string().uuid();
const Params = z.object({ id:Id }).strict();
const Hash = z.string().regex(/^[a-f0-9]{64}$/);
const Empty = z.object({}).strict();
const PixelExpectation = z.object({kind:z.enum(['ocr_text','table_cells','exclusion']),regionId:z.string().min(1).max(200),
  cropSha256:Hash,boundingBox:z.object({x:z.number().min(0).max(1),y:z.number().min(0).max(1),
    width:z.number().positive().max(1),height:z.number().positive().max(1)}).strict(),extractionVersion:z.string().min(1).max(200),
  expectedText:z.string().max(24000).optional(),excludedText:z.string().max(24000).optional(),
  cells:z.array(z.object({rowIndex:z.number().int().min(0).max(4095),columnIndex:z.number().int().min(0).max(4095),
    text:z.string().max(2000)}).strict()).max(4096).optional()}).strict();
const pageQuery = z.object({ limit:z.coerce.number().int().min(1).max(100).default(30),offset:z.coerce.number().int().nonnegative().default(0) }).strict();

export async function registerDocumentWorkflowRoutes(app: FastifyInstance, candidates: CatalogPublicationService,
  subjects: SubjectPublicationService, upstream: TopomareBrowserUpstream) {
  const prefix = '/api/internal/document-workflow';
  const authorized = (permission: WorkspacePermission, mutation: boolean,
    handler: (request: FastifyRequest, reply: FastifyReply) => Promise<unknown>) => evidenceHandler(async (request,reply) => {
      await authorizeWorkspaceRequest(upstream,request.headers,{permission,mutation});
      return handler(request,reply);
    });
  const topoEnabled=()=>{
    if(config.TOPO_RECORD_PIPELINE_ENABLED!=='true')throw new EvidenceReviewError(404,'topo_records_disabled','Source record workflow is not enabled');
  };
  app.get(`${prefix}/documents/:id/topo-records`,authorized('read',false,async request=>{
    topoEnabled();evidenceActor(request);
    return topoWorkspaceProjection(pool,Params.parse(request.params).id);
  }));
  app.post(`${prefix}/documents/:id/topo-records/rebuild`,authorized('operate',true,async request=>{
    topoEnabled();const {id}=Params.parse(request.params),actor=evidenceActor(request);
    const input=z.object({requestId:Id}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.topo.rebuild:${id}`,input,async client=>{
      await lockDocument(client,id);
      return enqueueTopoRecords(client,id);
    });
  }));
  app.post(`${prefix}/documents/:id/topo-records/issues/resolve`,authorized('review',true,async request=>{
    topoEnabled();const {id}=Params.parse(request.params),actor=evidenceActor(request);
    const input=z.object({requestId:Id,revisionId:Id,sourceEvidenceSha256:Hash,issueSha256:Hash,
      recordKey:Hash,fieldName:z.string().min(1).max(100),correctedValue:z.unknown(),
      citedSourceUnitKey:Hash,reason:z.string().trim().min(1).max(4000)}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.topo.resolve:${id}`,input,async client=>{
      await lockDocument(client,id);
      return resolveTopoIssue(client,id,input,actor.topomareUserId);
    });
  }));
  app.post(`${prefix}/documents/:id/topo-records/images/resolve`,authorized('review',true,async request=>{
    topoEnabled();const {id}=Params.parse(request.params),actor=evidenceActor(request);
    const input=z.object({requestId:Id,revisionId:Id,sourceEvidenceSha256:Hash,
      issueSha256:Hash,pageId:Id,regionKey:z.string().min(1).max(200),
      decision:z.enum(['cited_labels','no_route_labels','unlinked_labels']),
      sourceAssetSha256:Hash.optional(),labels:z.array(z.string().min(1).max(200)).max(100),
      reason:z.string().trim().min(1).max(4000)}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.topo.image_resolve:${id}`,input,async client=>{
      await lockDocument(client,id);
      return resolveTopoImageIssue(client,id,input,actor.topomareUserId);
    });
  }));
  app.post(`${prefix}/documents/:id/topo-records/pages/:pageId/visual-check`,authorized('review',true,async request=>{
    topoEnabled();const {id,pageId}=z.object({id:Id,pageId:Id}).strict().parse(request.params),actor=evidenceActor(request);
    const input=z.object({requestId:Id,revisionId:Id,sourceEvidenceSha256:Hash,
      decision:z.enum(['verified','needs_correction']),note:z.string().trim().min(1).max(4000)}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.topo.visual_check:${id}:${pageId}`,input,async client=>{
      await lockDocument(client,id);
      const check=await recordTopoVisualCheck(client,id,pageId,input,actor.topomareUserId);
      const revision=await rebuildTopoRecords(client,id);
      return {check,revision};
    });
  }));
  app.post(`${prefix}/documents/:id/topo-records/approve`,authorized('review',true,async request=>{
    topoEnabled();const {id}=Params.parse(request.params),actor=evidenceActor(request);
    const input=z.object({requestId:Id,revisionId:Id,reviewSetSha256:Hash}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.topo.approve:${id}`,input,async client=>{
      await lockDocument(client,id);
      const revision=await readyTopoRevision(client,id);
      if(revision.id!==input.revisionId||topoReviewSetSha256(revision)!==input.reviewSetSha256)
        throw new EvidenceReviewError(409,'stale_topo_review','Source record revision changed; reload before approval');
      if(revision.approval_id)throw new EvidenceReviewError(409,'topo_revision_approved','This revision already has an immutable approval');
      const artifact=topoExportArtifact(revision,'approved');
      const result=await client.query(`INSERT INTO topo_export_approvals(revision_id,source_document_id,review_set_sha256,
        approved_by_user_id,request_id,artifact,artifact_sha256) VALUES($1,$2,$3,$4,$5,$6::jsonb,$7)
        RETURNING id,artifact_sha256 AS "artifactSha256"`,[revision.id,revision.source_document_id,input.reviewSetSha256,
          actor.topomareUserId,input.requestId,JSON.stringify(artifact),evidenceHash(artifact)]);
      return {id:result.rows[0]!.id,revisionId:revision.id,artifactSha256:result.rows[0]!.artifactSha256};
    });
  }));
  app.get(`${prefix}/documents/:id/topo-export`,authorized('read',false,async (request,reply)=>{
    topoEnabled();evidenceActor(request);const {id}=Params.parse(request.params);
    const projection=await topoWorkspaceProjection(pool,id);
    if(!projection.exportReady)return reply.code(409).send({code:'topo_export_blocked',blockers:[
      ...projection.blockers,...(projection.reviewStatus==='approved'?[]:['Human export approval is required'])],
      receipt:projection.receipt});
    const revision=await readyTopoRevision(pool,id);
    const artifact=revision.approved_artifact??topoExportArtifact(revision,'pending');
    return reply.header('cache-control','no-store').header('x-content-type-options','nosniff')
      .header('content-disposition',`attachment; filename="topo-${revision.id}.json"`)
      .type('application/json').send(artifact);
  }));
  app.get(`${prefix}/documents/:id/topo-export/:revisionId`,authorized('read',false,async (request,reply)=>{
    topoEnabled();evidenceActor(request);
    const {id,revisionId}=z.object({id:Id,revisionId:Id}).strict().parse(request.params);
    const source=await documentSource(pool,id);
    const run=(await pool.query(`SELECT id FROM ingestion_runs WHERE source_document_id=$1
      ORDER BY created_at DESC,id DESC LIMIT 1`,[source.id])).rows[0];
    const aiReview=await aiExtractionReviewReadiness(pool,run?.id??null);
    if(aiReview.blockers.length)return reply.code(409).send({code:'topo_export_blocked',blockers:aiReview.blockers});
    const approved=(await pool.query(`SELECT a.artifact,a.artifact_sha256 FROM topo_export_approvals a
      JOIN topo_record_revisions r ON r.id=a.revision_id
      WHERE a.revision_id=$1 AND a.source_document_id=$2 AND r.source_document_id=$2`,
      [revisionId,source.id])).rows[0];
    if(!approved)throw new EvidenceReviewError(404,'topo_export_revision_not_found','Approved topo export revision does not exist');
    if(evidenceHash(approved.artifact)!==approved.artifact_sha256)
      throw new EvidenceReviewError(500,'topo_export_hash_mismatch','Approved topo export failed its immutable hash check');
    return reply.header('cache-control','no-store').header('x-content-type-options','nosniff')
      .header('content-disposition',`attachment; filename="topo-${revisionId}.json"`)
      .type('application/json').send(approved.artifact);
  }));
  app.post(`${prefix}/documents/:id/prepare-source`,authorized('operate',true,async request=>{
    const id=Params.parse(request.params).id,actor=evidenceActor(request);
    const input=z.object({requestId:Id,contentHint:z.enum(['auto','guidebook','topo','general']).default('auto')}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.prepare:${id}`,input,async client=>{
      await lockDocument(client,id);
      const source=await documentSource(client,id);
      if(source.metadata?.originalDeletedAt)throw new EvidenceReviewError(410,'source_purged','The prepared source has been purged');
      if(source.media_type!=='application/pdf')throw new EvidenceReviewError(400,'pdf_required','Prepare a cleaned successor from a PDF source');
      let workspaceId=source.workspace_document_id;
      if(!workspaceId){
        workspaceId=(await client.query('INSERT INTO workspace_documents DEFAULT VALUES RETURNING id')).rows[0]!.id;
        await client.query('INSERT INTO source_versions(workspace_document_id,source_document_id) VALUES($1,$2)',[workspaceId,source.id]);
      }
      const file=await openStorageFileInsideRoot(config.STORAGE_DIR,String(source.storage_path));
      const staged=await stageDocumentUpload(config.STORAGE_DIR,{filename:String(source.original_filename),mimetype:'application/pdf',file:file.createReadStream({autoClose:true})});
      try{if(staged.sha256!==source.sha256)throw new EvidenceReviewError(409,'source_hash_mismatch','Stored immutable source failed its hash check');return await receiveCapture(client,config.STORAGE_DIR,staged,{ownerId:actor.topomareUserId,workspaceDocumentId:String(workspaceId),
        contentHint:input.contentHint,origin:{kind:'source_successor',predecessorDocumentId:source.id,inputSourceSha256:source.sha256}});}
      finally{await discardStagedDocumentUpload(staged);}
    });
  }));
  app.get(`${prefix}/documents/:id/source`, authorized('read',false,async (request, reply) => {
    evidenceActor(request);const source=await documentSource(pool,Params.parse(request.params).id);
    if(source.metadata?.originalDeletedAt)throw new EvidenceReviewError(410,'source_purged','The prepared source has been purged');
    const handle=await openStorageFileInsideRoot(config.STORAGE_DIR,String(source.storage_path));
    return reply.header('cache-control','no-store').header('x-content-type-options','nosniff')
      .header('content-disposition',`attachment; filename*=UTF-8''${encodeURIComponent(String(source.original_filename).replace(/\.docx$/i,'.pdf'))}`)
      .header('x-source-sha256',source.sha256).type(String(source.media_type)).send(handle.createReadStream({autoClose:true}));
  }));
  app.get(`${prefix}/inbox`, authorized('read',false,async request => {
    evidenceActor(request);
    const query = z.object({ bucket:z.enum(['inbox','needs_review','processing','submitted','failed']).default('inbox'),
      q:z.string().trim().max(200).default(''),limit:z.coerce.number().int().min(1).max(100).default(30),
      offset:z.coerce.number().int().nonnegative().default(0) }).strict().parse(request.query);
    const result = await pool.query(`WITH sources AS (
      SELECT COALESCE((SELECT workspace_document_id FROM source_versions WHERE source_document_id=d.id LIMIT 1),d.id) AS id,d.original_filename AS name,d.media_type AS "mediaType",d.created_at,
        r.id AS "runId",r.status AS "runStatus",COALESCE(r.parser_plan,'{}') AS "parserHistory",
        (SELECT count(*)::int FROM candidate_entities c WHERE c.ingestion_run_id=r.id) AS "candidateCount",
        (SELECT count(*)::int FROM llm_runtime_review_findings f JOIN llm_runtime_reviews rr ON rr.id=f.review_id
          WHERE rr.ingestion_run_id=r.id AND f.status='pending'
            AND rr.id=(SELECT latest.id FROM llm_runtime_reviews latest
              WHERE latest.ingestion_run_id=rr.ingestion_run_id AND latest.source_page_id=rr.source_page_id
              ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
            AND NOT EXISTS(SELECT 1 FROM document_issue_resolutions x
            WHERE x.ingestion_run_id=r.id AND x.issue_id=f.id AND x.issue_snapshot->'currentValue' IS NOT DISTINCT FROM f.current_value_json AND x.issue_snapshot->'suggestedValue' IS NOT DISTINCT FROM f.suggested_value_json)) AS "issueCount",
        CASE WHEN r.status='failed' OR d.status='failed' THEN 'failed'
          WHEN r.id IS NULL OR r.status<>'completed' OR NOT (prerequisites.value->>'adjudicated')::boolean
            OR EXISTS(SELECT 1 FROM ingestion_runs active WHERE active.source_document_id=d.id AND active.status IN('queued','processing'))
            OR (prerequisites.value->>'ocr')::int>0 OR (prerequisites.value->>'review')::int>0 THEN 'processing'
          WHEN (prerequisites.value->>'reviewFailed')::int>0 THEN 'failed'
          WHEN EXISTS(SELECT 1 FROM document_final_stamps stamp WHERE stamp.ingestion_run_id=r.id AND stamp.approved_review_epoch=COALESCE((SELECT epoch FROM document_review_epochs WHERE source_document_id=d.id),0) AND
            (stamp.outcome='reviewed_empty' OR EXISTS(SELECT 1 FROM submission_batches b WHERE b.document_stamp_id=stamp.id
              AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(b.sealed_members) m WHERE NOT EXISTS(SELECT 1 FROM submission_batch_attempts a
                WHERE a.batch_id=b.id AND a.member_id=(m->>'id')::uuid AND a.member_kind=m->>'kind' AND a.state='succeeded'))))) THEN 'submitted'
          ELSE 'needs_review' END AS bucket,
        (SELECT c.state FROM source_captures c WHERE c.source_document_id=d.id ORDER BY c.created_at DESC LIMIT 1) AS "cleanupStatus",
        NULL::uuid AS "captureId"
      FROM source_documents d LEFT JOIN LATERAL(SELECT * FROM ingestion_runs WHERE source_document_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1) r ON true
      LEFT JOIN LATERAL(SELECT rockingest_document_prerequisites(r.id) AS value) prerequisites ON true
      WHERE NOT EXISTS(SELECT 1 FROM source_versions old JOIN source_versions newer ON newer.workspace_document_id=old.workspace_document_id
        AND (newer.created_at,newer.id)>(old.created_at,old.id) WHERE old.source_document_id=d.id)
      UNION ALL
      SELECT c.id,c.filename,c.media_type,c.created_at,NULL,NULL,'{}'::jsonb,0,CASE WHEN c.state='failed' THEN 1 ELSE 0 END,
        CASE WHEN c.state='failed' THEN 'failed' ELSE 'processing' END,c.state,c.id FROM source_captures c
        WHERE c.state IN ('queued','preparing','failed')
    ), filtered AS(SELECT * FROM sources WHERE name ILIKE $1 OR id::text ILIKE $1)
    , bucket_rows AS(SELECT * FROM filtered WHERE ($2='inbox' AND bucket IN ('needs_review','failed')) OR bucket=$2),
      selected AS(SELECT * FROM bucket_rows ORDER BY CASE bucket WHEN 'failed' THEN 0 ELSE 1 END,created_at DESC,id LIMIT $3 OFFSET $4)
    SELECT COALESCE((SELECT jsonb_agg(selected) FROM selected),'[]'::jsonb) AS items,
      (SELECT count(*)::int FROM bucket_rows) AS total,
      COALESCE((SELECT jsonb_object_agg(bucket,n) FROM(SELECT bucket,count(*)::int n FROM sources GROUP BY bucket
        UNION ALL SELECT 'inbox',count(*)::int FROM sources WHERE bucket IN('needs_review','failed')) counts),'{}'::jsonb) AS counts`,
    [`%${query.q}%`,query.bucket,query.limit,query.offset]);
    const snapshot=result.rows[0] as Row;
    // The same revision-bound review projection drives the row and workspace.
    // SQL selects and counts buckets first; expensive evidence reads are bounded
    // by the requested page, with four concurrent database clients at most.
    const items=snapshot.items as Row[];
    let next=0;
    await Promise.all(Array.from({length:Math.min(4,items.length)},async()=>{
      while(next<items.length) {
        const item=items[next++]!;
        if(item.captureId) {
          const job=(await pool.query(`SELECT phase,checkpoint,error_code FROM capture_preparation_jobs WHERE capture_id=$1 ORDER BY attempt DESC LIMIT 1`,[item.captureId])).rows[0];
          Object.assign(item,{preparation:job,nextAction:item.bucket==='failed'?'Retry cleanup':'Wait for source preparation'});
        } else {
          const view=await loadReviewWorkspace(pool,String(item.id));
          Object.assign(item,{issueCount:view.issues.filter(i=>!i.resolution).length+view.subjects.reduce((n,s)=>n+s.reviewIssues.length,0),
            readiness:view.readiness,prerequisites:view.bound.pending,generation:view.generation,
            nextAction:item.bucket==='submitted'?(view.stamp?.outcome==='reviewed_empty'?'Review finished — nothing to submit':'Inspect RockDB receipts'):
              view.readiness.processing?view.readiness.blockers[0]:view.stamp?'Submit approved document':view.readiness.ready?'Approve document':'Resolve review issues'});
        }
      }
    }));
    return { ...snapshot,items,pollAfterMs:5000 };
  }));
  app.get(`${prefix}/documents/:id/review-workspace`, authorized('read',false,async request => {
    evidenceActor(request); const {id}=Params.parse(request.params);
    const client=await pool.connect();try {const value=await loadReviewWorkspace(client,id);const {bound,...publicView}=value;return publicView;} finally {client.release();}
  }));
  app.get(`${prefix}/documents/:id/timeline`, authorized('read',false,async request => {
    evidenceActor(request);const {id}=Params.parse(request.params);pageQuery.parse(request.query);
    const source=await documentSource(pool,id);
    const result=await pool.query(`WITH docs AS(SELECT $1::uuid id UNION SELECT source_document_id FROM source_versions WHERE workspace_document_id=$2)
      SELECT * FROM(
        SELECT id,'capture' kind,created_at AS at,jsonb_build_object('filename',filename,'inputSha256',input_sha256) details FROM source_captures WHERE source_document_id IN(SELECT id FROM docs) OR workspace_document_id=$2
        UNION ALL SELECT id,'cleanup',created_at,jsonb_build_object('inputSha256',input_sha256,'outputSha256',output_sha256,'recipe',recipe_version) FROM source_cleanup_receipts WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT id,'input_deleted',(deletion_receipt->>'deletedAt')::timestamptz,deletion_receipt FROM source_captures WHERE source_document_id IN(SELECT id FROM docs) AND deletion_state='deleted'
        UNION ALL SELECT id,'parse',created_at,jsonb_build_object('status',status,'parser',parser_plan,'error',error_message) FROM ingestion_runs WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT id,'automated_review',created_at,jsonb_build_object('status',status,'summary',summary_json) FROM llm_runtime_reviews WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT id,'correction',created_at,jsonb_build_object('action',action,'reason',reason,'runId',ingestion_run_id) FROM document_issue_resolutions WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT id,'parser_feedback',created_at,jsonb_build_object('component',component,'problem',problem,'clusterId',cluster_id) FROM parser_feedback_links WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT p.id,'preparation_'||p.phase,p.created_at,p.evidence FROM processing_checkpoints p JOIN source_captures c ON c.id=p.resource_id
          WHERE p.resource_type='capture' AND(c.source_document_id IN(SELECT id FROM docs) OR c.workspace_document_id=$2)
        UNION ALL SELECT g.id,'processing_generation',g.created_at,jsonb_build_object('ordinal',g.ordinal,'state',g.state,
          'ocrStackSha256',g.ocr_stack_sha256,'finalSourceDocumentId',g.final_source_document_id,'blockers',g.blockers)
          FROM processing_generations g WHERE g.workspace_document_id=$2
        UNION ALL SELECT c.id,'finalization_'||c.phase,c.created_at,c.evidence||jsonb_build_object('passed',c.passed,'sourceSha256',c.source_sha256)
          FROM source_finalization_checkpoints c JOIN processing_generations g ON g.id=c.generation_id WHERE g.workspace_document_id=$2
        UNION ALL SELECT a.id,'ocr_improvement_'||a.state,a.created_at,jsonb_build_object('ordinal',a.ordinal,'regionId',a.region_id,
          'fingerprint',a.effective_fingerprint) FROM quality_attempts a JOIN processing_generations g ON g.id=a.generation_id WHERE g.workspace_document_id=$2
        UNION ALL SELECT r.id,'ocr_improvement_receipt',r.created_at,jsonb_build_object('receiptSha256',r.receipt_sha256,'state',r.state,
          'ocrStackSha256',r.ocr_stack_sha256) FROM ocr_improvement_receipts r JOIN processing_generations g ON g.id=r.generation_id WHERE g.workspace_document_id=$2
        UNION ALL SELECT p.id,'patch_'||p.phase,p.created_at,p.evidence FROM processing_checkpoints p JOIN auto_patch_runs a ON a.id=p.resource_id
          WHERE p.resource_type='parser_patch' AND EXISTS(SELECT 1 FROM parser_gap_evidence e WHERE e.cluster_id=a.cluster_id AND e.source_document_id IN(SELECT id FROM docs))
        UNION ALL SELECT a.id,'parser_patch',a.created_at,jsonb_build_object('status',a.status,'error',a.error_message,'branch',a.branch_name)
          FROM auto_patch_runs a WHERE EXISTS(SELECT 1 FROM parser_gap_evidence e WHERE e.cluster_id=a.cluster_id AND e.source_document_id IN(SELECT id FROM docs))
        UNION ALL SELECT id,'final_stamp',created_at,jsonb_build_object('outcome',outcome,'reviewerId',reviewer_user_id,'runId',ingestion_run_id) FROM document_final_stamps WHERE source_document_id IN(SELECT id FROM docs)
        UNION ALL SELECT a.id,'submission_'||a.state,a.created_at,COALESCE(a.receipt,jsonb_build_object('errorCode',a.error_code)) FROM submission_batch_attempts a JOIN submission_batches b ON b.id=a.batch_id JOIN document_final_stamps s ON s.id=b.document_stamp_id WHERE s.source_document_id IN(SELECT id FROM docs)
      ) events ORDER BY at,id LIMIT 1000`,[source.id,source.workspace_document_id??null]);
    return {events:result.rows};
  }));
  app.post(`${prefix}/documents/:id/issues/:issueId/resolutions`,authorized('review',true,async request=>{
    const params=z.object({id:Id,issueId:Id}).strict().parse(request.params);
    return resolveDocumentIssue(evidenceActor(request),params.id,params.issueId,request.body);
  }));
  app.post(`${prefix}/documents/:id/final-stamp-batches`,authorized('review',true,async request=>stampDocument(evidenceActor(request),Params.parse(request.params).id,request.body)));
  app.post(`${prefix}/documents/:id/mappings`,authorized('review',true,async request=>{
    const id=Params.parse(request.params).id,actor=evidenceActor(request);
    const input=z.object({requestId:Id,reviewSetSha256:Hash,mappings:z.array(MappingSchema).max(1000)}).strict().parse(request.body);
    return evidenceOperation(pool,actor,`document.mappings:${id}`,input,async client=>{
      await lockDocument(client,id);
      const view=await loadReviewWorkspace(client,id);
      if(view.reviewSetSha256!==input.reviewSetSha256)throw new EvidenceReviewError(409,'stale_review_set','Reload changed review evidence');
      const keys=new Set();for(const mapping of input.mappings){const key=`${mapping.kind}:${mapping.id}`;
        if(keys.has(key)||!view.members.some(m=>m.kind===mapping.kind&&m.id===mapping.id))throw new EvidenceReviewError(400,'invalid_mapping','Mappings must refer to unique current members');keys.add(key);}
      await client.query(`INSERT INTO document_mapping_revisions(source_document_id,ingestion_run_id,revision,mappings,actor_user_id)
        VALUES($1,$2,$3,$4::jsonb,$5)`,[view.documentId,view.run!.id,view.mappingRevision+1,JSON.stringify(input.mappings),actor.topomareUserId]);
      return {revision:view.mappingRevision+1};
    });
  }));
  app.post(`${prefix}/documents/:id/parser-feedback`,authorized('review',true,async request=>{
    const id=Params.parse(request.params).id,actor=evidenceActor(request);
    const input=z.object({requestId:Id,reviewSetSha256:Hash,sourcePageId:Id,component:z.enum(['cleanup','ocr_text','table_reconstruction','normalization','route_parsing']),
      problem:z.string().trim().min(1).max(4000),expectedFact:z.object({entityType:CandidateEntityTypeSchema,displayName:z.string().min(1).max(240),
        grade:z.string().max(32).optional(),sourceText:z.string().min(1).max(4000),extractionVersion:z.string().min(1).max(200)}).strict().optional(),
      expectedImage:PixelExpectation.optional()}).strict().refine(value=>Boolean(value.expectedFact)!==Boolean(value.expectedImage),
        'Provide exactly one cited fact or image-backed expectation').parse(request.body);
    return evidenceOperation(pool,actor,`document.feedback:${id}`,input,async client=>{
      await lockDocument(client,id);
      const view=await loadReviewWorkspace(client,id);
      if(view.reviewSetSha256!==input.reviewSetSha256)throw new EvidenceReviewError(409,'stale_review_set','Reload changed review evidence');
      const page=view.pages.find(p=>p.id===input.sourcePageId);
      const normalized=(value:string)=>value.normalize('NFC').toLocaleLowerCase('pt-PT').replace(/\s+/gu,' ').trim();
      if(!page)throw new EvidenceReviewError(400,'unsupported_expectation','Expectation page is not part of the current extraction');
      let expectationId:string|null=null;
      let fact:Row;
      if(input.expectedImage) {
        const expectation=input.expectedImage;
        if(expectation.extractionVersion!==page.extractionVersion || !view.generation)
          throw new EvidenceReviewError(400,'unsupported_expectation','Image expectations require the current finalized generation and extraction');
        const regions=page.artifact?.ocrRegionSet?.regions??[];
        const region=regions.find((item:Row)=>item.regionId===expectation.regionId&&item.cropSha256===expectation.cropSha256);
        const sameBox=(left:Row,right:Row)=>['x','y','width','height'].every(key=>Math.abs(Number(left?.[key])-Number(right?.[key]))<1e-9);
        if(!region||!sameBox(region.boundingBox,expectation.boundingBox))
          throw new EvidenceReviewError(400,'unsupported_expectation','Image expectation does not match exact current region pixels');
        if(expectation.kind==='ocr_text'&&(!expectation.expectedText?.trim()||normalized(String(page.text??'')).includes(normalized(expectation.expectedText))))
          throw new EvidenceReviewError(400,'unsupported_expectation','Correct OCR text must be nonempty and absent from the failed extraction');
        if(expectation.kind==='exclusion'&&(!expectation.excludedText?.trim()||!normalized(String(page.text??'')).includes(normalized(expectation.excludedText))))
          throw new EvidenceReviewError(400,'unsupported_expectation','An exclusion must identify text present in the failed extraction');
        if(expectation.kind==='table_cells'&&(!expectation.cells?.length||new Set(expectation.cells.map(cell=>`${cell.rowIndex}:${cell.columnIndex}`)).size!==expectation.cells.length))
          throw new EvidenceReviewError(400,'unsupported_expectation','Table expectations require unique bounded cells');
        expectationId=randomUUID();
        const expected={...(expectation.expectedText?{text:expectation.expectedText}:{}),
          ...(expectation.excludedText?{excludedText:expectation.excludedText}:{}),...(expectation.cells?{cells:expectation.cells}:{})};
        await client.query(`INSERT INTO verified_extraction_expectations(id,generation_id,source_page_id,region_id,crop_sha256,bounding_box,
          extraction_version,expectation_kind,expected,verification_state,human_actor_user_id)
          VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9::jsonb,'human_confirmed',$10)`,[expectationId,view.generation.id,input.sourcePageId,
          expectation.regionId,expectation.cropSha256,JSON.stringify(expectation.boundingBox),expectation.extractionVersion,expectation.kind,
          JSON.stringify(expected),actor.topomareUserId]);
        fact={...expectation,sourcePageId:input.sourcePageId,expectationId};
      } else {
        const expected=input.expectedFact!;
        if(!String(page.text??'').includes(expected.sourceText))throw new EvidenceReviewError(400,'unsupported_expectation','Expected fact requires exact cited source text');
        if(expected.extractionVersion!==page.extractionVersion ||
          (['sport_route','boulder_problem'].includes(expected.entityType)&&/^(sector|setor|section|page|página)(\s+\d+)?$/iu.test(expected.displayName)))
          throw new EvidenceReviewError(400,'unsupported_expectation','Expected facts must match the current extraction and cannot turn a heading into a route');
        if(!normalized(expected.sourceText).includes(normalized(expected.displayName))||
          (expected.grade&&!normalized(expected.sourceText).includes(normalized(expected.grade))))
          throw new EvidenceReviewError(400,'unsupported_expectation','The expected name and grade must occur in the cited text');
        fact={...expected,sourcePageId:input.sourcePageId};
      }
      const clusterId=randomUUID(),feedbackId=randomUUID();
      const component={route_parsing:'route_parser',normalization:'normalizer',table_reconstruction:'table_reconstruction',ocr_text:'ocr_text',cleanup:'cleanup'}[input.component];
      const requiresPixels=['cleanup','ocr_text','table_reconstruction'].includes(input.component);
      await client.query(`INSERT INTO parser_gap_clusters(id,component,gap_key,summary,parser_version,status,accepted_count,source_document_count,
        finding_count,eligibility_json) VALUES($1,$2,$3,$4,$5,$6,1,1,1,$7::jsonb)`,[clusterId,component,`document-feedback:${feedbackId}`,input.problem,
        fact.extractionVersion,requiresPixels?'blocked':'eligible',JSON.stringify({eligible:!requiresPixels,
          ...(requiresPixels?{blockedReason:'independent_regressions_required',expectationId}:{basis:'human_confirmed_expected_fact'})})]);
      await client.query(`INSERT INTO parser_gap_evidence(cluster_id,source_kind,source_id,source_document_id,source_page_id,parser_version,
        component,gap_key,human_status,severity,entity_type,evidence_text,problem,suggested_value_json)
        VALUES($1,'document_feedback',$2,$3,$4,$5,$6,$7,'accepted','medium',$8,$9,$10,$11::jsonb)`,[clusterId,feedbackId,view.documentId,
        input.sourcePageId,fact.extractionVersion,component,`document-feedback:${feedbackId}`,fact.entityType??null,fact.sourceText??fact.expectedText??fact.excludedText??JSON.stringify(fact.cells),input.problem,
        JSON.stringify({expectedFact:fact})]);
      const result=await client.query(`INSERT INTO parser_feedback_links(source_document_id,ingestion_run_id,source_page_id,component,expected_fact,problem,actor_user_id,id,cluster_id,expectation_id)
        VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9,$10) RETURNING id,cluster_id AS "clusterId"`,[view.documentId,view.run!.id,input.sourcePageId,input.component,JSON.stringify(fact),input.problem,actor.topomareUserId,feedbackId,clusterId,expectationId]);
      return result.rows[0];
    });
  }));

  async function submitBatch(id:string,actorId:string,context:TopomareBrowserRequestContext) {
    const batch=(await pool.query('SELECT * FROM submission_batches WHERE id=$1',[id])).rows[0] as Row|undefined;
    if(!batch)throw new EvidenceReviewError(404,'submission_batch_not_found','Submission batch not found');
    if(batch.submitting_user_id!==actorId)throw new EvidenceReviewError(409,'submission_identity_conflict','Retry with the original submitting Platform account');
    const documentId=String((await pool.query('SELECT source_document_id FROM document_final_stamps WHERE id=$1',
      [batch.document_stamp_id])).rows[0]?.source_document_id);
    const guard=await pool.connect();
    try{
    await guard.query("SELECT pg_advisory_lock(hashtext('source-purge'),hashtext($1))",[documentId]);
    if((await guard.query('SELECT 1 FROM source_batch_abandonments WHERE batch_id=$1',[id])).rows.length)
      throw new EvidenceReviewError(409,'batch_abandoned','This unsubmitted batch was abandoned when its source was removed');
    const purging=(await guard.query(`SELECT reason FROM source_purge_intents WHERE source_document_id=$1
      UNION ALL SELECT 'admin_removed' FROM source_retirements t WHERE t.source_id=$1 OR EXISTS(
        SELECT 1 FROM web_snapshots s WHERE s.source_document_id=$1 AND s.web_source_id=t.source_id)
      LIMIT 1`,[documentId])).rows[0];
    if(purging)throw new EvidenceReviewError(409,'source_purging','This source is being purged; unsubmitted facts were abandoned');
    const priorSeal=(await pool.query('SELECT * FROM submission_batch_seals WHERE batch_id=$1',[id])).rows[0];
    const allowed=(await guard.query(`SELECT rockingest_automation_allowed() AS automation,
      EXISTS(SELECT 1 FROM source_cycles c JOIN document_final_stamps s ON s.ingestion_run_id=c.id
        WHERE s.id=$1 AND (c.state='active' OR (c.state='ended' AND $2::boolean AND EXISTS(
          SELECT 1 FROM source_cycle_events e WHERE e.cycle_id=c.id AND e.event_kind='ended'
            AND e.details->>'reason'='superseded_by_later_run')))) AS cycle`,
      [batch.document_stamp_id,Boolean(priorSeal)])).rows[0];
    if(!allowed?.automation||!allowed?.cycle)
      throw new EvidenceReviewError(409,'processing_suspended','Continue automation and this cycle before submitting');
    const successes=(await pool.query("SELECT member_kind,member_id FROM submission_batch_attempts WHERE batch_id=$1 AND state='succeeded'",[id])).rows;
    const members=batch.sealed_members as Row[];
    // Only a fully sealed, revision-checked batch can start external calls.
    // Later retries use that immutable seal even when current review has changed.
    if(!priorSeal) {
      const stamp=(await pool.query('SELECT * FROM document_final_stamps WHERE id=$1',[batch.document_stamp_id])).rows[0] as Row;
      const before=await loadReviewWorkspace(pool,String(stamp.source_document_id));
      if(before.reviewSetSha256!==stamp.approved_set_sha256)throw new EvidenceReviewError(409,'stale_review_set','Document changed before its envelopes were sealed');
      const envelopes:Row[]=[];
      for(const member of members) {
        try {
          const envelope=member.kind==='candidate'?await candidates.seal(member.stampId,member.request,context,actorId)
            :await subjects.seal(member.id,member.request,context,actorId);
          envelopes.push({kind:member.kind,id:member.id,...envelope});
        } catch(error) {
          const code=error instanceof Error&&'code' in error?String(error.code):'sealing_failed';
          await pool.query("INSERT INTO submission_batch_attempts(batch_id,member_kind,member_id,state,error_code) VALUES($1,$2,$3,'failed',$4)",[id,member.kind,member.id,code]);
          throw error;
        }
      }
      await evidenceOperation(pool,{topomareUserId:actorId,displayName:'Authorized submitter'},`submission.batch.prepared:${id}`,
        {requestId:id},async client=>{
          await lockDocument(client,String(stamp.source_document_id));
          const after=await loadReviewWorkspace(client,String(stamp.source_document_id));
          if(after.reviewSetSha256!==stamp.approved_set_sha256)throw new EvidenceReviewError(409,'stale_review_set','Document changed while sealing; no proposals were submitted');
          await client.query('INSERT INTO submission_batch_seals(batch_id,document_stamp_id,envelopes) VALUES($1,$2,$3::jsonb)',
            [id,stamp.id,JSON.stringify(envelopes)]);
          return {id};
        });
    }
    for(const member of members){
      if(successes.some(s=>s.member_kind===member.kind&&s.member_id===member.id))continue;
      try {const receipt=member.kind==='candidate'?await candidates.submit(member.stampId,member.request,context,actorId)
        :await subjects.submit(member.id,member.request,context,actorId);
        await pool.query("INSERT INTO submission_batch_attempts(batch_id,member_kind,member_id,state,receipt) VALUES($1,$2,$3,'succeeded',$4::jsonb)",[id,member.kind,member.id,JSON.stringify(receipt)]);
      }catch(error){const code=error instanceof Error && 'code' in error?String(error.code):'submission_failed';
        await pool.query("INSERT INTO submission_batch_attempts(batch_id,member_kind,member_id,state,error_code) VALUES($1,$2,$3,'failed',$4)",[id,member.kind,member.id,code]);}
    }
    return {id,attempts:(await pool.query('SELECT * FROM submission_batch_attempts WHERE batch_id=$1 ORDER BY created_at,id',[id])).rows};
    }finally{
      await guard.query("SELECT pg_advisory_unlock(hashtext('source-purge'),hashtext($1))",[documentId]);
      guard.release();
    }
  }
  async function prepareBatch(actor:WorkspaceActor,documentStampId:string,requestId:string){
    const input={requestId,documentStampId};
    return evidenceOperation(pool,actor,'submission.batch.seal',input,async client=>{
      const stamp=(await client.query('SELECT * FROM document_final_stamps WHERE id=$1',[documentStampId])).rows[0] as Row|undefined;
      if(!stamp||stamp.outcome!=='approved')throw new EvidenceReviewError(409,'stamp_required','An approved document Final Stamp is required');
      const existing=(await client.query('SELECT id,submitting_user_id FROM submission_batches WHERE document_stamp_id=$1',[stamp.id])).rows[0];
      if(existing){
        if(existing.submitting_user_id!==actor.topomareUserId)throw new EvidenceReviewError(409,'submission_identity_conflict','Retry with the original submitting Platform account');
        return {id:String(existing.id)};
      }
      await lockDocument(client,String(stamp.source_document_id));
      const view=await loadReviewWorkspace(client,String(stamp.source_document_id));
      if(view.reviewSetSha256!==stamp.approved_set_sha256)throw new EvidenceReviewError(409,'stale_review_set','Document changed after its Final Stamp');
      const members=(await client.query('SELECT * FROM document_final_stamp_members WHERE document_stamp_id=$1 AND publishable ORDER BY member_kind,member_id',[stamp.id])).rows;
      const sealed=members.map(m=>{const mapping=view.mappings.find((x:Row)=>x.kind===m.member_kind&&x.id===m.member_id);
        if(!mapping)throw new EvidenceReviewError(409,'mapping_required','Map each publishable fact before submission');
        return {kind:m.member_kind,id:m.member_id,stampId:m.member_stamp_id,request:m.member_kind==='candidate'?mapping.request:
          {...mapping.request,requestId:randomUUID(),finalStampId:m.member_stamp_id}};});
      const result=await client.query(`INSERT INTO submission_batches(document_stamp_id,submitting_user_id,request_id,sealed_members)
        VALUES($1,$2,$3,$4::jsonb) RETURNING id`,[stamp.id,actor.topomareUserId,requestId,JSON.stringify(sealed)]);
      return result.rows[0] as {id:string};
    });
  }
  async function submitReadyDocument(documentId:string,actor:WorkspaceActor,context:TopomareBrowserRequestContext){
    const view=await loadReviewWorkspace(pool,documentId);
    if(!view.readiness.ready)return {state:'waiting' as const,blockers:view.readiness.blockers};
    const stamp=view.stamp?.reviewer_user_id===actor.topomareUserId?view.stamp:
      await stampDocument(actor,documentId,{requestId:randomUUID(),reviewSetSha256:view.reviewSetSha256,
        outcome:view.readiness.publishableCount?'approved':'reviewed_empty'});
    if(stamp.outcome==='reviewed_empty')return {state:'completed_empty' as const};
    const batch=await prepareBatch(actor,String(stamp.id),randomUUID());
    return {state:'submitted' as const,batch:await submitBatch(batch.id,actor.topomareUserId,context)};
  }
  app.post(`${prefix}/submission-batches`,authorized('review',true,async request=>{
    const actor=evidenceActor(request),input=z.object({requestId:Id,documentStampId:Id}).strict().parse(request.body);
    const batch=await prepareBatch(actor,input.documentStampId,input.requestId);
    return submitBatch(batch.id,actor.topomareUserId,upstream.context(request.headers));
  }));
  app.post(`${prefix}/submission-batches/:id/retry`,authorized('review',true,async request=>{
    Empty.parse(request.body);return submitBatch(Params.parse(request.params).id,evidenceActor(request).topomareUserId,upstream.context(request.headers));
  }));
  app.get(`${prefix}/submission-batches`,authorized('review',false,async request=>{
    evidenceActor(request);const query=pageQuery.parse(request.query);
    return {batches:(await pool.query(`SELECT b.*,d.original_filename AS filename,
      (SELECT count(DISTINCT member_id)::int FROM submission_batch_attempts a WHERE a.batch_id=b.id AND a.state='succeeded') AS submitted,
      jsonb_array_length(b.sealed_members) AS total FROM submission_batches b JOIN document_final_stamps s ON s.id=b.document_stamp_id
      JOIN source_documents d ON d.id=s.source_document_id ORDER BY b.created_at DESC LIMIT $1 OFFSET $2`,[query.limit,query.offset])).rows};
  }));
  app.get(`${prefix}/submission-batches/:id`,authorized('review',false,async request=>{
    evidenceActor(request);const {id}=Params.parse(request.params);
    return {batch:(await pool.query('SELECT * FROM submission_batches WHERE id=$1',[id])).rows[0]??null,
      attempts:(await pool.query('SELECT * FROM submission_batch_attempts WHERE batch_id=$1 ORDER BY created_at,id',[id])).rows};
  }));
  return {submitReadyDocument,retryBatch:submitBatch};
}
