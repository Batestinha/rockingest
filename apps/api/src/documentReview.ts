import { randomUUID } from 'node:crypto';
import { z } from 'zod';
import { CandidatePayloadSchema } from '@topomare/rockingest-core';
import { pool } from './db.js';
import { evidenceHash, evidenceOperation, EvidenceReviewError, type EvidenceClient } from './evidenceReviewStore.js';
import { validateSubjectPayload } from './evidenceSubjectValidation.js';
import { loadSubject, stampSubjectInTransaction } from './reviewSubjectService.js';
import { CodexCandidateDecisionSchema, finalizeCodexCandidateDecisionProposalInTransaction } from './codexCandidateDecisions.js';
import type { WorkspaceActor } from './workspaceAuthorization.js';
import { webRouteTableCoverageIssues } from './sourceCoverage.js';
import { CatalogPublicationRequestSchema } from './catalogPublication.js';
import { SubjectPublicationRequestSchema } from './subjectPublicationProjection.js';
import { indexCandidatePayloads } from './evidencePayloadIndex.js';
import {availableWebSnapshotSql} from './webSnapshotDisposition.js';
import { jsonNormalizedEvidenceHash } from './jsonNormalizedEvidenceHash.js';
import {reviewFailureMessage,sourceRuntimeJobs} from './sourceRuntimeRetry.js';

type Row = Record<string, any>;
const Hash = z.string().regex(/^[a-f0-9]{64}$/);
export const MappingSchema = z.discriminatedUnion('kind', [
  z.object({ kind: z.literal('candidate'), id: z.string().uuid(), request: CatalogPublicationRequestSchema }).strict(),
  z.object({ kind: z.literal('subject'), id: z.string().uuid(), request: SubjectPublicationRequestSchema.omit({ finalStampId: true, requestId: true }) }).strict()
]);
const StampInput = z.object({ requestId: z.string().uuid(), reviewSetSha256: Hash,
  outcome: z.enum(['approved','reviewed_empty']) }).strict();
const ResolutionInput = z.object({ requestId: z.string().uuid(), reviewSetSha256: Hash, issueSha256: Hash,
  action: z.enum(['use_suggestion','keep_extracted','edit_value']), candidateId:z.string().uuid().optional(), value: z.unknown().optional(),
  reason: z.string().trim().min(1).max(4000) }).strict();
function fail(code: string, message: string): never { throw new EvidenceReviewError(409, code, message); }
function issueId(value: unknown): string {
  const h = evidenceHash(value); return `${h.slice(0,8)}-${h.slice(8,12)}-4${h.slice(13,16)}-a${h.slice(17,20)}-${h.slice(20,32)}`;
}
function candidateIssue(candidate: Row): Row {
  return {id:candidate.id,kind:'candidate',candidateId:candidate.id,pageId:candidate.source_page_id,
    currentValue:candidate.raw_payload,suggestedValue:candidate.proposed_decision_json?.editedPayload,
    evidence:candidate.source_citations,rationale:candidate.proposed_decision_json?.rationale??'Review this source-bound fact',
    revision:evidenceHash({raw:candidate.raw_payload,proposal:candidate.proposed_decision_json,citations:candidate.source_citations})};
}
export async function documentSource(client: EvidenceClient, id: string): Promise<Row> {
  const row = (await client.query(`SELECT d.*,v.workspace_document_id,v.cleanup_receipt_id
    FROM source_documents d LEFT JOIN LATERAL (SELECT * FROM source_versions v WHERE v.source_document_id=d.id
      ORDER BY (v.workspace_document_id=$1) DESC,v.created_at DESC,v.id DESC LIMIT 1) v ON true
    WHERE d.id=$1 OR d.id=(SELECT source_document_id FROM web_snapshots sn WHERE web_source_id=$1
      AND source_document_id IS NOT NULL AND ${availableWebSnapshotSql("sn")}
      ORDER BY captured_at DESC,id DESC LIMIT 1) OR d.id=(SELECT source_document_id FROM source_versions version WHERE workspace_document_id=$1
      AND NOT EXISTS(SELECT 1 FROM source_snapshot_maintenance_discards discarded
        WHERE discarded.source_document_id=version.source_document_id)
      ORDER BY created_at DESC,id DESC LIMIT 1) ORDER BY v.created_at DESC NULLS LAST LIMIT 1`, [id])).rows[0];
  if (!row) throw new EvidenceReviewError(404, 'document_not_found', 'Document not found');
  return row;
}
export async function loadReviewWorkspace(client: EvidenceClient, id: string) {
  const source = await documentSource(client, id);
  const documentId = String(source.id);
  const currentSourceDocumentId=source.workspace_document_id?(await client.query(`SELECT source_document_id FROM source_versions
    WHERE workspace_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`,[source.workspace_document_id])).rows[0]?.source_document_id??documentId:documentId;
  const runs = (await client.query('SELECT * FROM ingestion_runs WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC', [documentId])).rows as Row[];
  const run = runs.find(r => r.status === 'completed') ?? runs[0] ?? null;
  const runId = run?.id ?? null;
  const candidates = (await client.query(`SELECT c.*,p.id AS proposal_id,p.status AS proposal_status,p.proposed_decision_json,
      p.final_decision_id,p.applied_decision,m.cluster_id FROM candidate_entities c
    LEFT JOIN LATERAL(SELECT * FROM codex_candidate_decision_proposals p WHERE p.candidate_entity_id=c.id ORDER BY p.created_at DESC,p.id DESC LIMIT 1) p ON true
    LEFT JOIN current_reconciliation_memberships m ON m.candidate_id=c.id
    WHERE c.ingestion_run_id=$1 ORDER BY c.id`, [runId])).rows as Row[];
  const pages = (await client.query(`SELECT p.id,p.page_number AS "pageNumber",p.width,p.height,
      p.image_storage_path AS "imageStoragePath",
      wsp.page_key AS "pageKey",wsp.source_url AS "sourceUrl",COALESCE(a.payload->>'textContent',p.text_content) AS text,
      COALESCE(a.payload->'artifact',p.artifact) AS artifact,COALESCE(a.extractor_version,
        (SELECT deterministic_parser_version FROM llm_runtime_reviews WHERE source_page_id=p.id ORDER BY created_at DESC LIMIT 1),'legacy') AS "extractionVersion"
    FROM source_pages p LEFT JOIN web_snapshot_pages wsp ON wsp.id=p.web_snapshot_page_id
      LEFT JOIN LATERAL(SELECT payload,extractor_version FROM extraction_artifacts
      WHERE source_page_id=p.id AND artifact_type='ocr_adjudicated_page_v1' ORDER BY created_at DESC,id DESC LIMIT 1) a ON true
    WHERE p.ingestion_run_id=$1 ORDER BY p.page_number,p.id`, [runId])).rows as Row[];
  const coverageIssues=webRouteTableCoverageIssues(
    pages.map(page=>({id:String(page.id),artifact:page.artifact})),
    candidates.map(candidate=>({id:String(candidate.id),source_page_id:String(candidate.source_page_id),
      entity_type:String(candidate.entity_type),display_name:candidate.display_name,
      raw_payload:candidate.raw_payload,normalized_payload:candidate.normalized_payload,
      source_citations:candidate.source_citations}))
  );
  const cleanup = (await client.query('SELECT * FROM source_cleanup_receipts WHERE id=$1', [source.cleanup_receipt_id])).rows[0] as Row | undefined;
  const generation = source.workspace_document_id ? (await client.query(`SELECT g.*,
      CASE WHEN EXISTS(SELECT 1 FROM quality_attempts active WHERE active.generation_id=g.id AND active.state='testing')
        THEN 'testing_ocr_improvement' WHEN g.state='finalizing' THEN 'finalizing_source' ELSE g.state END AS "preparationStage",
      COALESCE((SELECT jsonb_agg(jsonb_build_object('phase',c.phase,'passed',c.passed,'sourceSha256',c.source_sha256,'evidence',c.evidence)
        ORDER BY c.phase) FROM source_finalization_checkpoints c WHERE c.generation_id=g.id),'[]'::jsonb) AS checkpoints,
      COALESCE((SELECT jsonb_agg(jsonb_build_object('ordinal',a.ordinal,'state',a.state,'regionId',a.region_id,
        'fingerprint',a.effective_fingerprint) ORDER BY a.created_at,a.id) FROM quality_attempts a WHERE a.generation_id=g.id),'[]'::jsonb) AS attempts,
      COALESCE((SELECT jsonb_agg(jsonb_build_object('sha256',r.receipt_sha256,'state',r.state,'ocrStackSha256',r.ocr_stack_sha256)
        ORDER BY r.created_at,r.id) FROM ocr_improvement_receipts r WHERE r.generation_id=g.id),'[]'::jsonb) AS "improvementReceipts",
      COALESCE((SELECT jsonb_agg(jsonb_build_object('id',e.id,'kind',e.expectation_kind,'state',e.verification_state,
        'cropSha256',e.crop_sha256,'expected',e.expected) ORDER BY e.created_at,e.id) FROM verified_extraction_expectations e
        WHERE e.generation_id=g.id),'[]'::jsonb) AS expectations
    FROM processing_generations g WHERE g.workspace_document_id=$1 ORDER BY g.ordinal DESC LIMIT 1`,
    [source.workspace_document_id])).rows[0] as Row | undefined : undefined;
  const captures = (await client.query(`SELECT id,filename,input_sha256,origin,state,deletion_state,deletion_receipt,created_at
    FROM source_captures WHERE source_document_id=$1 ORDER BY created_at,id`, [documentId])).rows;
  const subjectRows = (await client.query(`SELECT s.id FROM review_subjects s JOIN LATERAL
    (SELECT * FROM review_subject_revisions WHERE subject_id=s.id ORDER BY revision DESC LIMIT 1) r ON true
    WHERE $1::uuid=ANY(r.source_document_ids) ORDER BY s.id LIMIT 1001`, [documentId])).rows;
  if (subjectRows.length > 1000) fail('document_review_limit', 'Document exceeds 1000 review subjects');
  const subjects = [];
  for (const row of subjectRows) {
    const subject=await loadSubject(client,String(row.id));
    const validation=await validateSubjectPayload(client,subject);
    const citations=(await client.query('SELECT citation_json FROM evidence_citations WHERE id=ANY($1::text[]) ORDER BY id',[subject.citationIds])).rows.map(r=>r.citation_json);
    subjects.push({...subject,citations,reviewIssues:validation.stampIssues});
  }
  const findings = (await client.query(`SELECT f.*,r.source_page_id FROM llm_runtime_review_findings f
    JOIN llm_runtime_reviews r ON r.id=f.review_id WHERE r.ingestion_run_id=$1 AND f.status='pending'
    AND r.id=(SELECT latest.id FROM llm_runtime_reviews latest WHERE latest.ingestion_run_id=r.ingestion_run_id
      AND latest.source_page_id=r.source_page_id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
    ORDER BY f.id`, [runId])).rows as Row[];
  const candidateForPayload = findings.length
    ? indexCandidatePayloads(candidates as (Row & { id: string; raw_payload: unknown })[])
    : () => undefined;
  const issues: Row[] = findings.map(f => ({ id: f.id, kind: 'finding', pageId: f.source_page_id,
    candidateId: candidateForPayload(f.current_value_json), findingType:f.finding_type, currentValue: f.current_value_json, suggestedValue: f.suggested_value_json, evidence: f.citation_json,
    citedText: f.evidence_text, rationale: f.reason, revision: evidenceHash(f) }));
  for (const candidate of candidates) {
    if (!candidate.proposal_id || candidate.proposed_decision_json?.decision === 'needs_more_context' || !candidate.source_citations?.length) {
      issues.push({...candidateIssue(candidate),rationale:!candidate.source_citations?.length?'Missing source provenance':candidate.proposed_decision_json?.rationale??'Automated review has not supplied a decision'});
    }
  }
  for (const item of (cleanup?.validation?.issues ?? [])) issues.push({ id: issueId([cleanup!.id,item]), kind: 'cleanup',
    pageId: pages.find(p => p.pageNumber === item.page)?.id, evidence: item.boundingBox, rationale: item.code,
    currentValue: null, citedText:item.sourceText??null, revision: evidenceHash([cleanup!.id,item]) });
  const resolutions = (await client.query(`SELECT DISTINCT ON(issue_id) * FROM document_issue_resolutions
    WHERE source_document_id=$1 AND ingestion_run_id=$2 ORDER BY issue_id,created_at DESC,id DESC`, [documentId,runId])).rows as Row[];
  for(const candidate of candidates) {
    const issue=candidateIssue(candidate);
    candidate.reviewRevision=issue.revision;
    const resolution=resolutions.find(r=>r.issue_id===candidate.id&&r.issue_sha256===issue.revision);
    if(resolution&&!issues.some(i=>i.id===candidate.id))issues.push(issue);
    candidate.effectivePayload=resolution&&resolution.action!=='keep_extracted'?resolution.value_json:
      candidate.proposed_decision_json?.decision==='edited'?candidate.proposed_decision_json.editedPayload:candidate.raw_payload;
  }
  for (const issue of issues) {
    issue.resolution = resolutions.find(r => r.issue_id === issue.id && r.issue_sha256 === issue.revision) ?? null;
    issue.candidateId ??= issue.resolution?.issue_snapshot?.candidateId;
  }
  for(const candidate of candidates) {
    const resolved=issues.filter(i=>i.candidateId===candidate.id&&i.resolution).sort((a,b)=>new Date(b.resolution.created_at).getTime()-new Date(a.resolution.created_at).getTime())[0]?.resolution;
    if(resolved&&resolved.action!=='keep_extracted')candidate.effectivePayload=resolved.value_json;
  }
  const mappings = (await client.query(`SELECT * FROM document_mapping_revisions WHERE source_document_id=$1 AND ingestion_run_id=$2
    ORDER BY revision DESC LIMIT 1`, [documentId,runId])).rows[0] as Row | undefined;
  const pending = (await client.query('SELECT rockingest_document_prerequisites($1) AS value',[runId])).rows[0]!.value as Row;
  const webSnapshot = source.source_kind === 'web_snapshot'
    ? (await client.query(`SELECT status FROM web_snapshots WHERE source_document_id=$1
        ORDER BY captured_at DESC,id DESC LIMIT 1`, [documentId])).rows[0] as Row | undefined
    : undefined;
  const processing = !run || run.status !== 'completed' || runs.some(r => ['queued','processing'].includes(r.status)) || pending.ocr > 0 || pending.review > 0 || !pending.adjudicated;
  const blockers: string[] = [];
  if(currentSourceDocumentId!==documentId)blockers.push('A cleaned successor is current; review its source version');
  if(generation && (generation.preparationStage==='testing_ocr_improvement' || !['final','needs_review'].includes(generation.state))) blockers.push(
    generation.preparationStage==='testing_ocr_improvement'?'Testing OCR improvement':'Finalizing source');
  if(generation?.final_source_document_id && generation.final_source_document_id!==documentId)
    blockers.push('The finalized generation points to a different source version');
  if (runs[0]?.status === 'failed') blockers.push('Latest processing attempt failed; retry or inspect the run');
  if (source.metadata?.originalDeletedAt) blockers.push('Source bytes unavailable');
  if (source.source_kind === 'web_snapshot' && webSnapshot?.status !== 'completed')
    blockers.push(`Web capture is ${webSnapshot?.status ?? 'missing'}; finish the full source snapshot`);
  if (processing) blockers.push(pending.ocr > 0 ? 'Waiting for prerequisite OCR' : 'Processing and automated review must finish');
  if (pending.reviewFailed > 0 && !processing) {
    const runtimeJobs=await sourceRuntimeJobs(client,pages.map(page=>String(page.id)));
    const failure=reviewFailureMessage(Number(pending.reviewFailed),
      runtimeJobs.filter(job=>job.automaticRetryPending).length);
    if(failure)blockers.push(failure);
  }
  if (coverageIssues.length) blockers.push(`${coverageIssues.length} web route table row(s) are missing, duplicated, or misnamed in parser output`);
  if (issues.some(i => !i.resolution)) blockers.push('Resolve open issues');
  if (subjects.some(s => s.stale)) blockers.push('Review changed subject dependencies');
  if (subjects.some(s => s.reviewIssues.length)) blockers.push('Resolve contextual evidence issues');
  const members = candidates.filter(c => !c.cluster_id).map(c => ({ kind:'candidate',id:c.id,proposalId:c.proposal_id,
    publishable:issues.some(i=>i.candidateId===c.id&&i.resolution) || ['approved','edited'].includes(c.proposed_decision_json?.decision) }))
    .concat(subjects.filter(s => s.subjectKind !== 'candidate').map(s => ({kind:'subject',id:s.subjectId,proposalId:null,publishable:!['topo_asset','legend','candidate'].includes(s.subjectKind)&&!s.publicationIssues.length})));
  // Root places have a complete default mapping. Every other mapping is an
  // explicit, revision-bound review choice, including dependency identities.
  const effectiveMappings: Row[] = [...(mappings?.mappings ?? [])];
  for (const member of members.filter(m=>m.publishable)) {
    const candidate=candidates.find(c=>c.id===member.id);
    const subject=subjects.find(s=>s.subjectId===member.id);
    let mapping=effectiveMappings.find(m=>m.kind===member.kind&&m.id===member.id);
    if (!mapping && candidate?.entity_type==='area') {
      mapping={kind:'candidate',id:member.id,request:{selection:{visibility:'MEMBERS'}}};
      effectiveMappings.push(mapping);
    }
    if (!mapping && subject?.subjectKind==='reconciliation' && subject.payload.entityType==='area') {
      mapping={kind:'subject',id:member.id,request:{expectedRevision:subject.revision,schemaVersion:2,selection:{visibility:'MEMBERS',references:[]}}};
      effectiveMappings.push(mapping);
    }
    if (!mapping) { blockers.push(`Review the RockDB mapping for ${candidate?.display_name??subject?.subjectKind??member.id}`);continue; }
    const selection=mapping.request.selection;
    if (candidate) {
      if (!['area','crag','sector','boulder_problem'].includes(candidate.entity_type)) blockers.push(`Prepare contextual publication for ${candidate.display_name??candidate.entity_type}`);
      else if (['crag','sector'].includes(candidate.entity_type)&&!selection.parentCatalogEntityId) blockers.push(`Choose a RockDB parent for ${candidate.display_name}`);
      else if (candidate.entity_type==='boulder_problem'&&!selection.boulderCatalogEntityId) blockers.push(`Choose a RockDB boulder for ${candidate.display_name}`);
    }
    if (subject) {
      if (mapping.request.expectedRevision!==subject.revision) blockers.push('Update mappings for the current subject revision');
      const type=String(subject.payload.entityType),kind=subject.subjectKind;
      const required=kind!=='reconciliation'?'place':['crag','sector','wall','boulder'].includes(type)?'parent':type==='boulder_problem'?'boulder':type==='pitch'?'route':['sport_route','multipitch_route'].includes(type)?'place':null;
      if(required&&!selection[required])blockers.push(`Choose the RockDB ${required} for ${kind}`);
      if(['topo_mapping','access_map','place_observation'].includes(kind)&&!selection.name?.trim())blockers.push(`Name the ${kind.replaceAll('_',' ')} publication`);
      for(const dependency of subject.dependencies) {
        const target=subjects.find(s=>s.subjectId===dependency.subjectId);
        if(target?.subjectKind==='reconciliation' && !selection.references?.some((r:Row)=>r.subjectId===dependency.subjectId&&r.subjectRevision===dependency.revision&&r.stampId===dependency.stampId))blockers.push('Map the exact reviewed subject dependencies');
      }
    }
  }
  const reviewEpoch = String((await client.query('SELECT epoch FROM document_review_epochs WHERE source_document_id=$1',[documentId])).rows[0]?.epoch??0);
  const bound = { reviewEpoch,currentSourceDocumentId,source: { id:documentId,sha256:source.sha256,cleanupReceiptId:cleanup?.id ?? null,recipeVersion:cleanup?.recipe_version ?? null },
    generation:generation?{id:generation.id,ordinal:generation.ordinal,state:generation.state,preparationStage:generation.preparationStage,finalSourceDocumentId:generation.final_source_document_id,
      ocrStackSha256:generation.ocr_stack_sha256,checkpoints:generation.checkpoints,attempts:generation.attempts,
      improvementReceipts:generation.improvementReceipts,expectations:generation.expectations}:null,
    run, webSnapshotStatus:webSnapshot?.status??null, candidates, subjects, issues, coverageIssues, resolutions,
    mappings:{revision:mappings?.revision??0,values:effectiveMappings}, pending };
  const priorCorrections = (await client.query(`SELECT r.*,d.original_filename FROM document_issue_resolutions r JOIN source_documents d ON d.id=r.source_document_id
    WHERE (r.source_document_id=$1 OR r.source_document_id IN(SELECT source_document_id FROM source_versions WHERE workspace_document_id=$2))
    AND r.ingestion_run_id IS DISTINCT FROM $3 ORDER BY r.created_at DESC LIMIT 200`,[documentId,source.workspace_document_id??null,runId])).rows;
  const reviewSetSha256 = jsonNormalizedEvidenceHash(bound);
  const stamp = (await client.query(`SELECT * FROM document_final_stamps WHERE source_document_id=$1 AND ingestion_run_id=$2
    AND approved_set_sha256=$3 ORDER BY created_at DESC LIMIT 1`, [documentId,runId,reviewSetSha256])).rows[0] ?? null;
  const submission=stamp?(await client.query(`SELECT b.id,jsonb_array_length(b.sealed_members) AS total,
    (SELECT count(DISTINCT(member_kind,member_id))::int FROM submission_batch_attempts a WHERE a.batch_id=b.id AND a.state='succeeded') AS submitted
    FROM submission_batches b WHERE b.document_stamp_id=$1`,[stamp.id])).rows[0]??null:null;
  return { documentId,currentSourceDocumentId,workspaceDocumentId:source.workspace_document_id ?? documentId,filename:source.original_filename,mediaType:source.media_type,
    sourceSha256:source.sha256,cleanup:cleanup ?? null,generation:generation??null,captures,run,runs,pages,candidates,subjects,issues,coverageIssues,mappings:effectiveMappings,
    mappingRevision:mappings?.revision ?? 0,reviewEpoch,resolutions,priorCorrections,members,reviewSetSha256,bound,stamp,submission,
    readiness:{ready:blockers.length===0,processing,blockers,publishableCount:members.filter(m=>m.publishable).length} };
}

export async function lockDocument(client: EvidenceClient, id: string) {
  const source = await documentSource(client,id);
  // New runs and source versions wait on their immutable parent. Every review
  // mutation also advances this document's epoch in its own transaction, so
  // holding the epoch fences its commit without granting writes to OCR jobs.
  if(source.workspace_document_id)await client.query('SELECT id FROM workspace_documents WHERE id=$1 FOR UPDATE',[source.workspace_document_id]);
  await client.query('SELECT id FROM source_documents WHERE id=$1 FOR UPDATE',[source.id]);
  await client.query('SELECT epoch FROM document_review_epochs WHERE source_document_id=$1 FOR UPDATE',[source.id]);
}

export async function resolveDocumentIssue(actor: WorkspaceActor, id: string, target: string, raw: unknown) {
  const input = ResolutionInput.parse(raw);
  return evidenceOperation(pool,actor,`document.resolve:${id}:${target}`,input,async client => {
    await lockDocument(client,id);
    const workspace = await loadReviewWorkspace(client,id);
    if (workspace.reviewSetSha256 !== input.reviewSetSha256) fail('stale_review_set','Document changed; reload the evidence');
    const candidate = workspace.candidates.find(c=>c.id===target);
    const issue = workspace.issues.find(i=>i.id===target) ?? (candidate?candidateIssue(candidate):undefined);
    if (!issue || issue.revision !== input.issueSha256) fail('stale_issue','Issue changed; reload the evidence');
    if(input.candidateId) {
      const selected=workspace.candidates.find(c=>c.id===input.candidateId);
      if(!selected || (issue.candidateId&&issue.candidateId!==selected.id))fail('invalid_correction_target','Choose a current fact for this issue');
      issue.candidateId=selected.id;
    }
    if(issue.kind==='finding'&&issue.findingType!=='missing_candidate'&&!issue.candidateId&&input.action!=='keep_extracted')
      fail('correction_target_required','Select the extracted fact to correct');
    const value = input.action==='keep_extracted' ? issue.currentValue : input.action==='use_suggestion' ? issue.suggestedValue : input.value;
    if (input.action!=='keep_extracted' && value===undefined) fail('resolution_value_required','A correction must provide a value');
    if ((issue.candidateId || issue.kind==='finding') && input.action!=='keep_extracted') {
      const parsed=CandidatePayloadSchema.parse(value);
      const targetCandidate=workspace.candidates.find(c=>c.id===issue.candidateId);
      if(targetCandidate&&parsed.entityType!==targetCandidate.entity_type)fail('correction_type_mismatch','Keep the extracted fact type when correcting it');
      const verify=(item:unknown):void=>{
        if(!item||typeof item!=='object')return;
        const record=item as Row;
        if(record.citation&&(record.citation.sourceDocumentId!==workspace.documentId ||
          (record.citation.sourcePageId&&!workspace.pages.some(p=>p.id===record.citation.sourcePageId))))
          fail('correction_provenance_mismatch','Correction citations must locate the current source extraction');
        Object.entries(record).filter(([key])=>key!=='citation').forEach(([,v])=>verify(v));
      };
      verify(parsed);
    }
    if (issue.kind==='finding' && !issue.candidateId && input.action!=='keep_extracted') {
      const payload=CandidatePayloadSchema.parse(value),candidateId=randomUUID();
      const citations: unknown[]=[];
      const visit=(item:unknown):void=>{if(!item||typeof item!=='object')return;const record=item as Row;
        if(record.citation)citations.push(record.citation);Object.entries(record).filter(([key])=>key!=='citation').forEach(([,v])=>visit(v));};
      visit(payload);
      if(!citations.length)fail('correction_provenance_required','A corrected fact needs its source citation');
      const name=(payload as Row).name?.value??(payload as Row).note?.value??payload.entityType;
      await client.query(`INSERT INTO candidate_entities(id,source_document_id,source_page_id,ingestion_run_id,
        entity_type,display_name,raw_payload,normalized_payload,source_citations) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9::jsonb)`,
        [candidateId,workspace.documentId,issue.pageId,workspace.run!.id,payload.entityType,String(name).slice(0,240),JSON.stringify(payload),
        JSON.stringify({extractionSource:'human_correction',resolutionRequestId:input.requestId,findingId:issue.id}),JSON.stringify(citations)]);
      const proposal=CodexCandidateDecisionSchema.parse({candidateId,decision:'approved',rationale:input.reason,checkedCitations:true,requiresHuman:true});
      await client.query(`INSERT INTO codex_candidate_decision_proposals(candidate_entity_id,status,requested_decision,applied_decision,proposed_decision_json,
        rationale,checked_citations,requires_human) VALUES($1,'proposed','approved','approved',$2::jsonb,$3,true,true)`,[candidateId,JSON.stringify(proposal),input.reason]);
      await client.query("UPDATE llm_runtime_review_findings SET status='accepted',created_candidate_id=$2,accepted_at=now(),updated_at=now() WHERE id=$1",[issue.id,candidateId]);
    }
    const result = await client.query(`INSERT INTO document_issue_resolutions(source_document_id,ingestion_run_id,issue_id,issue_sha256,
      request_id,action,value_json,reason,reviewer_user_id,issue_snapshot) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10::jsonb) RETURNING id`,
    [workspace.documentId,workspace.run!.id,target,issue.revision,input.requestId,input.action,JSON.stringify(value ?? null),input.reason,actor.topomareUserId,JSON.stringify(issue)]);
    return result.rows[0];
  });
}

export async function stampDocument(actor: WorkspaceActor, id: string, raw: unknown) {
  const input = StampInput.parse(raw);
  return evidenceOperation(pool,actor,`document.stamp:${id}`,input,async client => {
    await lockDocument(client,id);
    const workspace = await loadReviewWorkspace(client,id);
    if (workspace.reviewSetSha256!==input.reviewSetSha256) fail('stale_review_set','Source, extraction or review changed; reload before approval');
    if (!workspace.readiness.ready) fail('document_not_ready',workspace.readiness.blockers.join('; '));
    const members: Row[] = [];
    for (const candidate of workspace.candidates.filter(c=>!c.cluster_id)) {
      let proposalId = String(candidate.proposal_id);
      const resolution = workspace.issues.filter(i=>i.candidateId===candidate.id&&i.resolution).sort((a,b)=>new Date(b.resolution.created_at).getTime()-new Date(a.resolution.created_at).getTime())[0]?.resolution;
      if (!candidate.proposal_id && !resolution) fail('candidate_review_missing','Resolve the candidate issue before approval');
      if (resolution) {
        // Human corrections create a successor proposal; historical automated
        // proposals and previously stamped decisions remain unchanged.
        proposalId = randomUUID();
        const decision = CodexCandidateDecisionSchema.parse({riskClass:'medium',...candidate.proposed_decision_json,candidateId:candidate.id,
          decision:resolution.action==='keep_extracted'?'approved':'edited',checkedCitations:true,requiresHuman:true,
          rationale:resolution.reason,...(resolution.action!=='keep_extracted'?{editedPayload:resolution.value_json}:{})});
        await client.query(`INSERT INTO codex_candidate_decision_proposals(id,candidate_entity_id,status,requested_decision,applied_decision,
          proposed_decision_json,edited_payload,rationale,checked_citations,risk_class,requires_human,safety_report_json)
          VALUES($1,$2,'proposed',$3,$3,$4::jsonb,$5::jsonb,$6,true,$7,true,'{}')`,
        [proposalId,candidate.id,decision.decision,JSON.stringify(decision),JSON.stringify(decision.editedPayload??null),decision.rationale,decision.riskClass]);
      }
      if (candidate.proposal_status!=='applied' || resolution) {
        const result = await finalizeCodexCandidateDecisionProposalInTransaction({client,proposalId,allowPreviouslyReviewed:true,body:{action:'approve',reviewerName:actor.displayName,topomareUserId:actor.topomareUserId}});
        if ((result.result as Row)?.status!=='applied') fail('member_stamp_failed','A candidate could not be approved; no document members were stamped');
      }
      members.push({kind:'candidate',id:candidate.id,stampId:proposalId,publishable:resolution?true:['approved','edited'].includes(candidate.proposed_decision_json?.decision)});
    }
    for (const subject of workspace.subjects.filter(s=>s.subjectKind!=='candidate')) {
      const stamped = subject.stamp?.decision==='approve'&&subject.stamp.dependencySha256===subject.dependencySha256&&subject.stamp.revision===subject.revision
        ?subject:await stampSubjectInTransaction(client,actor,subject.subjectId,{expectedRevision:subject.revision,
        expectedDependencySha256:subject.dependencySha256,decision:'approve',reason:'Document Final Stamp',citationIds:subject.citationIds,safetyAcknowledged:false});
      members.push({kind:'subject',id:subject.subjectId,stampId:stamped.stamp!.id,publishable:!['topo_asset','legend','candidate'].includes(subject.subjectKind)&&!subject.publicationIssues.length});
    }
    if ((input.outcome==='reviewed_empty') !== !members.some(m=>m.publishable)) fail('review_outcome_mismatch','Select the outcome matching the reviewed facts');
    const approved = await loadReviewWorkspace(client,id);
    const stampId = randomUUID();
    await client.query(`INSERT INTO document_final_stamps(id,workspace_document_id,source_document_id,ingestion_run_id,
      review_set_sha256,approved_set_sha256,review_set,outcome,reviewer_user_id,request_id,approved_review_epoch) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10,$11)`,
    [stampId,workspace.workspaceDocumentId===workspace.documentId?null:workspace.workspaceDocumentId,workspace.documentId,workspace.run!.id,
      input.reviewSetSha256,approved.reviewSetSha256,JSON.stringify(approved.bound),input.outcome,actor.topomareUserId,input.requestId,approved.reviewEpoch]);
    for (const member of members) await client.query(`INSERT INTO document_final_stamp_members(document_stamp_id,member_kind,member_id,member_stamp_id,publishable)
      VALUES($1,$2,$3,$4,$5)`,[stampId,member.kind,member.id,member.stampId,member.publishable]);
    return {id:stampId,outcome:input.outcome,members};
  });
}
