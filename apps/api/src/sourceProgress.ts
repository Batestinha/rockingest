import {SourceProgressSchema,type SourceProgress,type FactWorkspace} from '@topomare/rockingest-core';
import {evidenceDate,type EvidenceClient} from './evidenceReviewStore.js';
import {factActivityState,type FactActivityState} from './factActivity.js';
import {sourceAdmission} from './sourceAdmission.js';
import {workflowSourceProgress} from './workflowSourceProgress.js';

type Row=Record<string,any>;
const count=(value:unknown)=>Math.max(0,Number(value)||0);
const timestamp=(value:unknown)=>value?evidenceDate(value):null;
const total=(value:unknown)=>value===null||value===undefined?null:count(value);
const later=(...values:unknown[])=>values.map(timestamp).filter((value):value is string=>Boolean(value)).sort().at(-1)??null;
const webCaptureComplete=(row:Row)=>Boolean(row.snapshot_id)&&row.snapshot_status==='completed'&&
  !['queued','processing','failed'].includes(row.check_status);

function capacityWaitMs(windows:[number,number][],since:number,now:number):number{
  const merged:[number,number][]=[];
  for(const [start,end] of windows.map(([a,b])=>[Math.max(a,since),Math.min(b,now)] as [number,number])
    .filter(([a,b])=>Number.isFinite(a)&&Number.isFinite(b)&&b>a).sort((a,b)=>a[0]-b[0])){
    const last=merged.at(-1);
    if(last&&start<=last[1])last[1]=Math.max(last[1],end);else merged.push([start,end]);
  }
  return merged.reduce((sum,[a,b])=>sum+b-a,0);
}

export function stalledStages(row:Row,paused:boolean,issues:SourceProgress['issues'],now=Date.now(),jobs:Row[]=[]):SourceProgress['issues']{
  if(paused)return [];
  const stages:[string,number,number|null,unknown,string?][]=[
    ['Extraction',count(row.extracted_pages),total(row.expected_pages??row.prepared_pages??row.snapshot_pages),row.extraction_progress_at??row.extraction_eligible_at],
    ['Fact checks',count(row.verified_pages),total(row.extracted_pages),later(row.verification_progress_at,row.verification_eligible_at),'Page checks'],
    ['Evidence presentation',count(row.presented_pages),total(row.extracted_pages),later(row.presentation_progress_at,
      row.presentation_eligible_at??row.verification_eligible_at)],
    ['Preparation',row.extraction_eligible_at?1:0,row.preparation_eligible_at?1:0,row.preparation_progress_at??row.preparation_eligible_at],
    ['Capture',row.snapshot_status==='completed'?1:0,row.capture_eligible_at?1:0,row.capture_progress_at??row.capture_eligible_at],
    ['Source verification',row.topo_state==='succeeded'&&row.topo_verified?1:0,row.topo_eligible_at?1:0,row.topo_progress_at??row.topo_eligible_at],
    ['Finalization',0,['passes_complete','finalizing'].includes(row.topo_state)?1:0,row.topo_progress_at??row.topo_eligible_at],
    ['Prepared source transfer',row.copy_ready?1:0,row.copy_required?1:0,row.copy_eligible_at],
    ...jobs.map(job=>[String(job.stage),0,1,job.created_at] as [string,number,number,unknown]),
  ];
  return stages.flatMap(([stage,completed,required,progress,capacityStage=stage])=>{
    const at=timestamp(progress);
    const retryTimes=issues.filter(issue=>issue.stage===stage&&issue.kind==='wait'&&issue.retryAt)
      .map(issue=>Date.parse(issue.retryAt!)).filter(Number.isFinite);
    if(required===null||completed>=required||!at||
      issues.some(issue=>issue.stage===stage&&['external','paused'].includes(issue.kind)))return [];
    const resumed=timestamp(row.resumed_at);
    const since=Math.max(Date.parse(at),resumed?Date.parse(resumed):0,...retryTimes);
    const excluded=capacityWaitMs(row.capacity_windows?.[capacityStage]??[],since,now);
    const elapsed=Math.max(0,now-since-excluded);
    if(elapsed<15*60*1000)return [];
    return [{kind:'defect' as const,stage:stage!,code:'durable_progress_stalled',count:1,retryAt:null,
      message:`No completed work in this stage for ${Math.floor(elapsed/60000)} minutes${excluded?' excluding measured resource waits':''}; automatic recovery is overdue`}];
  });
}

export function progressIssue(reason:string,stage:string,retryAt:string|null=null):SourceProgress['issues'][number]{
  const common={stage,code:reason,count:1,retryAt};
  if(reason==='automation_paused')return {...common,kind:'paused',message:'Background processing is paused'};
  if(reason==='agent_account_cooldown')return {...common,kind:'wait',message:'Provider cooldown; automatic retry pending'};
  if(reason==='connection_check_required')return {...common,kind:'wait',message:'Waiting for an automatic provider connection check'};
  if(reason==='retry_backoff')return {...common,kind:'wait',message:'Waiting for an automatic retry'};
  if(reason==='agent_assignment_unavailable')return {...common,kind:'external',message:'No available provider account for this task'};
  if(reason.startsWith('agent_auth_'))return {...common,kind:'external',message:'Provider authentication is unavailable for this task'};
  return {...common,kind:'defect',message:stage==='Preparation'?'Source preparation failed':
    stage==='Capture'?'Website capture failed':stage==='Extraction'?'Source extraction failed':'Automated processing failed'};
}

/** Counts are durable results, never elapsed-time estimates or job-heartbeat progress. */
export function projectSourceProgress(workspace:FactWorkspace,kind:'file'|'web',row:Row,
  state:FactActivityState,jobs:Row[]):SourceProgress{
  const pending=workspace.subjects.flatMap(subject=>subject.facts).filter(fact=>['pending','corrected'].includes(fact.decision));
  const facts={ready:pending.filter(fact=>fact.ready).length,awaitingVerification:pending.filter(fact=>!fact.ready).length,
    reviewed:workspace.subjects.flatMap(subject=>subject.facts).filter(fact=>['approved','rejected'].includes(fact.decision)).length};
  const expected=total(row.expected_pages??row.prepared_pages??(kind==='web'?row.snapshot_pages:row.preparation_total));
  const captured=kind==='web'?total(row.captured_pages??row.snapshot_pages):expected;
  const captureDone=kind==='web'?webCaptureComplete(row):Boolean(workspace.documentId);
  const captureState=kind==='web'?(row.check_status==='failed'?'failed':captureDone?'complete':
    row.check_status==='processing'?'capturing':'queued'):
    captureDone?'complete':row.preparation_state==='failed'||row.capture_state==='failed'?'failed':'preparing';
  const issues:SourceProgress['issues']=[];
  if(state.paused||row.monitoring_status==='paused'||['suspended','ended'].includes(row.cycle_state))
    issues.push(progressIssue('automation_paused','Processing'));
  if(captureState==='failed')issues.push(progressIssue(String(kind==='web'?'capture_failed':row.preparation_error??'preparation_failed'),
    kind==='web'?'Capture':'Preparation'));
  if(row.run_status==='failed')issues.push(progressIssue('ingestion_failed','Extraction'));
  if(row.pipeline_error)issues.push(progressIssue(String(row.pipeline_error),'Finalization',timestamp(row.pipeline_retry)));
  for(const job of state.jobs){
    const stage=job.kind==='topo'?'Source verification':'Fact checks';
    if(job.lastFailureCode&&!job.lastFailureCode.startsWith('agent_'))
      issues.push(progressIssue(job.lastFailureCode,stage,job.retryAt??null));
    else if(job.reason)issues.push(progressIssue(job.reason,stage,job.retryAt??null));
  }
  for(const job of jobs.filter(job=>job.state==='failed'))
    issues.push(progressIssue(String(job.error_code??'processing_failed'),String(job.stage),timestamp(job.retry_at)));
  issues.push(...stalledStages(row,issues.some(issue=>issue.kind==='paused'),issues,Date.now(),
    [...jobs,...(row.final_review_jobs??[])]));
  for(const wait of row.admission??[]){
    if(wait.reason==='retry_backoff')
      issues.push({kind:'defect',stage:wait.stage,code:'worker_execution_failed',
        message:'Processing worker failed; an automatic retry is scheduled',count:1,retryAt:wait.retryAt??null});
    if(['runtime_image_unavailable','runtime_configuration_unavailable'].includes(wait.reason))
      issues.push({kind:'defect',stage:wait.stage,code:wait.reason,
        message:wait.reason==='runtime_image_unavailable'?'Required processing worker image is unavailable':'Processing worker configuration is unavailable',
        count:1,retryAt:wait.retryAt??null});
    if(wait.starved)issues.push({kind:'defect',stage:wait.stage,code:'capacity_starvation',
      message:'Required processing has exceeded the resource waiting budget',count:1,retryAt:null});
  }
  const grouped=new Map<string,SourceProgress['issues'][number]>();
  for(const issue of issues){const key=[issue.kind,issue.stage,issue.code,issue.retryAt].join(':');
    const previous=grouped.get(key);if(previous)previous.count++;else grouped.set(key,{...issue});}
  const remaining:SourceProgress['remaining']=[];
  const add=(stage:string,n:number)=>{if(n>0)remaining.push({stage,count:n});};
  if(!captureDone)add(kind==='web'?'Capture':'Preparation',1);
  if(expected===null)add('Extraction pending',row.run_status==='completed'?0:1);
  else add('Pages to extract',Math.max(0,expected-count(row.extracted_pages)));
  add('Page checks',Math.max(0,(expected??count(row.extracted_pages))-count(row.verified_pages)));
  add('Evidence presentation',Math.max(0,(expected??count(row.extracted_pages))-count(row.presented_pages)));
  for(const stage of new Set(jobs.map(job=>String(job.stage)).filter(stage=>stage!=='Evidence presentation')))add(stage,jobs.filter(job=>job.stage===stage).length);
  add('Fact checks',state.jobs.filter(job=>job.kind==='review').length);
  if(row.topo_state!=='succeeded'||!row.topo_verified)add('Source verification',1);
  if(row.pipeline_error)add('Finalization',1);
  if(row.copy_required&&!row.copy_ready)add('Prepared source transfer',1);
  if(workspace.processing&&remaining.length===0)add('Automated processing',1);
  const complete=!workspace.processing&&captureDone&&row.run_status==='completed'&&expected!==null&&
    remaining.length===0&&facts.awaitingVerification===0&&issues.length===0;
  let activity=workspace.activity;
  if(!captureDone&&kind==='file')activity=row.preparation_active===true?'Preparing the received file':'Waiting for file preparation';
  else if(row.run_status==='queued')activity='Waiting for an extraction slot';
  if(state.jobs.some(job=>job.state==='running'))activity='Reviewing facts and source coverage';
  if(complete)activity='Automated work complete';
  return SourceProgressSchema.parse({capture:{state:captureState,pages:captured,totalPages:captureDone?captured:null,
    discoveredPages:kind==='web'?captured===null?null:captured+count(row.queued_pages):null,bytesReceived:total(row.size_bytes)},
    extraction:{completed:count(row.extracted_pages),total:expected},
    sourceImages:{saved:count(row.saved_images),currentPage:total(row.current_page),
      savedOnCurrentPage:count(row.current_page_images),lastSavedAt:timestamp(row.image_progress_at)},
    verification:{completed:count(row.verified_pages),total:expected},
    presentation:{completed:count(row.presented_pages),total:expected},facts,automatedComplete:complete,activity,
    stageProgress:row.stage_progress??[],admission:row.admission??[],
    lastProgressAt:timestamp(row.last_progress_at),remaining,issues:[...grouped.values()]});
}

export function sourceAdmissionJobs(workspace:FactWorkspace,kind:'file'|'web',row:Row,state:FactActivityState){
  const jobs:Record<string,string>={};
  if(kind==='web'&&!webCaptureComplete(row))jobs['rockingest-capture']='Capture';
  if(kind==='file'&&!workspace.documentId)jobs['rockingest-preparation']='Preparation';
  if(['queued','processing'].includes(row.run_status))jobs[kind==='web'?'rockingest-web-extraction':'rockingest-ingestion']='Extraction';
  if(count(row.presented_pages)<count(row.extracted_pages))jobs['rockingest-evidence']='Evidence presentation';
  if(state.jobs.some(job=>job.kind==='review')){
    jobs['rockingest-runtime-review']='Fact checks';
    jobs['rockingest-candidate-review']='Fact checks';
  }
  if(state.jobs.some(job=>job.kind==='topo'))jobs['rockingest-topo-records']='Source verification';
  if(state.jobs.some(job=>job.reason==='connection_check_required'))
    jobs['rockingest-connection-check']='Provider connection check';
  return jobs;
}

export function sourceCapacityJobs(workspace:FactWorkspace,kind:'file'|'web',row:Row,state:FactActivityState){
  const jobs=sourceAdmissionJobs(workspace,kind,row,state);
  delete jobs['rockingest-runtime-review'];
  delete jobs['rockingest-candidate-review'];
  // Page review and final candidate review share a display stage, but have
  // different prerequisites and workers. Credit each eligible clock separately.
  if(count(row.verified_pages)<count(row.extracted_pages))jobs['rockingest-runtime-review']='Page checks';
  if(row.final_review_jobs?.length)jobs['rockingest-candidate-review']='Fact checks';
  return jobs;
}

export async function sourceProgress(client:EvidenceClient,workspace:FactWorkspace,kind:'file'|'web'){
  const workflow=await workflowSourceProgress(client,workspace,kind);
  if(workflow)return workflow;
  const row:Row=(await client.query(`SELECT r.status AS run_status,r.page_count AS expected_pages,cycle.state AS cycle_state,
    c.state AS capture_state,c.size_bytes,j.state AS preparation_state,j.error_code AS preparation_error,
    j.state='running' AND rockingest_preparation_claim_live(j.lease_token,j.checkpoint,j.lease_expires_at) AS preparation_active,
    COALESCE(j.checkpoint->>'totalPages',(SELECT evidence->>'totalPages' FROM processing_checkpoints
      WHERE resource_type='capture' AND resource_id=c.id AND state='completed'
        AND evidence->>'inputSha256'=c.input_sha256 AND evidence->>'recipeVersion'=j.recipe_version
        AND evidence->>'totalPages' ~ '^[1-9][0-9]*$'
      ORDER BY created_at DESC,id DESC LIMIT 1)) AS preparation_total,
    (SELECT jsonb_array_length(page_mapping) FROM source_cleanup_receipts WHERE source_document_id=$2 ORDER BY created_at DESC LIMIT 1) AS prepared_pages,
    w.monitoring_status,s.id AS snapshot_id,s.status AS snapshot_status,s.page_count AS snapshot_pages,k.status AS check_status,
    jsonb_array_length(cp.checkpoint_json->'pages') AS captured_pages,jsonb_array_length(cp.checkpoint_json->'queue') AS queued_pages,
    (SELECT count(*)::int FROM source_pages WHERE ingestion_run_id=$3
      AND (r.status='completed' OR page_number<r.next_page_number)) AS extracted_pages,
    images.saved AS saved_images,images.progress_at AS image_progress_at,
    current_page.page_number AS current_page,images.current_page_saved AS current_page_images,
    (SELECT count(*)::int FROM source_pages WHERE ingestion_run_id=$3 AND rockingest_page_review_complete(id)) AS verified_pages,
    (SELECT count(*)::int FROM source_pages p WHERE p.ingestion_run_id=$3 AND EXISTS(
      SELECT 1 FROM source_page_presentation_jobs j WHERE j.source_page_id=p.id AND j.state='succeeded'
        AND j.source_sha256=d.sha256 AND j.artifact_id IS NOT NULL)) AS presented_pages,
    t.state AS topo_state,t.id AS topo_job_id,t.total_pages AS topo_total_pages,
    t.discrepancy_retry_count AS topo_retry_count,
    (SELECT count(*)::int FROM topo_model_passes WHERE job_id=t.id) AS topo_saved_passes,
    v.verification_receipt->>'ready'='true' AS topo_verified,
    $4::boolean AS copy_required,EXISTS(SELECT 1 FROM source_copy_receipts copy
      WHERE copy.source_document_id=d.id AND copy.prepared_sha256=d.sha256) AS copy_ready,
    g.error_code AS pipeline_error,g.next_retry_at AS pipeline_retry,
    d.created_at AS extraction_eligible_at,
    CASE WHEN d.status='processed' THEN r.completed_at END AS copy_eligible_at,
    c.created_at AS preparation_eligible_at,k.created_at AS capture_eligible_at,
    (cp.checkpoint_json->>'lastPageCompletedAt')::timestamptz AS capture_progress_at,
    (SELECT max(created_at) FROM processing_checkpoints WHERE resource_type='capture' AND resource_id=c.id
      AND COALESCE((evidence->>'completedPages')::int,0)>0) AS preparation_progress_at,
    t.created_at AS topo_eligible_at,(SELECT max(created_at) FROM topo_model_passes WHERE job_id=t.id) AS topo_progress_at,
    greatest((SELECT max(created_at) FROM source_automation_events WHERE event_kind='continued'),
      (SELECT max(created_at) FROM source_cycle_events WHERE cycle_id=$3 AND event_kind='continued')) AS resumed_at,
    greatest((SELECT max(created_at) FROM source_pages WHERE ingestion_run_id=$3),images.progress_at,
      (SELECT max(created_at) FROM processing_checkpoints WHERE resource_type='ingestion' AND resource_id=$3 AND state='verified')) AS extraction_progress_at,
    (SELECT min(greatest(p.created_at,(SELECT min(a.created_at) FROM extraction_artifacts a
        WHERE a.source_page_id=p.id AND a.ingestion_run_id=$3 AND a.artifact_type='source_asset_set_v1')))
      FROM source_pages p WHERE p.ingestion_run_id=$3
      AND (r.status='completed' OR p.page_number<r.next_page_number)
      AND NOT rockingest_page_review_complete(p.id)) AS verification_eligible_at,
    (SELECT min(p.created_at) FROM source_pages p WHERE p.ingestion_run_id=$3
      AND (r.status='completed' OR p.page_number<r.next_page_number) AND NOT EXISTS(
        SELECT 1 FROM source_page_presentation_jobs j WHERE j.source_page_id=p.id AND j.state='succeeded'
          AND j.source_sha256=d.sha256 AND j.artifact_id IS NOT NULL)) AS presentation_eligible_at,
    greatest((SELECT max(x.created_at) FROM runtime_review_completion_receipts x JOIN source_pages p
      ON p.id=x.source_page_id WHERE p.ingestion_run_id=$3),
      (SELECT max(u.created_at) FROM runtime_review_unit_receipts u JOIN source_pages p ON p.id=u.source_page_id
        WHERE p.ingestion_run_id=$3)) AS verification_progress_at,
    (SELECT max(j.completed_at) FROM source_page_presentation_jobs j JOIN source_pages p
      ON p.id=j.source_page_id WHERE p.ingestion_run_id=$3 AND j.state='succeeded') AS presentation_progress_at,
    greatest((SELECT max(created_at) FROM source_pages WHERE ingestion_run_id=$3),images.progress_at,
      (SELECT max(created_at) FROM processing_checkpoints WHERE resource_type='ingestion' AND resource_id=$3 AND state='verified'),
      (SELECT max(u.created_at) FROM runtime_review_unit_receipts u JOIN source_pages p ON p.id=u.source_page_id WHERE p.ingestion_run_id=$3),
      (SELECT max(created_at) FROM extraction_artifacts WHERE ingestion_run_id=$3 AND artifact_type='captured-html-print-locations-v1'),
      (SELECT max(x.created_at) FROM runtime_review_completion_receipts x JOIN source_pages p ON p.id=x.source_page_id WHERE p.ingestion_run_id=$3),
      (SELECT max(p.created_at) FROM topo_model_passes p WHERE p.job_id=t.id),
      (SELECT max(completed_at) FROM source_page_presentation_jobs j JOIN source_pages p ON p.id=j.source_page_id WHERE p.ingestion_run_id=$3 AND j.state='succeeded'),
      (SELECT max(created_at) FROM source_cleanup_receipts WHERE source_document_id=$2),
      (SELECT max(created_at) FROM processing_checkpoints WHERE resource_type='capture' AND resource_id=c.id
        AND COALESCE((evidence->>'completedPages')::int,0)>0),
      (cp.checkpoint_json->>'lastPageCompletedAt')::timestamptz,s.captured_at,c.created_at,d.created_at) AS last_progress_at
    FROM (SELECT 1) seed LEFT JOIN source_documents d ON d.id=$2
    LEFT JOIN ingestion_runs r ON r.id=$3 LEFT JOIN source_cycles cycle ON cycle.id=r.id
    LEFT JOIN source_pages current_page ON current_page.ingestion_run_id=r.id
      AND current_page.page_number=r.next_page_number AND r.status IN('queued','processing')
    LEFT JOIN LATERAL(SELECT count(*)::int AS saved,max(e.created_at) AS progress_at,
      count(*) FILTER(WHERE e.source_page_id=current_page.id)::int AS current_page_saved
      FROM source_asset_evidence e JOIN source_assets a ON a.id=e.source_asset_id
        AND a.source_document_id=e.source_document_id AND a.source_page_id=e.source_page_id
      WHERE e.ingestion_run_id=r.id AND e.source_document_id=d.id)images ON true
    LEFT JOIN LATERAL(SELECT * FROM source_captures WHERE id=$1 OR source_document_id=$2 ORDER BY created_at DESC LIMIT 1)c ON true
    LEFT JOIN LATERAL(SELECT * FROM capture_preparation_jobs WHERE capture_id=c.id ORDER BY attempt DESC LIMIT 1)j ON true
    LEFT JOIN web_sources w ON w.id=$1
    LEFT JOIN LATERAL(SELECT * FROM web_snapshots WHERE web_source_id=w.id AND source_document_id=$2 ORDER BY captured_at DESC,id DESC LIMIT 1)s ON true
    LEFT JOIN LATERAL(SELECT * FROM web_source_checks WHERE web_source_id=w.id ORDER BY created_at DESC,id DESC LIMIT 1)k ON true
    LEFT JOIN web_capture_checkpoints cp ON cp.check_id=k.id
    LEFT JOIN LATERAL(SELECT * FROM topo_record_jobs WHERE ingestion_run_id=$3 ORDER BY created_at DESC,id DESC LIMIT 1)t ON true
    LEFT JOIN topo_record_revisions v ON v.id=t.revision_id LEFT JOIN source_pipeline_progress g ON g.ingestion_run_id=$3`,
  [workspace.sourceId,workspace.documentId,workspace.runId,
    Boolean(process.env.ROCKDB_SOURCE_COPY_ORIGIN&&process.env.ROCKDB_SOURCE_COPY_TOKEN_FILE)])).rows[0]??{};
  const state=workspace.runId?await factActivityState(client,workspace.runId):{
    jobs:[],paused:(await client.query("SELECT state='suspended' AS paused FROM source_automation_controls WHERE singleton")).rows[0]?.paused===true};
  // Completed page reviews do not complete candidate checks or source matching.
  // Track each current job, so other jobs and queue-count churn cannot hide it.
  row.final_review_jobs=[];
  if(workspace.runId&&row.run_status==='completed'&&state.jobs.some(job=>job.kind==='review')){
    row.final_review_jobs=(await client.query(`WITH latest AS MATERIALIZED (
      SELECT DISTINCT ON(workload,resource_type,resource_id) * FROM codex_jobs
      WHERE workload IN('candidate_review','targeted_repair') AND (
        input_json->>'ingestionRunId'=$1::text OR (resource_type='ingestion_run' AND resource_id=$1::uuid)
        OR (resource_type='candidate' AND resource_id IN(SELECT id FROM candidate_entities WHERE ingestion_run_id=$1::uuid))
        OR (resource_type='fact_feedback' AND resource_id IN(SELECT id FROM fact_feedback_batches WHERE ingestion_run_id=$1::uuid)))
      ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC
    ), evidence AS MATERIALIZED (
      SELECT CASE WHEN rockingest_page_adjudications_complete($1::uuid) THEN greatest(
        (SELECT completed_at FROM ingestion_runs WHERE id=$1::uuid),
        (SELECT max(first_at) FROM (SELECT min(created_at) AS first_at FROM runtime_review_completion_receipts
          WHERE ingestion_run_id=$1::uuid GROUP BY source_page_id,input_sha256) first_receipts),
        (SELECT max(created_at) FROM ocr_adjudications WHERE ingestion_run_id=$1::uuid AND action<>'retry_with_recipe')) END AS ready_at
    ) SELECT 'Fact checks' AS stage,j.state,greatest(j.created_at,e.ready_at,
        CASE WHEN j.resource_type='fact_feedback' THEN (SELECT max(created_at) FROM fact_repair_revisions
          WHERE batch_id=j.resource_id) END) AS created_at
      FROM latest j CROSS JOIN evidence e WHERE j.state IN('queued','running','rate_limited','failed')
        AND e.ready_at IS NOT NULL`,[workspace.runId])).rows;
  }
  row.stage_progress=[];
  if(row.topo_job_id)row.stage_progress.push({stage:'Source verification passes',pageNumber:null,
    completedUnits:count(row.topo_saved_passes),totalUnits:row.topo_retry_count?null:count(row.topo_total_pages)*2,
    updatedAt:timestamp(row.topo_progress_at)});
  if(workspace.runId){
    const phases=(await client.query(`SELECT evidence,created_at FROM processing_checkpoints
      WHERE resource_type='ingestion' AND resource_id=$1 AND state='verified'
        AND evidence->>'stage' IN('pdf_layout','pdf_tables','pdf_ocr')
      ORDER BY created_at DESC,id DESC LIMIT 1`,[workspace.runId])).rows;
    const latest:Row|undefined=phases[0];
    if(latest&&['queued','processing'].includes(row.run_status))row.stage_progress.push({stage:'PDF processing stages',
      pageNumber:Number(latest.evidence.result.pageNumber),completedUnits:({pdf_layout:1,pdf_tables:2,pdf_ocr:3} as Record<string,number>)[latest.evidence.stage],
      totalUnits:3,updatedAt:timestamp(latest.created_at)});
    const units:Row|undefined=(await client.query(`SELECT p.page_number,j.input_json,
        (SELECT count(*) FROM runtime_review_unit_receipts u WHERE u.source_page_id=p.id
          AND u.input_sha256=j.input_json->>'reviewInputSha256'
          AND u.manifest_sha256=j.input_json->>'reviewUnitManifest') AS completed_units,
        (SELECT max(u.created_at) FROM runtime_review_unit_receipts u WHERE u.source_page_id=p.id
          AND u.input_sha256=j.input_json->>'reviewInputSha256'
          AND u.manifest_sha256=j.input_json->>'reviewUnitManifest') AS progress_at
      FROM codex_jobs j JOIN source_pages p ON p.id=j.resource_id WHERE p.ingestion_run_id=$1
        AND j.workload='runtime_review' AND j.resource_type='source_page' AND j.state IN('queued','running','failed','rate_limited')
        AND j.input_json ? 'reviewUnitsTotal' ORDER BY j.updated_at DESC LIMIT 1`,[workspace.runId])).rows[0];
    if(units)row.stage_progress.push({stage:'Page review units',pageNumber:Number(units.page_number),
      completedUnits:count(units.completed_units),totalUnits:count(units.input_json.reviewUnitsTotal),updatedAt:timestamp(units.progress_at)});
  }
  const admission=await sourceAdmission(sourceAdmissionJobs(workspace,kind,row,state),sourceCapacityJobs(workspace,kind,row,state));
  row.admission=admission.waits;
  row.capacity_windows=admission.capacityWindows;
  const jobs=workspace.runId?(await client.query(`SELECT 'Evidence presentation' AS stage,j.state,j.error_code,j.available_at AS retry_at,j.created_at
      FROM source_page_presentation_jobs j JOIN source_pages p ON p.id=j.source_page_id WHERE p.ingestion_run_id=$1 AND j.state<>'succeeded'
    UNION ALL SELECT 'Text recovery',j.state,j.error_code,NULL::timestamptz,j.created_at FROM ocr_retry_jobs j JOIN ocr_adjudications a ON a.id=j.adjudication_id
      WHERE a.ingestion_run_id=$1 AND j.state<>'succeeded'
        AND NOT(j.state='failed' AND EXISTS(SELECT 1 FROM ocr_adjudications resolved
          WHERE resolved.ingestion_run_id=a.ingestion_run_id AND resolved.source_page_id=a.source_page_id
            AND resolved.region_id=a.region_id AND resolved.crop_sha256=a.crop_sha256
            AND resolved.sequence>a.sequence AND resolved.action<>'retry_with_recipe'
            AND resolved.sequence=(SELECT max(latest.sequence) FROM ocr_adjudications latest
              WHERE latest.ingestion_run_id=a.ingestion_run_id AND latest.source_page_id=a.source_page_id
                AND latest.region_id=a.region_id)))
    UNION ALL SELECT 'Fact corrections',j.state,j.error_code,j.next_retry_at,j.created_at FROM fact_correction_jobs j JOIN fact_decisions d ON d.id=j.decision_id
      WHERE d.ingestion_run_id=$1 AND j.state NOT IN('succeeded','cancelled')
    UNION ALL SELECT 'Linked evidence',state,error_code,available_at,created_at FROM qr_capture_requests WHERE ingestion_run_id=$1 AND state<>'succeeded'
    UNION ALL SELECT 'Evidence computation',j.state,j.error_code,NULL::timestamptz,j.created_at FROM evidence_computation_jobs j
      JOIN review_subject_revisions v ON v.subject_id=j.subject_id AND v.revision=j.expected_revision
      WHERE $2::uuid=ANY(v.source_document_ids) AND j.state<>'succeeded'
    UNION ALL SELECT 'Approved fact delivery',CASE WHEN error_code IS NULL THEN 'queued' ELSE 'failed' END,error_code,next_attempt_at,created_at
      FROM approved_delivery_outbox WHERE source_document_id=$2 AND state<>'delivered'
    UNION ALL SELECT 'Source highlights',CASE WHEN f.attempts>0 THEN 'failed' ELSE 'queued' END,'source_location_render_failed',
      CASE WHEN f.attempts<3 THEN f.last_at+interval '5 minutes' END,p.created_at
      FROM source_pages p LEFT JOIN LATERAL(SELECT count(*) AS attempts,max(created_at) AS last_at FROM extraction_artifacts a
        WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1-failure'
          AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
          AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256')f ON true
      WHERE p.ingestion_run_id=$1 AND p.artifact->'webSnapshot'->'visualEvidence'->>'renderer'='captured-html-print-v1'
        AND p.artifact->'webSnapshot'->'visualEvidence'->'locations'->>'version' IS DISTINCT FROM 'captured-html-print-locations-v1'
        AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1'
          AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
          AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256')`,
  [workspace.runId,workspace.documentId])).rows:[];
  return projectSourceProgress(workspace,kind,row,state,jobs);
}
