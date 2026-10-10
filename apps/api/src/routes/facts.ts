import type {FastifyInstance,FastifyRequest,FastifyReply} from 'fastify';
import {z} from 'zod';
import {FactDecisionInputSchema,SourceOverviewSchema,SourceOverviewV2Schema} from '@topomare/rockingest-core';
import {pool} from '../db.js';
import {boundFactWorkspace,publicFactWorkspace,factSource,recordFactDecisions} from '../factWorkspace.js';
import {sealApprovedDeliveries} from '../approvedDelivery.js';
import {evidenceOperation,evidenceDate,type EvidenceClient} from '../evidenceReviewStore.js';
import {evidenceActor,evidenceHandler} from './reconciliation.js';
import {authorizeWorkspaceRequest,type WorkspacePermission} from '../workspaceAuthorization.js';
import type {TopomareBrowserUpstream} from '../topomareBrowser.js';
import {CoalescedJsonReader} from '../coalescedJsonReader.js';
import {sourceProgress} from '../sourceProgress.js';
import {sourceHostStatus} from '../sourceHostStatus.js';

const Params=z.object({id:z.string().uuid()}).strict();
const Reads=new CoalescedJsonReader();
const Query=z.object({q:z.string().trim().max(200).default(''),limit:z.coerce.number().int().min(1).max(100).default(30),
  offset:z.coerce.number().int().nonnegative().default(0)}).strict();

export function sourceOverview(client:EvidenceClient,input:z.infer<typeof Query>,withProgress:true,withImageProgress?:boolean,withStageProgress?:boolean,withWorkflowProgress?:boolean):Promise<z.infer<typeof SourceOverviewV2Schema>>;
export function sourceOverview(client:EvidenceClient,input:z.infer<typeof Query>,withProgress?:false):Promise<z.infer<typeof SourceOverviewSchema>>;
export async function sourceOverview(client:EvidenceClient,input:z.infer<typeof Query>,withProgress=false,withImageProgress=false,withStageProgress=false,withWorkflowProgress=false){
  const rows=(await client.query(`WITH discovered AS(
    SELECT d.id,'file' AS kind,COALESCE(l.display_name,d.original_filename) AS name,
      origin.data->>'sourceUrl' AS url,d.created_at,parent.id AS parent_id,origin.data->>'pageUrl' AS origin_page_url
      FROM source_documents d LEFT JOIN LATERAL(SELECT label.display_name FROM source_labels label
        WHERE label.source_id=d.id OR label.source_id IN(SELECT c.id FROM source_captures c WHERE c.source_document_id=d.id)
        ORDER BY (label.source_id=d.id) DESC,label.updated_at DESC LIMIT 1)l ON true
      LEFT JOIN LATERAL(SELECT c.origin AS data FROM source_captures c WHERE c.source_document_id=d.id
        AND c.origin->>'kind'='web_attachment' ORDER BY c.created_at,c.id LIMIT 1)origin ON true
      LEFT JOIN web_sources parent ON parent.id::text=origin.data->>'webSourceId' AND parent.monitoring_status<>'archived'
        AND NOT EXISTS(SELECT 1 FROM source_retirements WHERE source_id=parent.id)
      WHERE d.source_kind='file_upload'
    UNION ALL SELECT w.id,'web',w.display_name,w.start_url,w.created_at,NULL::uuid,NULL::text
      FROM web_sources w WHERE w.monitoring_status<>'archived'
    UNION ALL SELECT c.id,'file',COALESCE(l.display_name,c.filename),c.origin->>'sourceUrl',c.created_at,
      parent.id,c.origin->>'pageUrl'
      FROM source_captures c LEFT JOIN source_labels l ON l.source_id=c.id
      LEFT JOIN web_sources parent ON parent.id::text=c.origin->>'webSourceId' AND c.origin->>'kind'='web_attachment'
        AND parent.monitoring_status<>'archived' AND NOT EXISTS(SELECT 1 FROM source_retirements WHERE source_id=parent.id)
      WHERE c.source_document_id IS NULL AND c.state IN('queued','preparing','failed')
  ), sources AS(SELECT * FROM discovered s WHERE NOT EXISTS(SELECT 1 FROM source_retirements WHERE source_id=s.id)),
  matches AS(SELECT DISTINCT COALESCE(parent_id,id) AS root_id FROM sources
    WHERE $1='' OR name ILIKE '%'||$1||'%' OR url ILIKE '%'||$1||'%'),
  roots AS(SELECT s.*,count(*) OVER()::int AS total FROM sources s JOIN matches m ON m.root_id=s.id
    WHERE s.parent_id IS NULL ORDER BY s.created_at DESC,s.id LIMIT $2 OFFSET $3)
  SELECT s.*,roots.total FROM roots JOIN sources s ON s.id=roots.id OR s.parent_id=roots.id
    ORDER BY roots.created_at DESC,roots.id,(s.id=roots.id) DESC,s.created_at,s.id`,[input.q,input.limit,input.offset])).rows;
  const items=[];
  for(const row of rows){
    const workspace=await boundFactWorkspace(client,String(row.id));
    const approved=workspace.documentId?(await client.query(`SELECT max(created_at) AS date FROM (
      SELECT created_at FROM fact_decisions WHERE source_document_id=$1 AND decision='approved'
      UNION ALL SELECT created_at FROM topo_export_approvals WHERE source_document_id=$1) a`,[workspace.documentId])).rows[0]?.date:null;
    const progress=withProgress?await sourceProgress(client,workspace,row.kind as 'file'|'web'):undefined;
    items.push({sourceId:String(row.id),documentId:workspace.documentId,displayName:workspace.displayName,sourceKind:row.kind,
      sourceUrl:row.url,parentSourceId:row.parent_id??null,originPageUrl:row.origin_page_url??null,
      status:progress?(progress.facts.ready>0?'ready_for_review':progress.automatedComplete?'approved':'processing'):workspace.status,
      activity:progress?.activity??workspace.activity,pendingFacts:workspace.pendingFacts,
      processing:progress?!progress.automatedComplete:workspace.processing,nextCheckAt:workspace.nextCheckAt,lastApprovedAt:approved?evidenceDate(approved):null,
      ...(progress?{progress}:{})});
  }
  if(withProgress)for(const item of items){
    if(!item.progress)continue;
    // Already-loaded V2 clients validate a strict response. New clients opt in
    // to additive image details without invalidating those open browser tabs.
    if(!withImageProgress)delete item.progress.sourceImages;
    if(!withStageProgress){delete item.progress.stageProgress;delete item.progress.admission;}
    const authoritative=Boolean(item.progress.workflow);
    if(!withWorkflowProgress)delete item.progress.workflow;
    if(authoritative)continue;
    const children=items.filter(child=>child.parentSourceId===item.sourceId);
    const complete=children.filter(child=>child.progress?.automatedComplete).length;
    item.progress.linkedSources={total:children.length,complete};
    if(complete<children.length){
      if(item.progress.automatedComplete)item.activity=item.progress.activity='Website processed; linked files still have work';
      item.progress.automatedComplete=false;item.processing=true;
      if(item.status==='approved')item.status='processing';
      item.progress.remaining.push({stage:'Linked files',count:children.length-complete});
    }
  }
  const overview={items,total:Number(rows[0]?.total??0),pollAfterMs:15000};
  return withProgress?SourceOverviewV2Schema.parse({...overview,schemaVersion:2,observedAt:new Date().toISOString(),host:await sourceHostStatus()}):SourceOverviewSchema.parse(overview);
}

export async function registerFactRoutes(app:FastifyInstance,platform:TopomareBrowserUpstream){
  const authorized=(permission:WorkspacePermission,mutation:boolean,
    handler:(request:FastifyRequest,reply:FastifyReply)=>Promise<unknown>)=>evidenceHandler(async(request,reply)=>{
      await authorizeWorkspaceRequest(platform,request.headers,{permission,mutation});
      evidenceActor(request);return handler(request,reply);
    });
  app.get('/api/internal/sources-overview',authorized('read',false,async(request,reply)=>{
    const query=Query.parse(request.query);
    return reply.type('application/json').send(await Reads.read(`overview:${JSON.stringify(query)}`,()=>sourceOverview(pool,query)));
  }));
  app.get('/api/internal/sources-overview/v2',authorized('read',false,async(request,reply)=>{
    const {imageProgress,stageProgress,workflowProgress,...query}=Query.extend({imageProgress:z.literal('1').optional(),stageProgress:z.literal('1').optional(),workflowProgress:z.literal('1').optional()}).parse(request.query);
    return reply.type('application/json').send(await Reads.read(`overview:v2:${imageProgress??'0'}:${stageProgress??'0'}:${workflowProgress??'0'}:${JSON.stringify(query)}`,
      ()=>sourceOverview(pool,query,true,imageProgress==='1',stageProgress==='1',workflowProgress==='1')));
  }));
  app.get('/api/internal/sources/:id/facts',authorized('read',false,async(request,reply)=>{
    const {id}=Params.parse(request.params),query=z.object({documentId:z.string().uuid().optional()}).strict().parse(request.query);
    return reply.type('application/json').send(await Reads.read(`facts:${id}:${query.documentId??'current'}`,async()=>
      publicFactWorkspace(await boundFactWorkspace(pool,id,query.documentId))));
  }));
  app.post('/api/internal/sources/:id/fact-decisions',authorized('review',true,async request=>{
    const {id}=Params.parse(request.params),actor=evidenceActor(request),input=FactDecisionInputSchema.parse(request.body);
    const approving=input.decisions.some(decision=>decision.decision==='approved');
    if(approving)await authorizeWorkspaceRequest(platform,request.headers,{permission:'submit',mutation:true});
    return evidenceOperation(pool,actor,`source.fact.decisions:${id}`,input,async client=>{
      const result=await recordFactDecisions(client,id,input,actor.topomareUserId);
      const deliveryIds=approving?await sealApprovedDeliveries(client,id,actor.topomareUserId,platform,platform.context(request.headers)):[];
      return {...result,deliveryIds};
    });
  }));
  app.patch('/api/internal/sources/:id/label',authorized('operate',true,async request=>{
    const {id}=Params.parse(request.params),input=z.object({requestId:z.string().uuid(),displayName:z.string().trim().min(1).max(160),
      edition:z.string().trim().max(240).nullable().default(null)}).strict().parse(request.body);
    return evidenceOperation(pool,evidenceActor(request),`source.label:${id}`,input,async client=>{
      const source=await factSource(client,id);
      if(source.kind==='web')await client.query('UPDATE web_sources SET display_name=$2,updated_at=now() WHERE id=$1',[id,input.displayName]);
      await client.query(`INSERT INTO source_labels(source_id,display_name,edition) VALUES($1,$2,$3)
        ON CONFLICT(source_id) DO UPDATE SET display_name=EXCLUDED.display_name,edition=EXCLUDED.edition,updated_at=now()`,
        [source.kind==='web'?id:source.documentId??id,input.displayName,input.edition]);
      return {id};
    });
  }));
}
