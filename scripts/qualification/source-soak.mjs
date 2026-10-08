import {readFile,stat} from 'node:fs/promises';
import path from 'node:path';

/** Qualification is independent of the progressive human-review UI and dispatch hints. */
export function classifySoak(snapshot){
  const outstanding={...snapshot.outstanding};
  const add=(key,n=1)=>{if(n>0)outstanding[key]=(outstanding[key]??0)+n;};
  if(snapshot.capture?.state!=='promoted')add('file_preparation');
  if(snapshot.capture?.deletion_state==='pending')add('input_cleanup');
  if(snapshot.web?.captureStatus!=='completed'||!snapshot.web?.documentId)add('website_capture');
  if(snapshot.web?.checkStatus!=='completed')add('website_check');
  if(snapshot.web?.checkDue)add('website_check_due');
  if(!snapshot.sources.some(s=>s.kind==='file'))add('missing_source');
  if(!snapshot.sources.some(s=>s.kind==='web'))add('missing_source');
  for(const child of snapshot.attachments??[]){if(child.state!=='promoted')add('attachment_preparation');}
  for(const source of snapshot.sources){
    if(!source.runId||source.status!=='completed')add('ingestion');
    if(source.kind==='file'&&source.expectedPages!==20)add('pdf_page_count');
    if(!source.expectedPages||source.pages!==source.expectedPages||source.firstPage!==1||source.lastPage!==source.expectedPages)add('page_coverage');
    add('missing_page_review',Math.max(0,source.pages-source.reviewedPages));
    add('missing_presentation',Math.max(0,source.pages-source.presentedPages));
    if(!source.adjudicated)add('ocr_adjudication');
    if(source.topoState!=='succeeded'||!source.topoRevisionId||!source.nativeTopoReceipt||!source.topoVerified)add('topo_extraction_verification');
    if(source.pipelineError)add('pipeline_error');
    if(source.copyRequired&&!source.copyReady)add('prepared_source_copy');
    if(source.sourceCycleState==='suspended'||source.sourceCycleState==='ended')add('source_stopped');
    add('missing_candidate_review',source.unreviewedCandidates??0);
  }
  if(snapshot.paused)add('automation_paused');
  if(snapshot.humanDecisions!==0)add('unexpected_human_decision');
  const total=Object.values(outstanding).reduce((a,b)=>a+Number(b),0);
  return {...snapshot,schemaVersion:'rockingest.source-soak.v1',outstanding,totalOutstanding:total,
    complete:total===0,state:total===0?'awaiting_human_review':'processing'};
}

export async function observeSoak(database,{captureId,webSourceId,evidenceRoot='/var/lib/rockingest/evidence',
  copyRequired=Boolean(process.env.ROCKDB_SOURCE_COPY_ORIGIN&&process.env.ROCKDB_SOURCE_COPY_TOKEN_FILE)}){
  await database.query('BEGIN READ ONLY');
  try{
    await database.query("SET LOCAL jit=off; SET LOCAL statement_timeout='10s'");
    const capture=(await database.query('SELECT id,state,source_document_id,deletion_state FROM source_captures WHERE id=$1',[captureId])).rows[0]??null;
    const web=(await database.query(`SELECT s.id,s.next_check_at<=now() AS "checkDue",w.source_document_id AS "documentId",w.status AS "captureStatus",
      c.status AS "checkStatus",c.error_message AS "checkError",c.result_summary_json AS "captureSummary",
      cp.updated_at AS "checkpointAt",cp.checkpoint_json->>'lastPageCompletedAt' AS "captureProgressAt",jsonb_array_length(cp.checkpoint_json->'pages') AS "capturedPages",
      jsonb_array_length(cp.checkpoint_json->'queue') AS "queuedPages"
      FROM web_sources s LEFT JOIN LATERAL(SELECT * FROM web_snapshots w WHERE w.web_source_id=s.id ORDER BY captured_at DESC,id DESC LIMIT 1)w ON true
      LEFT JOIN LATERAL(SELECT * FROM web_source_checks c WHERE c.web_source_id=s.id ORDER BY created_at DESC,id DESC LIMIT 1)c ON true
      LEFT JOIN web_capture_checkpoints cp ON cp.check_id=c.id WHERE s.id=$1`,[webSourceId])).rows[0]??null;
    const attachments=(await database.query(`SELECT id,state,source_document_id,filename FROM source_captures
      WHERE origin->>'webSourceId'=$1 ORDER BY created_at,id`,[webSourceId])).rows;
    // This greenfield qualification includes native document attachments and
    // retained source versions; their unfinished jobs cannot be hidden by the roots.
    const ids=(await database.query('SELECT id FROM source_documents ORDER BY id')).rows.map(row=>row.id);
    const sources=(await database.query(`SELECT d.id,d.source_kind AS "sourceKind",d.sha256,d.storage_path AS "storagePath",
      r.id AS "runId",r.status,r.page_count AS "expectedPages",r.next_page_number AS "nextPage",r.error_message AS "ingestionError",c.state AS "sourceCycleState",
      (SELECT count(*)::int FROM source_pages p WHERE p.ingestion_run_id=r.id) AS pages,
      (SELECT min(page_number) FROM source_pages p WHERE p.ingestion_run_id=r.id) AS "firstPage",
      (SELECT max(page_number) FROM source_pages p WHERE p.ingestion_run_id=r.id) AS "lastPage",
      (SELECT count(*)::int FROM source_pages p WHERE p.ingestion_run_id=r.id AND rockingest_page_review_complete(p.id)) AS "reviewedPages",
      (SELECT count(*)::int FROM source_pages p WHERE p.ingestion_run_id=r.id AND EXISTS(SELECT 1 FROM source_page_presentation_jobs j
        WHERE j.source_page_id=p.id AND j.source_sha256=d.sha256 AND j.recipe_version='review-page-presentation-v1' AND j.state='succeeded' AND j.artifact_id IS NOT NULL)) AS "presentedPages",
      rockingest_page_adjudications_complete(r.id) AS adjudicated,
      t.state AS "topoState",t.revision_id AS "topoRevisionId",t.completed_pages AS "topoCompletedPages",t.total_pages AS "topoTotalPages",t.error_code AS "topoError",
      v.independent_receipt IS NOT NULL AS "nativeTopoReceipt",v.verification_receipt->>'ready'='true' AS "topoVerified",
      jsonb_array_length(COALESCE(v.independent_receipt->'issues','[]'::jsonb)) AS "topoIssueCount",
      g.error_code AS "pipelineError",
      EXISTS(SELECT 1 FROM source_copy_receipts copy WHERE copy.source_document_id=d.id AND copy.prepared_sha256=d.sha256) AS "copyReady",
      (SELECT count(*)::int FROM candidate_entities x WHERE x.ingestion_run_id=r.id
        AND NOT EXISTS(SELECT 1 FROM codex_candidate_decision_proposals p WHERE p.candidate_entity_id=x.id)) AS "unreviewedCandidates"
      FROM source_documents d LEFT JOIN LATERAL(SELECT * FROM ingestion_runs r WHERE r.source_document_id=d.id ORDER BY r.created_at DESC,r.id DESC LIMIT 1)r ON true
      LEFT JOIN source_cycles c ON c.id=r.id LEFT JOIN source_pipeline_progress g ON g.ingestion_run_id=r.id
      LEFT JOIN LATERAL(SELECT * FROM topo_record_jobs t WHERE t.ingestion_run_id=r.id ORDER BY t.created_at DESC,t.id DESC LIMIT 1)t ON true
      LEFT JOIN topo_record_revisions v ON v.id=t.revision_id WHERE d.id=ANY($1::uuid[]) ORDER BY d.id`,[ids])).rows.map(s=>({...s,copyRequired,
        kind:s.id===capture?.source_document_id?'file':s.id===web?.documentId?'web':'related'}));
    const runs=sources.map(s=>s.runId).filter(Boolean);
    const jobs=(await database.query(`WITH latest AS(SELECT DISTINCT ON(workload,resource_type,resource_id) id,workload,resource_type,resource_id,state,last_error_code,created_at,started_at,finished_at,available_at,next_retry_at
      FROM codex_jobs WHERE input_json->>'ingestionRunId'=ANY($1::text[]) OR resource_id=ANY($1::uuid[])
        OR resource_id IN(SELECT id FROM source_pages WHERE ingestion_run_id=ANY($1::uuid[]))
        OR resource_id IN(SELECT id FROM candidate_entities WHERE ingestion_run_id=ANY($1::uuid[]))
      ORDER BY workload,resource_type,resource_id,created_at DESC,id DESC)
      SELECT * FROM latest WHERE state<>'succeeded' ORDER BY created_at`,[runs])).rows;
    const outstanding={};
    for(const job of jobs){const key=job.workload+':'+job.state;outstanding[key]=(outstanding[key]??0)+1;}
    const counters={
      source_highlights:`SELECT count(*)::int n FROM source_pages p WHERE p.artifact->'webSnapshot'->'visualEvidence'->>'renderer'='captured-html-print-v1'
        AND p.artifact->'webSnapshot'->'visualEvidence'->'locations'->>'version' IS DISTINCT FROM 'captured-html-print-locations-v1'
        AND NOT EXISTS(SELECT 1 FROM extraction_artifacts a WHERE a.source_page_id=p.id AND a.artifact_type='captured-html-print-locations-v1'
          AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
          AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256')`,
      preparation_jobs:"SELECT count(*)::int n FROM capture_preparation_jobs WHERE state IN('queued','running')",
      ingestion_jobs:"SELECT count(*)::int n FROM ingestion_runs WHERE status IN('queued','processing')",
      ocr_retry:"SELECT count(*)::int n FROM ocr_retry_jobs WHERE state IN('queued','running','failed')",
      evidence_computation:"SELECT count(*)::int n FROM evidence_computation_jobs WHERE state IN('queued','running','failed')",
      fact_correction:"SELECT count(*)::int n FROM fact_correction_jobs WHERE state IN('queued','running','failed')",
      qr_capture:"SELECT count(*)::int n FROM qr_capture_requests WHERE state IN('queued','running','failed')",
      agent_calls:"SELECT count(*)::int n FROM agent_calls WHERE state='running'",
      connection_checks:"SELECT count(*)::int n FROM agent_connection_tests t JOIN agent_connections c ON c.id=t.connection_id WHERE t.state IN('queued','running') AND t.connection_revision=c.configuration_revision AND c.enabled AND c.auth_blocked_revision IS DISTINCT FROM c.configuration_revision",
      parser_repair:"SELECT count(*)::int n FROM auto_patch_runs WHERE status NOT IN('merged','rolled_back','cancelled')",
      parser_fixtures:"SELECT count(*)::int n FROM parser_gap_clusters WHERE fixture_readiness IN('pending','blocked') AND (eligibility_json->>'eligible'='true' OR eligibility_json->>'blockedReason'='fixture_evidence_missing')",
      approved_delivery:"SELECT count(*)::int n FROM approved_delivery_outbox WHERE state NOT IN('delivered')",
      finalization:"SELECT count(*)::int n FROM topo_record_jobs WHERE state IN('passes_complete','finalizing')"
    };
    for(const [stage,sql] of Object.entries(counters)){const n=(await database.query(sql)).rows[0].n;if(n)outstanding[stage]=n;}
    const evidence=(await database.query(`SELECT storage_path AS p FROM source_documents WHERE id=ANY($1::uuid[])
      UNION SELECT p.image_storage_path FROM source_pages p WHERE ingestion_run_id=ANY($2::uuid[])`,[ids,runs])).rows;
    for(const {p} of evidence){
      if(!p){outstanding.missing_evidence=(outstanding.missing_evidence??0)+1;continue;}
      const resolved=path.resolve(evidenceRoot,p);
      if(!resolved.startsWith(path.resolve(evidenceRoot)+'/'))throw Error('evidence path outside root');
      try{if(!(await stat(resolved)).isFile())throw Error('not file');}catch{outstanding.missing_evidence=(outstanding.missing_evidence??0)+1;}
    }
    const accounts=(await database.query('SELECT id,health,auth_state,last_error_code,cooldown_until,auth_blocked_revision,configuration_revision FROM agent_connections ORDER BY id')).rows;
    const progress=(await database.query(`SELECT greatest((SELECT max(created_at) FROM source_pages),(SELECT max(created_at) FROM runtime_review_completion_receipts),
      (SELECT max(created_at) FROM topo_model_passes),(SELECT max(created_at) FROM source_cleanup_receipts),(SELECT max(captured_at) FROM web_snapshots),
      (SELECT max(created_at) FROM source_page_presentation_jobs WHERE state='succeeded'),(SELECT max(created_at) FROM codex_candidate_decision_proposals)) AS at`)).rows[0].at;
    const humanDecisions=(await database.query('SELECT count(*)::int n FROM fact_decisions')).rows[0].n;
    const paused=(await database.query("SELECT COALESCE((SELECT state='suspended' FROM source_automation_controls WHERE singleton),false) AS paused")).rows[0].paused;
    // Completion between samples is still work and restarts the quiet window.
    const activityTables=[
      ['extraction_artifacts',['created_at']],
      ['ingestion_runs',['created_at','started_at','checkpoint_at','completed_at']],
      ['web_source_checks',['created_at','updated_at','heartbeat_at','completed_at']],
      ['codex_jobs',['created_at','updated_at','finished_at']],['topo_record_jobs',['created_at','updated_at']],
      ['agent_calls',['created_at','finished_at']],['agent_connection_tests',['created_at','finished_at']],
      ['capture_preparation_jobs',['created_at','completed_at']],['source_page_presentation_jobs',['created_at','completed_at']],
      ['ocr_retry_jobs',['created_at','started_at','completed_at']],['evidence_computation_jobs',['created_at','started_at','completed_at']],
      ['fact_correction_jobs',['created_at','updated_at']],['qr_capture_requests',['created_at','updated_at']],
      ['auto_patch_runs',['created_at','updated_at']],['parser_gap_clusters',['created_at','updated_at']],
      ['approved_delivery_outbox',['created_at','delivered_at']],['source_copy_receipts',['verified_at']]
    ];
    const workActivityAt=(await database.query('SELECT max(at) AS at FROM ('+activityTables.map(([table,columns])=>
      `SELECT max(greatest(${columns.join(',')})) AS at FROM ${table}`).join(' UNION ALL ')+') activity')).rows[0].at;
    const lastProgressAt=[progress,web?.captureProgressAt].filter(Boolean).sort((a,b)=>new Date(b)-new Date(a))[0]??null;
    return classifySoak({observedAt:new Date().toISOString(),capture,web,attachments,sources,outstanding,jobs,accounts,lastProgressAt,workActivityAt,humanDecisions,paused});
  }finally{await database.query('ROLLBACK');}
}

if(process.argv.includes('--once')){
  const option=name=>process.argv[process.argv.indexOf(name)+1];
  const {default:pg}=await import('pg');
  const database=new pg.Client({connectionString:(await readFile('/run/secrets/api-database-url','utf8')).trim(),
    application_name:'rockingest-source-soak-readonly',connectionTimeoutMillis:3000});
  await database.connect();
  try{console.log(JSON.stringify(await observeSoak(database,{captureId:option('--capture-id'),webSourceId:option('--web-source-id')})));}
  finally{await database.end();}
}
