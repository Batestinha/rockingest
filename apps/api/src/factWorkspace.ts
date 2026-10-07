import {FactWorkspaceSchema,PagePresentationSchema,type FactWorkspace,type SourceFactSubject as ReviewSubject,type ReviewFact,FactDecisionInputSchema} from '@topomare/rockingest-core';
import {evidenceHash,evidenceDate,EvidenceReviewError,type EvidenceClient} from './evidenceReviewStore.js';
import {availableWebSnapshotSql} from './webSnapshotDisposition.js';
import {storageSha256} from './topoRecordStore.js';
import {citationLocations,presentWorkspace,textHeight} from './factPresentation.js';
import {enqueueFactFeedback,resolveFeedback} from './factFeedback.js';
import {factActivity,factActivityState} from './factActivity.js';
import {webSourceContext} from './webSourceContextStore.js';
import {WEB_REVIEW_RECIPE} from './webSourceContext.js';
import {projectWebFacts,type RawFactSubject} from './webFactProjection.js';
import type {TopoModelPass} from './topoSourceVerifier.js';
import {enumerateTopoUnits} from './topoRecords.js';

type Row=Record<string,any>;
type Approval={id:string;actorUserId:string;documentId:string;factSha256:string;evidenceSha256:string;kind:'fact_decision'|'topo_export'};
export type BoundFact=ReviewFact&{approval:Approval|null};
type BoundSubject=Omit<ReviewSubject,'facts'>&{facts:BoundFact[]};
export type BoundWorkspace=Omit<FactWorkspace,'subjects'>&{subjects:BoundSubject[];sourceSha256:string|null;factOrigins?:Record<string,{jobId:string;unitKey:string}>};
type LegacyTopoApproval={record:Row;id:string;actor:string};
const record=(value:unknown):Row=>value&&typeof value==='object'&&!Array.isArray(value)?value as Row:{};
const list=(value:unknown):Row[]=>Array.isArray(value)?value.filter(item=>item&&typeof item==='object') as Row[]:[];
const unwrap=(value:unknown):unknown=>value&&typeof value==='object'&&!Array.isArray(value)&&'value' in value?record(value).value:value;
const text=(value:unknown)=>typeof unwrap(value)==='string'?String(unwrap(value)):'';
const internalFields=new Set(['entityType','selectedValues','sourceColumns','tableContext','confidence','raw','citations',
  'sourceNameState','sourceBlankNameVerified','sourceLabelVerified','normalization','gradeState','nameState',
  'firstAscentState','descriptionState','labelState','sourcePageId','sourceUnitKey','extractionVersion','sourceContextText']);
const webInternalFields=new Set(['parentAreaRecordKey','parentSectorRecordKey','temporalScope','subsectorName','webIdentityFamilyKey','webReviewGroupKey']);

export async function factSource(client:EvidenceClient,id:string){
  const web=(await client.query(`SELECT id,display_name,start_url,next_check_at,monitoring_status,
    (SELECT status FROM web_snapshots s WHERE s.web_source_id=w.id AND s.source_document_id IS NOT NULL
      AND ${availableWebSnapshotSql('s')} ORDER BY captured_at DESC,id DESC LIMIT 1) AS capture_status,
    (SELECT source_document_id FROM web_snapshots s WHERE s.web_source_id=w.id AND s.source_document_id IS NOT NULL
      AND ${availableWebSnapshotSql('s')} ORDER BY captured_at DESC,id DESC LIMIT 1) AS document_id,
    (SELECT status FROM web_source_checks c WHERE c.web_source_id=w.id ORDER BY created_at DESC,id DESC LIMIT 1) AS check_status
    FROM web_sources w WHERE id=$1`,[id])).rows[0] as Row|undefined;
  if(web)return {sourceId:id,kind:'web' as const,documentId:web.document_id as string|null,name:String(web.display_name),
    url:String(web.start_url),nextCheck:web.next_check_at,paused:web.monitoring_status==='paused',
    capturing:web.capture_status==='partial'||['queued','processing','failed'].includes(String(web.check_status))};
  const file=(await client.query(`SELECT d.id,d.original_filename,c.id AS capture_id,l.display_name
    FROM source_documents d LEFT JOIN source_captures c ON c.source_document_id=d.id
    LEFT JOIN source_labels l ON l.source_id=d.id OR l.source_id=c.id
    WHERE d.id=$1 OR c.id=$1 ORDER BY c.created_at LIMIT 1`,[id])).rows[0] as Row|undefined;
  if(file)return {sourceId:id,kind:'file' as const,documentId:String(file.id),name:String(file.display_name??file.original_filename),
    url:null,nextCheck:null,paused:false,capturing:false};
  const pending=(await client.query(`SELECT c.filename,l.display_name FROM source_captures c
    LEFT JOIN source_labels l ON l.source_id=c.id WHERE c.id=$1`,[id])).rows[0] as Row|undefined;
  if(pending)return {sourceId:id,kind:'file' as const,documentId:null,name:String(pending.display_name??pending.filename),url:null,nextCheck:null,paused:false,capturing:true};
  throw new EvidenceReviewError(404,'source_not_found','Source does not exist.');
}

/** Stable source-local identity. Repeated ambiguous anchors remain separate. */
export function subjectAnchor(input:{kind:string;fields:Row;citation:Row;page:Row;fallback:string}):string{
  const printed=unwrap(input.fields.sourceLabel??input.fields.label);
  const label=typeof printed==='number'?String(printed):text(printed);
  const locator=record(input.citation.sourceLocator??input.citation.locator);
  const name=text(input.fields.name);
  const context=[text(input.fields.areaName),text(input.fields.cragName),text(input.fields.sectorName),text(input.fields.wallName)];
  return evidenceHash({kind:input.kind,origin:input.page.source_url??input.page.page_number,
    context,identity:label?{label}:name?{name}:{table:locator.tableKey??null,row:locator.rowIndex??null,fallback:input.fallback}});
}

export function factBinding(subjectKey:string,field:string,value:unknown,citation:unknown,uncertain:boolean){
  return evidenceHash({subjectKey,field,value,citation,uncertain});
}
export function matchingTopoApproval(revision:Row,item:Row):LegacyTopoApproval|null{
  const current=typeof revision.approval_id==='string';
  const id=current?revision.approval_id:revision.prior_approval_id;
  const actor=current?revision.reviewer_user_id:revision.prior_reviewer_user_id;
  const artifact=current?revision.approved_artifact:revision.prior_approved_artifact;
  const approved=list(record(artifact).records).find(old=>old.key===item.key);
  return approved&&typeof id==='string'&&typeof actor==='string'?{record:approved,id,actor}:null;
}
export function sourceReviewState(readyFacts:number,processing:boolean):FactWorkspace['status']{
  return readyFacts>0?'ready_for_review':processing?'processing':'approved';
}

export async function boundFactWorkspace(client:EvidenceClient,sourceId:string,requestedDocumentId?:string,
  options:{includeRemoved?:boolean}={}):Promise<BoundWorkspace>{
  const source=await factSource(client,sourceId);
  const versions=source.kind==='web'?(await client.query(`SELECT s.source_document_id AS "documentId",s.captured_at AS "capturedAt",
    (SELECT count(*)::int FROM fact_decisions d WHERE d.source_document_id=s.source_document_id AND d.decision='approved') AS "approvedFacts"
      FROM web_snapshots s WHERE s.web_source_id=$1 AND s.source_document_id IS NOT NULL AND ${availableWebSnapshotSql('s')}
    ORDER BY s.captured_at DESC,s.id DESC`,[sourceId])).rows as Row[]:[];
  if(requestedDocumentId&&requestedDocumentId!==source.documentId&&!versions.some(version=>version.documentId===requestedDocumentId))
    throw new EvidenceReviewError(404,'source_version_not_found','This version belongs to a different source.');
  const documentId=requestedDocumentId??source.documentId;
  const versionIndex=versions.findIndex(version=>version.documentId===documentId);
  const empty:BoundWorkspace={sourceId,documentId,runId:null,sourceSha256:null,displayName:source.name,status:'processing',
    activity:'Capturing and preparing the source',processing:true,pendingFacts:0,nextCheckAt:source.nextCheck?evidenceDate(source.nextCheck):null,
    subjects:[],pages:[],versions:[],deliveries:[]};
  if(!documentId)return empty;
  const document=(await client.query('SELECT id,sha256 FROM source_documents WHERE id=$1',[documentId])).rows[0] as Row;
  const run=(await client.query(`SELECT r.*,c.state AS cycle_state FROM ingestion_runs r LEFT JOIN source_cycles c ON c.id=r.id
    WHERE r.source_document_id=$1 ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[documentId])).rows[0] as Row|undefined;
  if(!run)return {...empty,sourceSha256:document.sha256};
  const pages=(await client.query(`SELECT p.*,(SELECT a.payload->'locations' FROM extraction_artifacts a
      WHERE a.source_page_id=p.id AND a.ingestion_run_id=p.ingestion_run_id AND a.artifact_type='captured-html-print-locations-v1'
        AND a.payload->>'imageSha256'=p.artifact->'webSnapshot'->'visualEvidence'->>'sha256'
        AND a.payload->>'normalizedHtmlSha256'=p.artifact->'webSnapshot'->'normalizedHtml'->>'sha256'
      ORDER BY a.created_at DESC,a.id DESC LIMIT 1) AS visual_locations,
    (SELECT a.payload->'presentation' FROM source_page_presentation_jobs j JOIN extraction_artifacts a ON a.id=j.artifact_id
      WHERE j.source_page_id=p.id AND j.state='succeeded' AND j.recipe_version='review-page-presentation-v1'
        AND j.source_sha256=$2 ORDER BY j.created_at DESC LIMIT 1) AS display_presentation,(SELECT payload->'artifact' FROM extraction_artifacts WHERE source_page_id=p.id AND artifact_type='ocr_adjudicated_page_v1' ORDER BY created_at DESC,id DESC LIMIT 1) AS presentation_artifact,rockingest_page_review_complete(p.id) AS verified,
    rockingest_review_input_sha256(p.id) AS input_sha256,
    (SELECT context_sha256 FROM runtime_review_completion_receipts r WHERE r.source_page_id=p.id ORDER BY created_at DESC,id DESC LIMIT 1) AS context_sha256
    FROM source_pages p WHERE ingestion_run_id=$1 ORDER BY page_number,id`,[run.id,document.sha256])).rows as Row[];
  const pageById=new Map(pages.map(page=>[String(page.id),page]));
  const revision=(await client.query(`SELECT r.*,a.id AS approval_id,a.approved_by_user_id AS reviewer_user_id,a.artifact AS approved_artifact,
    prior.id AS prior_approval_id,prior.approved_by_user_id AS prior_reviewer_user_id,prior.artifact AS prior_approved_artifact
    FROM topo_record_revisions r LEFT JOIN topo_export_approvals a ON a.revision_id=r.id
    LEFT JOIN LATERAL(SELECT approval.id,approval.approved_by_user_id,approval.artifact
      FROM topo_export_approvals approval WHERE approval.source_document_id=r.source_document_id
      ORDER BY approval.created_at DESC,approval.id DESC LIMIT 1)prior ON true
    WHERE r.source_document_id=$1 AND r.ingestion_run_id=$2 ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[documentId,run.id])).rows[0] as Row|undefined;
  const candidates=(await client.query(`SELECT c.*,p.proposed_decision_json FROM candidate_entities c
    LEFT JOIN LATERAL(SELECT proposed_decision_json FROM codex_candidate_decision_proposals
      WHERE candidate_entity_id=c.id ORDER BY created_at DESC,id DESC LIMIT 1)p ON true
    WHERE c.ingestion_run_id=$1 ORDER BY c.source_page_id,c.id`,[run.id])).rows as Row[];
  const decisions=(await client.query(`SELECT d.*,v.supported,v.rationale,v.evidence_sha256 AS verified_evidence_sha256
    FROM fact_decisions d LEFT JOIN LATERAL(SELECT * FROM fact_correction_verifications v
      WHERE v.decision_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1)v ON true
    WHERE d.source_document_id=ANY($1::uuid[]) ORDER BY d.created_at DESC,d.id DESC`,[
      [...new Set([documentId,...versions.slice(versionIndex+1).map(version=>String(version.documentId))])]])).rows as Row[];
  const webJob=source.kind==='web'?(await client.query(`SELECT * FROM topo_record_jobs WHERE ingestion_run_id=$1
    ORDER BY created_at DESC,id DESC LIMIT 1`,[run.id])).rows[0] as Row|undefined:undefined;
  const semanticWeb=source.kind==='web'&&(webJob?.input_json?.recipe===WEB_REVIEW_RECIPE||
    !revision?.independent_receipt&&!revision?.approval_id&&pages.some(p=>p.artifact?.source?.kind==='web_snapshot'));
  const topoPages=pages.map(page=>({id:String(page.id),pageNumber:Number(page.page_number),sourceUrl:page.source_url,
    sourceTitle:page.source_title,text:page.text_content,artifact:page.presentation_artifact??page.artifact}));
  const webContext=semanticWeb?await webSourceContext(client,String(run.id),String(document.sha256),topoPages):undefined;
  const webPasses=semanticWeb&&webJob?(await client.query(`SELECT p.*,
    (c.state='succeeded' AND c.job_id=p.job_id AND c.model=p.model AND c.task IN('topo_extraction','topo_verification')
      AND receipt.output_sha256=p.agent_output_sha256) AS controller_verified
    FROM topo_model_passes p LEFT JOIN agent_calls c ON c.id=p.agent_call_id
    LEFT JOIN agent_attempt_receipts receipt ON receipt.call_id=c.id WHERE p.job_id=$1
    ORDER BY p.source_page_id,p.pass_kind,p.pass_number`,[webJob.id])).rows as unknown as TopoModelPass[]:[];
  const webProjection=webContext?projectWebFacts({pages:pages.map(page=>({...page,artifact:page.presentation_artifact??page.artifact})),context:webContext,passes:webPasses,
    ...(webJob&&webJob.source_sha256===document.sha256?{job:webJob}:{})}):undefined;
  const independent=Boolean(revision?.independent_receipt);
  const factOrigins:Record<string,{jobId:string;unitKey:string}>={};
  const rawSubjects:RawFactSubject[]=[];
  if(webProjection)rawSubjects.push(...webProjection.subjects);
  else if((independent||revision?.approval_id)&&list(revision?.records).length){
    for(const item of list(revision!.records)){
      const cited=record(item.citations),first=Object.values(cited).map(record).find(value=>value.pageId);
      const page=pageById.get(String(first?.pageId));if(!page)continue;
      const fields={...record(item.fields),kind:item.kind};
      const key=subjectAnchor({kind:item.kind,fields,citation:first??{},page,fallback:String(item.sourceUnitKey)});
      const legacy=matchingTopoApproval(revision!,item);
      const issues=list(revision!.independent_receipt?.issues).filter(issue=>issue.recordKey===item.key||issue.sourceUnitKey===item.sourceUnitKey);
      rawSubjects.push({key,kind:String(item.kind),fields,citations:cited,page,uncertain:issues.length>0,
        legacy,
        ready:page.verified===true||Boolean(legacy)});
    }
  }else{
    for(const candidate of candidates){
      const page=pageById.get(String(candidate.source_page_id));if(!page)continue;
      const payload=record(candidate.raw_payload),fields:Row={...record(payload.selectedValues??payload),kind:candidate.entity_type};
      const citation=list(candidate.source_citations)[0]??{};
      const cited=Object.fromEntries(Object.keys(fields).map(field=>[field,list(record(fields[field]).citations)[0]??citation]));
      const allCitations=Object.fromEntries(Object.keys(fields).map(field=>[field,record(fields[field]).citation??(list(record(fields[field]).citations).length?record(fields[field]).citations:candidate.source_citations)]));
      const key=subjectAnchor({kind:String(candidate.entity_type),fields,citation,page,fallback:String(candidate.id)});
      rawSubjects.push({key,kind:String(candidate.entity_type),fields,citations:cited,allCitations,page,
        uncertain:!candidate.proposed_decision_json||candidate.proposed_decision_json.decision==='needs_more_context'||Number(candidate.confidence)<0.7,
        legacy:null,ready:page.verified===true});
    }
  }
  const webMeaningSha256=webContext?evidenceHash({recipe:WEB_REVIEW_RECIPE,pages:webContext.pages.map(({order:_order,...page})=>page).sort((a,b)=>a.pageId.localeCompare(b.pageId))}):null;
  const webCitation=(cited:Row,fallback:Row):ReviewFact['citation']=>{
    const page=pageById.get(String(cited.pageId))??fallback,quote=String(cited.sourceText??cited.source_text??page.text_content??'').slice(0,16000);
    const locator={...record(cited.locator??cited.sourceLocator),recipe:WEB_REVIEW_RECIPE,sourceContextSha256:webMeaningSha256};
    return {sourceDocumentId:documentId,pageId:String(page.id),pageNumber:Number(page.page_number),sourceText:quote,locator,
      evidenceSha256:evidenceHash({sourceSha256:document.sha256,pageInputSha256:page.input_sha256,quote,locator}),
      imageUrl:page.image_storage_path?`/api/workspace/v1/source-pages/${page.id}/image`:null};
  };
  const repeats=new Map<string,number>();for(const subject of rawSubjects)repeats.set(subject.key,(repeats.get(subject.key)??0)+1);
  const subjects:BoundSubject[]=rawSubjects.map((subject,index)=>{
    const ambiguous=(repeats.get(subject.key)??0)>1;
    const key=ambiguous?`${subject.key}:${index}`:subject.key;
    const facts:BoundFact[]=Object.entries(subject.fields).filter(([field])=>!internalFields.has(field)&&(!semanticWeb||!webInternalFields.has(field))).map(([field,raw])=>{
      const cited=record(subject.citations[field]??Object.values(subject.citations)[0]);
      const quote=String(cited.sourceText??cited.source_text??subject.page.text_content??'').slice(0,16000);
      const locator=record(cited.locator??cited.sourceLocator??cited.boundingBox);
      let evidenceSha256=evidenceHash({sourceSha256:document.sha256,pageInputSha256:subject.page.input_sha256,
        quote,locator,contextSha256:subject.page.context_sha256??null});
      let citation:ReviewFact['citation']={sourceDocumentId:documentId,pageId:String(subject.page.id),pageNumber:Number(subject.page.page_number),sourceText:quote,
        locator,evidenceSha256,imageUrl:subject.page.image_storage_path?`/api/workspace/v1/source-pages/${subject.page.id}/image`:null};
      const supportingCitations=semanticWeb?list(subject.allCitations?.[field]).filter(c=>evidenceHash(c)!==evidenceHash(cited)).map(c=>webCitation(c,subject.page)):[];
      const alternatives=(subject.alternatives?.[field]??[]).map(a=>({value:a.value,citation:webCitation(a.citation,subject.page)}));
      if(semanticWeb){
        const primary=webCitation(cited,subject.page);
        const locator={...primary.locator,supportingCitations,sourceVariants:alternatives};
        evidenceSha256=evidenceHash({primaryEvidenceSha256:primary.evidenceSha256,supportingCitations,alternatives});
        citation={...primary,locator,evidenceSha256};
      }
      let value=unwrap(raw)??null;
      const latest=decisions.find(decision=>decision.subject_key===key&&decision.field_name===field&&decision.source_document_id===documentId);
      const correction=decisions.find(decision=>decision.subject_key===key&&decision.field_name===field&&
        decision.source_document_id===documentId&&decision.decision==='corrected'&&decision.evidence_sha256===evidenceSha256)??null;
      if(correction)value=correction.value_json;
      const unresolvedSector=semanticWeb&&field==='sectorName'&&!value&&Boolean(subject.fields.sourceScope);
      const sourceUncertain=subject.uncertain||ambiguous||alternatives.length>0||unresolvedSector;
      const uncertain=sourceUncertain||correction?.supported===false;
      const factSha256=factBinding(key,field,value,citation,uncertain);
      const originJob=semanticWeb?webJob?.id:revision?.independent_receipt?.jobId;
      if(!correction&&typeof originJob==='string'&&typeof cited.sourceUnitKey==='string')
        factOrigins[`${key}/${field}`]={jobId:originJob,unitKey:cited.sourceUnitKey};
      const ready=subject.ready&&(!correction||correction.verified_evidence_sha256===evidenceSha256);
      const exact=latest&&latest.fact_sha256===factSha256&&latest.evidence_sha256===evidenceSha256?latest:null;
      const previous=decisions.find(decision=>decision.subject_key===key&&decision.field_name===field&&decision.decision==='approved');
      const carried=ready&&!uncertain&&previous&&(!semanticWeb||previous.evidence_sha256===evidenceSha256)&&evidenceHash(previous.value_json)===evidenceHash(value)?previous:null;
      const legacy=ready&&subject.legacy&&!uncertain&&evidenceHash(field==='kind'?subject.legacy.record.kind:
        unwrap(record(subject.legacy.record.fields)[field])??null)===evidenceHash(value)&&
        evidenceHash(record(subject.legacy.record.citations)[field]??null)===evidenceHash(subject.citations[field]??null)?subject.legacy:null;
      const accepted=exact?.decision==='approved'?exact:carried;
      const approval:Approval|null=accepted?{id:String(accepted.id),actorUserId:String(accepted.reviewer_user_id),
        documentId:String(accepted.source_document_id),factSha256:String(accepted.fact_sha256),
        evidenceSha256:String(accepted.evidence_sha256),kind:'fact_decision'}:legacy&&legacy.actor?{
          id:String(legacy.id),actorUserId:String(legacy.actor),documentId,kind:'topo_export',factSha256,evidenceSha256}:null;
      return {key:`${key}/${field}`,field,value,factSha256,citation,ready,
        ...(semanticWeb?{supportingCitations,alternatives}:{}),
        sourceLocations:citationLocations(subject.allCitations?.[field]??cited,subject.page,pageById),
        uncertain,
        decision:exact?.decision==='rejected'?'rejected':approval?'approved':correction?'corrected':'pending',
        removed:false,verificationNote:correction?.supported===false?`The corrected value is not supported by the cited source. ${String(correction.rationale??'Review its evidence.')}`:alternatives.length?'Source versions contain different wording or values. Review all cited variants.':unresolvedSector?'The retained links do not establish one sector for this row. Its printed table heading is preserved as source scope.':null,
        reviewerUserId:approval?.actorUserId??null,approval,
        ...(previous&&evidenceHash(previous.value_json)!==evidenceHash(value)?{previousValue:previous.value_json}:{})};
    });
    return {key,kind:subject.kind,name:text(subject.fields.name)||text(subject.fields.heading)||text(subject.fields.label)||`${subject.kind.replace(/_/gu,' ')} ${index+1}`,
      section:semanticWeb?text(subject.fields.sectorName)||text(subject.fields.sourceScope)||text(subject.fields.areaName)||webContext?.groups.find(g=>g.key===subject.groupKey)?.title||'Source':`${text(subject.fields.sectorName)||text(subject.fields.areaName)||'Source'} · Page ${subject.page.page_number}`,facts,
      ...(subject.groupKey?{groupKey:subject.groupKey}:{}),...(subject.placeKey?{placeKey:subject.placeKey}:{}),
      ready:facts.length>0&&facts.every(fact=>fact.ready),waitingReason:facts.some(fact=>!fact.ready)?'Verification is underway':null};
  });
  if(source.kind==='web'&&options.includeRemoved!==false){
    const index=versions.findIndex(version=>version.documentId===documentId),previousVersion=versions[index+1];
    const complete=(await client.query('SELECT status FROM web_snapshots WHERE source_document_id=$1',[documentId])).rows[0]?.status==='completed';
    // Absence is evidence only after the complete selected scope was captured
    // and verified. Partial captures cannot erase a previously approved fact.
    if(previousVersion&&complete&&pages.length===Number(run.page_count)&&pages.every(page=>page.verified)){
      const previous=await boundFactWorkspace(client,sourceId,String(previousVersion.documentId),{includeRemoved:false});
      for(const oldSubject of previous.subjects){
        let current=subjects.find(subject=>subject.key===oldSubject.key);
        for(const old of oldSubject.facts.filter(fact=>fact.decision==='approved'&&!fact.removed)){
          if(current?.facts.some(fact=>fact.field===old.field))continue;
          const locator={...old.citation.locator,change:'removed',previousDocumentId:previous.documentId,
            previousEvidenceSha256:old.citation.evidenceSha256};
          const evidenceSha256=evidenceHash({sourceSha256:document.sha256,runId:run.id,locator,completeCapture:true});
          const citation={...old.citation,locator,evidenceSha256};
          const factSha256=factBinding(oldSubject.key,old.field,{removed:true,previousValue:old.value},citation,false);
          const decided=decisions.find(decision=>decision.source_document_id===documentId&&decision.subject_key===oldSubject.key&&
            decision.field_name===old.field&&decision.fact_sha256===factSha256&&decision.evidence_sha256===evidenceSha256);
          const approval:Approval|null=decided?.decision==='approved'?{id:String(decided.id),actorUserId:String(decided.reviewer_user_id),
            documentId,factSha256,evidenceSha256,kind:'fact_decision'}:null;
          const removed:BoundFact={key:`${oldSubject.key}/${old.field}`,field:old.field,value:null,factSha256,citation,
            sourceLocations:old.sourceLocations??[],
            previousValue:old.value,removed:true,verificationNote:'This previously approved fact is absent from the complete new capture.',
            ready:true,uncertain:false,decision:approval?'approved':decided?.decision==='rejected'?'rejected':'pending',
            approval,reviewerUserId:approval?.actorUserId??null};
          if(!current){current={...oldSubject,facts:[],ready:true,waitingReason:null};subjects.push(current);}
          current.facts.push(removed);
        }
      }
    }
  }
  const repairs=(await client.query(`SELECT r.* FROM fact_repair_revisions r JOIN fact_feedback_batches b ON b.id=r.batch_id
    WHERE b.ingestion_run_id=$1 AND r.supported ORDER BY r.created_at,r.id`,[run.id])).rows as Row[];
  for(const repair of repairs){
    const subject=subjects.find(s=>s.key===repair.subject_key),fact=subject?.facts.find(f=>f.field===repair.field_name);
    if(!fact||fact.factSha256!==repair.parent_fact_sha256)continue;
    const previousValue=fact.value;
    const citation={...fact.citation,locator:{...fact.citation.locator,repairRevisionId:String(repair.id)},
      evidenceSha256:evidenceHash({sourceEvidence:fact.citation.evidenceSha256,repairId:repair.id,verificationCallId:repair.verification_call_id})};
    const correction=decisions.find(d=>d.subject_key===subject!.key&&d.field_name===fact.field&&d.decision==='corrected'&&d.evidence_sha256===citation.evidenceSha256);
    fact.value=correction?correction.value_json:repair.value_json;fact.citation=citation;fact.uncertain=correction?.supported===false;
    fact.factSha256=factBinding(subject!.key,fact.field,fact.value,citation,fact.uncertain);
    fact.ready=fact.ready&&(!correction||correction.verified_evidence_sha256===citation.evidenceSha256);
    const exact=decisions.find(d=>d.subject_key===subject!.key&&d.field_name===fact.field&&d.fact_sha256===fact.factSha256&&d.evidence_sha256===citation.evidenceSha256);
    fact.decision=exact?.decision==='approved'?'approved':exact?.decision==='rejected'?'rejected':correction?'corrected':'pending';
    fact.approval=exact?.decision==='approved'?{id:String(exact.id),actorUserId:String(exact.reviewer_user_id),documentId,
      factSha256:fact.factSha256,evidenceSha256:citation.evidenceSha256,kind:'fact_decision'}:null;
    fact.reviewerUserId=fact.approval?.actorUserId??null;fact.previousValue=previousValue;fact.repairId=String(repair.id);
    fact.verificationNote=String(repair.rationale);delete factOrigins[fact.key];
    if(fact.field==='name'&&typeof fact.value==='string')subject!.name=fact.value;
  }
  const feedbackRows=(await client.query(`SELECT b.id,b.prompt,b.targets,b.created_at,j.state,
    (SELECT task FROM agent_calls WHERE job_id=j.id ORDER BY created_at DESC LIMIT 1) AS current_task,
    (SELECT count(*) FROM fact_repair_revisions r WHERE r.batch_id=b.id) AS results,
    (SELECT count(*) FROM fact_repair_revisions r WHERE r.batch_id=b.id AND NOT r.supported) AS unresolved,
    (SELECT string_agg(r.rationale,E'\\n' ORDER BY r.created_at) FROM fact_repair_revisions r WHERE r.batch_id=b.id AND NOT r.supported) AS summary
    FROM fact_feedback_batches b LEFT JOIN LATERAL(SELECT id,state FROM codex_jobs WHERE resource_type='fact_feedback' AND resource_id=b.id ORDER BY created_at DESC LIMIT 1) j ON true
    WHERE b.ingestion_run_id=$1 ORDER BY b.created_at DESC LIMIT 50`,[run.id])).rows as Row[];
  const feedback=feedbackRows.map(row=>({id:String(row.id),prompt:String(row.prompt),createdAt:evidenceDate(row.created_at),
    state:Number(row.results)===list(row.targets).length?(Number(row.unresolved)>0?'unresolved':'ready_for_review'):
      row.state==='running'?(row.current_task==='fact_correction'?'verifying':'repairing'):['succeeded','cancelled'].includes(row.state)?'unresolved':'queued',
    summary:row.summary?String(row.summary):null,targetKeys:list(row.targets).map(target=>`${target.subjectKey}/${target.field}`)}));
  // Ready sections include their complete table and all cited page contexts.
  const sections=new Map<string,boolean>();for(const subject of subjects)sections.set(subject.section,(sections.get(subject.section)??true)&&subject.ready);
  for(const subject of subjects)if(!sections.get(subject.section)){subject.ready=false;for(const fact of subject.facts)fact.ready=false;}
  const state=await factActivityState(client,String(run.id));
  if(semanticWeb)state.jobs=state.jobs.filter(job=>job.kind==='topo');
  state.paused=state.paused||source.paused||run.cycle_state==='suspended';
  const pending=subjects.flatMap(subject=>subject.facts).filter(fact=>fact.decision==='pending'||fact.decision==='corrected');
  const processing=feedback.some(item=>['queued','repairing','verifying'].includes(item.state))||(requestedDocumentId?false:source.capturing)||state.jobs.length>0||
    run.status!=='completed'||pages.length!==Number(run.page_count)||(webProjection?webProjection.verifiedGroupKeys.length!==webContext!.groups.length:pages.some(page=>!page.verified))||pending.some(fact=>!fact.ready);
  const readyCount=pending.filter(fact=>fact.ready).length;
  const deliveries=(await client.query(`SELECT id,state,error_code AS "errorCode",receipt FROM approved_delivery_outbox
    WHERE source_document_id=$1 ORDER BY created_at DESC LIMIT 50`,[documentId])).rows as FactWorkspace['deliveries'];
  const contextUnits=webProjection?new Map(enumerateTopoUnits(topoPages).map(u=>[u.key,u])):undefined;
  const pagePresentation=new Map(webContext?.pages.map(page=>[page.pageId,{title:page.title,language:page.language,role:page.role,reviewOrder:page.order}]));
  return presentWorkspace({...empty,documentId,runId:String(run.id),sourceSha256:String(document.sha256),subjects,factOrigins,feedback,
    ...(webContext?{reviewGroups:webContext.groups.map(group=>({...group,pageIds:[...new Set([...group.pageIds,
      ...subjects.filter(s=>s.groupKey===group.key).flatMap(s=>s.facts.flatMap(f=>[f.citation.pageId,...f.supportingCitations?.map(c=>c.pageId)??[]]))])]})),context:(webProjection?.context??[]).map(passage=>({key:passage.key,
      groupKey:webContext.pages.find(p=>p.pageId===passage.pageId)!.groupKey,kind:passage.kind,heading:passage.heading,text:passage.text,verified:passage.verified,
      citation:webCitation({pageId:passage.pageId,sourceText:passage.text,locator:contextUnits?.get(passage.sourceUnitKey)?.locator??{}},pageById.get(passage.pageId)!)}))}:{}),
    processing,status:sourceReviewState(readyCount,processing),pendingFacts:pending.length,
    activity:factActivity(state,String(run.status),processing),pages:pages.map(page=>({id:String(page.id),pageNumber:Number(page.page_number),
      ...pagePresentation.get(String(page.id)),
      width:page.width??null,height:page.height??null,textHeight:textHeight(page),presentation:PagePresentationSchema.safeParse(page.display_presentation).data??null,text:String(page.text_content??''),sourceUrl:page.source_url??null,imageUrl:page.image_storage_path?`/api/workspace/v1/source-pages/${page.id}/image`:null})),
    versions:versions.map(version=>({documentId:String(version.documentId),capturedAt:evidenceDate(version.capturedAt),
      current:version.documentId===source.documentId,approvedFacts:Number(version.approvedFacts)})),deliveries});
}

export function publicFactWorkspace(workspace:BoundWorkspace):FactWorkspace{
  const {sourceSha256:_sha,factOrigins:_origins,...visible}=workspace;
  return FactWorkspaceSchema.parse({...visible,subjects:workspace.subjects.map(subject=>({...subject,
    facts:subject.facts}))});
}

export async function recordFactDecisions(client:EvidenceClient,sourceId:string,raw:unknown,actorUserId:string){
  const input=FactDecisionInputSchema.parse(raw),source=await factSource(client,sourceId);
  if(!source.documentId)throw new EvidenceReviewError(409,'source_processing','Source preparation is underway.');
  await client.query('SELECT id FROM source_documents WHERE id=$1 FOR UPDATE',[source.documentId]);
  if((await client.query(`SELECT 1 FROM source_retirements WHERE source_id IN($1,$2)
    UNION ALL SELECT 1 FROM source_purge_intents WHERE source_document_id=$2
    UNION ALL SELECT 1 FROM source_cycles WHERE id=$3 AND state='ended'`,[sourceId,source.documentId,input.runId])).rows.length)
    throw new EvidenceReviewError(409,'source_retired','This source is no longer available for new decisions.');
  const workspace=await boundFactWorkspace(client,sourceId);
  if(workspace.runId!==input.runId)throw new EvidenceReviewError(409,'stale_fact_review','The source version changed. Reload its facts.');
  resolveFeedback(workspace,input);
  const unique=new Set<string>();const ids:string[]=[];
  for(const decision of input.decisions){
    const key=`${decision.subjectKey}/${decision.field}`;
    if(unique.has(key))throw new EvidenceReviewError(400,'duplicate_fact_decision','Select each fact once.');unique.add(key);
    const subject=workspace.subjects.find(subject=>subject.key===decision.subjectKey);
    const fact=subject?.facts.find(fact=>fact.field===decision.field);
    if(!subject?.ready||!fact?.ready)throw new EvidenceReviewError(409,'fact_verification_pending','This fact is still being verified.');
    if(fact.factSha256!==decision.factSha256||fact.citation.evidenceSha256!==decision.evidenceSha256)
      throw new EvidenceReviewError(409,'stale_fact_review','The selected value or evidence changed. Reload before deciding.');
    if(fact.decision==='approved'||fact.decision==='rejected')
      throw new EvidenceReviewError(409,'fact_already_decided','This fact already has a decision.');
    if(decision.decision==='corrected'&&!Object.hasOwn(decision,'value'))
      throw new EvidenceReviewError(400,'corrected_value_required','Enter the corrected fact value.');
    if(decision.decision==='corrected'&&fact.removed)
      throw new EvidenceReviewError(400,'removed_fact_correction','Approve or reject a source removal.');
    const result=await client.query(`INSERT INTO fact_decisions(source_document_id,ingestion_run_id,subject_key,field_name,
      fact_sha256,evidence_sha256,decision,value_json,note,reviewer_user_id,request_id)
      VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11) RETURNING id`,[
      source.documentId,input.runId,decision.subjectKey,decision.field,fact.factSha256,fact.citation.evidenceSha256,
      decision.decision,JSON.stringify(decision.decision==='corrected'?decision.value:fact.value),decision.note,actorUserId,input.requestId]);
    ids.push(String(result.rows[0]!.id));
    const origin=workspace.factOrigins?.[fact.key];
    if(origin&&!fact.removed){
      const passes=(await client.query(`SELECT p.agent_call_id,p.output_json FROM topo_model_passes p
        JOIN agent_calls c ON c.id=p.agent_call_id JOIN agent_attempt_receipts receipt ON receipt.call_id=c.id
        WHERE p.job_id=$1 AND p.source_page_id=$2 AND c.configuration_key IS NOT NULL AND c.state='succeeded'
          AND c.task='topo_extraction' AND receipt.output_sha256=p.agent_output_sha256`,[origin.jobId,fact.citation.pageId])).rows;
      for(const pass of passes)if(modelProducedFact(pass.output_json,origin.unitKey,subject.kind,fact.field,fact.value))
        await client.query(`INSERT INTO agent_task_assessments(call_id,source_kind,source_id,verdict,detail)
          VALUES($1,'human_review',$2,$3,'Human review of an exactly attributed source fact; sampled fact assessment.') ON CONFLICT DO NOTHING`,
          [pass.agent_call_id,`fact_decision:${result.rows[0]!.id}`,decision.decision==='approved'?'passed':'failed']);
    }
    if(decision.decision==='corrected'){
      const page=(await client.query('SELECT image_storage_path FROM source_pages WHERE id=$1 AND ingestion_run_id=$2',
        [fact.citation.pageId,input.runId])).rows[0]!;
      const imageSha256=await storageSha256(page.image_storage_path);
      if(!imageSha256)throw new EvidenceReviewError(409,'source_evidence_unavailable','The cited source image is being recovered.');
      await client.query(`INSERT INTO fact_correction_jobs(decision_id,input_json) VALUES($1,$2::jsonb)`,[result.rows[0]!.id,
        JSON.stringify({sourceDocumentId:source.documentId,sourceSha256:workspace.sourceSha256,runId:input.runId,
          subjectKey:subject.key,subjectName:subject.name,field:fact.field,value:decision.value,citation:fact.citation,
          imageStoragePath:page.image_storage_path,imageSha256})]);
    }
  }
  const feedbackId=await enqueueFactFeedback(client,workspace,input,actorUserId);
  return {decisionIds:ids,feedbackId};
}

/** Equal text elsewhere on the page cannot establish attribution. Match the
 * retained source unit, kind, field and original value from the exact output. */
export function modelProducedFact(output:unknown,unitKey:string,kind:string,field:string,value:unknown):boolean{
  const observations=list(record(record(output).result).observations);
  return observations.some(item=>item.sourceUnitKey===unitKey&&item.kind===kind&&
    (field==='kind'||Object.hasOwn(record(item.fields),field))&&
    evidenceHash(field==='kind'?item.kind:unwrap(record(item.fields)[field]))===evidenceHash(value));
}
