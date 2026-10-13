import {SourceProgressSchema,type SourceProgress,type FactWorkspace} from '@topomare/rockingest-core';
import {evidenceDate,type EvidenceClient} from './evidenceReviewStore.js';
import {sourceAdmission} from './sourceAdmission.js';
import {workflowTiming,workflowPauseWindows,type ClockEvent} from './workflowTiming.js';
import {workflowStageIssues} from './workflowStageHealth.js';

type Row=Record<string,any>;
const date=(value:unknown)=>value?evidenceDate(value):null;
const n=(value:unknown)=>Math.max(0,Number(value)||0);

/** Operational truth comes from the workflow. Domain tables supply evidence
 * counts, never an independent decision that a source is complete. */
export async function workflowSourceProgress(client:EvidenceClient,workspace:FactWorkspace,kind:'file'|'web'):Promise<SourceProgress|null>{
  const root=(await client.query(`SELECT p.* FROM workflow_progress p WHERE p.run_id IN(
      SELECT workflow_run_id FROM ingestion_runs WHERE id=$3
      UNION SELECT workflow_run_id FROM source_captures WHERE id=$1 OR source_document_id=$2
      UNION SELECT workflow_run_id FROM web_source_checks WHERE web_source_id=$1)
    ORDER BY (p.subject_kind='web_source') DESC,p.started_at DESC,p.run_id DESC LIMIT 1`,
    [workspace.sourceId,workspace.documentId,workspace.runId])).rows[0] as Row|undefined;
  if(!root)return null; // Historical evidence retains its legacy display until explicit cutover.
  const scopeSql=`WITH RECURSIVE scope(id) AS(SELECT $1::uuid UNION
    SELECT c.child_id FROM workflow_current_children c JOIN scope parent ON parent.id=c.parent_id),
    source_repairs(id) AS(SELECT DISTINCT t.run_id FROM workflow_tasks t
      JOIN workflow_runs r ON r.id=t.run_id WHERE r.subject_kind='repair' AND r.state IN('active','suspended')
        AND t.input->>'sourceDocumentId'=$2::text),
    related(id) AS(SELECT id FROM scope UNION SELECT id FROM source_repairs)`;
  const tasks=(await client.query(`${scopeSql} SELECT t.id,t.run_id,t.kind,t.stage,t.state,t.runnable,t.blocked_reason,t.interruption_class,
    t.available_at,t.provider_retry_at,t.executor,t.last_progress_at,
    GREATEST(t.created_at,(SELECT max(result.created_at) FROM workflow_dependencies dependency
      JOIN workflow_results result ON result.task_id=dependency.prerequisite_id AND result.result_key=dependency.result_key
      WHERE dependency.task_id=t.id)) AS eligible_at,
    (t.run_id=$1 OR EXISTS(SELECT 1 FROM source_repairs repair WHERE repair.id=t.run_id)) AS own_source
    FROM workflow_task_progress t
    JOIN related ON related.id=t.run_id ORDER BY t.created_at,t.id`,[root.run_id,workspace.documentId])).rows as Row[];
  // Unchanged observations reuse completed processing for this same website.
  // Follow that history without counting attached PDFs as pages of the parent.
  const row=(await client.query(`WITH RECURSIVE processing_scope(id,subject_kind,subject_id) AS(
      SELECT id,subject_kind,subject_id FROM workflow_runs WHERE id=$1
      UNION SELECT child.id,child.subject_kind,child.subject_id
        FROM processing_scope parent JOIN workflow_current_children edge ON edge.parent_id=parent.id
        JOIN workflow_runs child ON child.id=edge.child_id
        WHERE parent.subject_kind='web_source' AND child.subject_kind=parent.subject_kind
          AND child.subject_id=parent.subject_id AND child.state='completed')
    SELECT r.id AS ingestion_run_id,r.page_count,
      (SELECT count(*)::int FROM workflow_results result JOIN workflow_tasks t ON t.id=result.task_id
        WHERE t.run_id=COALESCE(r.workflow_run_id,$1) AND t.kind='source.extract' AND result.result_key LIKE 'page:%') AS extracted,
      (SELECT count(*)::int FROM workflow_tasks WHERE run_id=COALESCE(r.workflow_run_id,$1) AND kind='page.finalize' AND state='completed') AS verified,
      (SELECT count(DISTINCT input->>'sourcePageId')::int FROM workflow_tasks WHERE run_id=COALESCE(r.workflow_run_id,$1) AND kind='page.present' AND state='completed') AS presented,
      c.size_bytes,c.state AS capture_state,w.status AS check_status,
      CASE WHEN jsonb_typeof(cleanup.validation->'pages')='array'
        THEN jsonb_array_length(cleanup.validation->'pages') END AS validated_total,
      COALESCE(preparation.checkpoint->>'totalPages',(
        SELECT evidence->>'totalPages' FROM processing_checkpoints
        WHERE resource_type='capture' AND resource_id=c.id AND state='completed'
          AND evidence->>'inputSha256'=c.input_sha256
          AND evidence->>'recipeVersion'=preparation.recipe_version
          AND evidence->>'totalPages' IS NOT NULL
        ORDER BY created_at DESC,id DESC LIMIT 1))::integer AS preparation_total,
      CASE WHEN snapshot.status='completed' THEN snapshot.page_count END AS captured_total,
      COALESCE(snapshot.page_count,jsonb_array_length(checkpoint.checkpoint_json->'pages')) AS captured,
      jsonb_array_length(checkpoint.checkpoint_json->'queue') AS frontier,
      (SELECT count(*)::int FROM source_asset_evidence evidence WHERE evidence.ingestion_run_id=r.id) AS images,
      CASE WHEN EXISTS(SELECT 1 FROM source_pages current WHERE current.ingestion_run_id=r.id
        AND current.page_number=r.next_page_number) THEN r.next_page_number END AS current_page,
      (SELECT count(*)::int FROM source_asset_evidence evidence JOIN source_pages page ON page.id=evidence.source_page_id
        WHERE evidence.ingestion_run_id=r.id AND page.page_number=r.next_page_number) AS current_images,
      (SELECT max(evidence.created_at) FROM source_asset_evidence evidence WHERE evidence.ingestion_run_id=r.id) AS image_progress_at,
      (SELECT count(*)::int FROM workflow_current_children WHERE parent_id=COALESCE(r.workflow_run_id,$1)) AS child_count,
      (SELECT count(*)::int FROM workflow_current_children child JOIN workflow_runs run ON run.id=child.child_id
        WHERE child.parent_id=COALESCE(r.workflow_run_id,$1) AND run.state='completed') AS child_complete,
      (SELECT count(*)::int FROM workflow_runs run WHERE run.id=$1 AND run.discovery_closed_at IS NOT NULL) AS discovery_closed
    FROM(SELECT 1) seed
    LEFT JOIN LATERAL(SELECT run.* FROM ingestion_runs run JOIN processing_scope scope ON scope.id=run.workflow_run_id
      ORDER BY (run.workflow_run_id=$1) DESC,run.created_at DESC,run.id DESC LIMIT 1) r ON true
    LEFT JOIN source_captures c ON c.workflow_run_id=$1
    LEFT JOIN capture_preparation_jobs preparation ON preparation.capture_id=c.id
    LEFT JOIN source_cleanup_receipts cleanup ON cleanup.job_id=preparation.id
      AND cleanup.capture_id=c.id AND cleanup.source_document_id=c.source_document_id
      AND cleanup.input_sha256=c.input_sha256 AND cleanup.recipe_version=preparation.recipe_version
    LEFT JOIN web_source_checks w ON w.workflow_run_id=$1
    LEFT JOIN web_capture_checkpoints checkpoint ON checkpoint.check_id=w.id
    LEFT JOIN web_snapshots snapshot ON snapshot.web_source_check_id=w.id`,[root.run_id])).rows[0] as Row;
  const obligations=tasks.filter(task=>task.state!=='completed');
  const ownTasks=tasks.filter(task=>task.own_source);
  const ownObligations=obligations.filter(task=>task.own_source);
  const linkedObligations=obligations.filter(task=>!task.own_source);
  const stageOf=(task:Row):string=>task.own_source?String(task.stage):'Linked files';
  const complete=root.state==='completed'&&obligations.length===0&&n(root.remaining_children)===0;
  const pending=workspace.subjects.flatMap(subject=>subject.facts).filter(fact=>['pending','corrected'].includes(fact.decision));
  const facts={ready:pending.filter(fact=>fact.ready).length,awaitingVerification:pending.filter(fact=>!fact.ready).length,
    reviewed:workspace.subjects.flatMap(subject=>subject.facts).filter(fact=>['approved','rejected'].includes(fact.decision)).length};
  const grouped=new Map<string,SourceProgress['issues'][number]>();
  const issues:SourceProgress['issues']=[];
  for(const task of obligations){
    const reason=task.blocked_reason as string|null;if(!reason)continue;
    const paused=['automation_paused','web_monitor_paused'].includes(reason);
    const external=task.interruption_class==='external'||['agent_assignment_unavailable','agent_auth_unavailable'].includes(reason);
    const defect=task.interruption_class==='defective';
    const classification=paused?'paused':defect?'defect':external?'external':'wait';
    const retryAt=['retrying','external','defective'].includes(task.state)?date(task.available_at):date(task.provider_retry_at);
    const stage=stageOf(task);
    const key=[classification,stage,reason,retryAt].join(':');
    const previous=grouped.get(key);if(previous){previous.count++;continue;}
    grouped.set(key,{kind:classification,stage,code:reason,count:1,retryAt,
      message:paused?'Processing is paused':reason==='prerequisites_pending'?'Waiting for required upstream work':
        reason==='agent_assignment_unavailable'?'No available provider account for this task':
        reason==='agent_auth_unavailable'?'Provider authentication is unavailable':
        reason==='connection_check_required'?'Waiting for an automatic provider connection check':
        reason==='agent_account_cooldown'?'Waiting for the provider cooldown':
        defect?'Processing failed; automatic recovery is scheduled':external?'External source or provider is unavailable':'Automatic retry is scheduled'});
  }
  issues.push(...grouped.values());
  const executors=Object.fromEntries([...linkedObligations,...ownObligations]
    .filter(task=>(task.runnable||task.state==='running')&&task.executor!=='rockingest-coordinator')
    .map(task=>[task.executor,stageOf(task)]));
  const admission=await sourceAdmission(executors,executors,{client,since:new Date(root.started_at).getTime()});
  const clock=(await client.query(`SELECT event,created_at,evidence FROM workflow_events WHERE run_id=$1
    AND event IN('automation_paused','automation_resumed','suspended','resumed','downtime_started','downtime_ended')
    ORDER BY sequence`,[root.run_id])).rows as unknown as ClockEvent[];
  issues.push(...workflowStageIssues(ownTasks as Parameters<typeof workflowStageIssues>[0],{
    paused:root.state==='suspended'||issues.some(issue=>issue.kind==='paused'),
    pauseWindows:workflowPauseWindows(clock,new Date(root.started_at).getTime(),Date.now()),
    capacityWindows:admission.capacityWindows,
  }));
  for(const wait of admission.waits)if(wait.starved||['runtime_image_unavailable','runtime_configuration_unavailable','retry_backoff'].includes(wait.reason))
    issues.push({kind:'defect',stage:wait.stage,code:wait.starved?'capacity_starvation':wait.reason,count:1,
      message:wait.starved?'Processing has exceeded the resource waiting budget':'The processing worker is unavailable or failed',retryAt:wait.retryAt??null});
  const remaining=new Map<string,number>();
  // Stage counters and their progress clocks describe this source. Descendant
  // tasks still block completion, but belong to the linked-source barrier and
  // the child's own row; they cannot look like stalled parent extraction.
  for(const task of ownObligations)remaining.set(task.stage,(remaining.get(task.stage)??0)+1);
  const linkedRemaining=n(root.remaining_children)||new Set(linkedObligations.map(task=>task.run_id)).size;
  if(linkedRemaining)remaining.set('Linked files',linkedRemaining);
  if(!root.discovery_closed_at)remaining.set('Discovery still open',1);
  const capturedTask=tasks.find(task=>task.run_id===root.run_id&&['capture.web','capture.prepare'].includes(task.kind));
  const capturedDone=capturedTask?.state==='completed'||(!capturedTask&&Boolean(row.ingestion_run_id));
  // The immutable completed snapshot already fixes the extraction workload,
  // even while its first worker is waiting. An open crawl only gives a lower bound.
  const expectedTotal=row.page_count??row.validated_total??row.preparation_total??(kind==='web'&&capturedDone?row.captured_total:null);
  const expected=expectedTotal==null?null:n(expectedTotal);
  if(expected!==null&&n(row.extracted)<expected)remaining.set('Pages to extract',expected-n(row.extracted));
  const captured=kind==='web'?(row.captured==null?null:n(row.captured)):expected;
  const activity=complete?'Automated work complete':issues.some(issue=>issue.kind==='defect')?'Processing needs automatic recovery':
    issues.some(issue=>issue.kind==='external')?'Waiting for an external dependency':
    obligations.some(task=>task.state==='running')?'Processing source evidence':
    root.state==='suspended'?'Processing is paused':'Waiting for the next processing step';
  const events=(await client.query(`${scopeSql} SELECT interruption_class,count(*)::int AS count
    FROM workflow_events e JOIN related ON related.id=e.run_id WHERE interruption_class IS NOT NULL GROUP BY interruption_class`,
    [root.run_id,workspace.documentId])).rows;
  // A linked child's receipts must not refresh this source's stalled stage.
  // Child work remains included in the aggregate completion barrier above and
  // has its own source row and progress counters.
  const checkpoints=(await client.query(`SELECT task.kind,count(*)::int AS units,max(result.created_at) AS saved_at
    FROM workflow_results result JOIN workflow_tasks task ON task.id=result.task_id
    WHERE task.id=ANY($1::uuid[]) AND result.result_key<>'$complete'
      AND task.kind IN('capture.prepare','source.extract','codex.runtime_review','topo.passes')
    GROUP BY task.kind`,[ownTasks.map(task=>task.id)])).rows;
  const checkpointNames:Record<string,string>={'capture.prepare':'Preparation checkpoints','source.extract':'Extraction checkpoints',
    'codex.runtime_review':'Page review units','topo.passes':'Source verification passes'};
  return SourceProgressSchema.parse({
    capture:{state:capturedDone?'complete':capturedTask?.state==='defective'?'failed':kind==='file'?'preparing':capturedTask?.state==='running'?'capturing':'queued',
      pages:captured,totalPages:capturedDone?captured:null,discoveredPages:kind==='web'?n(captured)+(capturedDone?0:n(row.frontier)):null,
      bytesReceived:row.size_bytes==null?null:n(row.size_bytes)},
    extraction:{completed:n(row.extracted),total:expected},verification:{completed:n(row.verified),total:expected},
    presentation:{completed:n(row.presented),total:expected},facts,automatedComplete:complete,activity,
    linkedSources:{total:n(row.child_count),complete:n(row.child_complete)},
    sourceImages:{saved:n(row.images),currentPage:expected!==null&&n(row.current_page)<=expected?n(row.current_page)||null:null,
      savedOnCurrentPage:n(row.current_images),lastSavedAt:date(row.image_progress_at)},
    stageProgress:[{stage:'Automated tasks completed',pageNumber:null,completedUnits:ownTasks.length-ownObligations.length,
      totalUnits:complete?ownTasks.length:null,updatedAt:date(root.last_progress_at)},
      ...checkpoints.map(item=>({stage:checkpointNames[String(item.kind)],pageNumber:null,completedUnits:n(item.units),
        totalUnits:null,updatedAt:date(item.saved_at)}))],
    admission:admission.waits,lastProgressAt:date([...ownTasks.map(task=>date(task.last_progress_at)),date(row.image_progress_at)]
      .filter(Boolean).sort().at(-1)??root.last_progress_at),
    remaining:[...remaining].map(([stage,count])=>({stage,count})),issues,
    workflow:{runId:root.run_id,state:root.state,discoveryClosed:Boolean(root.discovery_closed_at),
      acceptedAt:date(root.accepted_at),startedAt:date(root.started_at),completedAt:date(root.completed_at),
      remainingTasks:obligations.length,readyTasks:obligations.filter(task=>task.runnable).length,
      runningTasks:obligations.filter(task=>task.state==='running').length,
      timing:workflowTiming({accepted_at:root.accepted_at,started_at:root.started_at,completed_at:root.completed_at},clock),
      interruptions:{working:n(events.find(event=>event.interruption_class==='working')?.count),
        defective:n(events.find(event=>event.interruption_class==='defective')?.count),
        external:n(events.find(event=>event.interruption_class==='external')?.count)}}});
}
