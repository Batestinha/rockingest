import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import pg from "pg";
import { finalizeCodexCandidateDecisionProposalInTransaction } from "./codexCandidateDecisions.js";

const url=process.env.PROPOSAL_STAMP_TEST_DATABASE_URL;
(url?test:test.skip)("proposal Final Stamps do not stamp other proposals or the document",async()=>{
  assert.equal(process.env.TOPO_QA_DISPOSABLE,"1");
  const pool=new pg.Pool({connectionString:url});const client=await pool.connect();
  try{
    await client.query("BEGIN");
    const documentId=randomUUID(),runId=randomUUID(),pageId=randomUUID(),actor=randomUUID();
    await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,source_kind,status)
      VALUES($1,'isolated-proposals.pdf','application/pdf',$2,'/isolated/proposals.pdf','file_upload','processed')`,[documentId,"a".repeat(64)]);
    await client.query("INSERT INTO ingestion_runs(id,source_document_id,status) VALUES($1,$2,'completed')",[runId,documentId]);
    await client.query(`INSERT INTO source_pages(id,source_document_id,ingestion_run_id,page_number,text_content)
      VALUES($1,$2,$3,1,'Area One. Area Two. Area Three.')`,[pageId,documentId,runId]);
    const ids:Array<{candidateId:string;proposalId:string}>=[];
    for(const name of ["One","Two","Three"]){
      const candidateId=randomUUID(),proposalId=randomUUID();ids.push({candidateId,proposalId});
      const citation={sourceDocumentId:documentId,sourcePageId:pageId,pageNumber:1,sourceText:`Area ${name}`};
      const payload={entityType:"area",name:{value:name,citation}};
      await client.query(`INSERT INTO candidate_entities(id,source_document_id,ingestion_run_id,source_page_id,entity_type,
        raw_payload,normalized_payload,source_citations,review_state) VALUES($1,$2,$3,$4,'area',$5,$5,$6,'codex_proposed')`,
        [candidateId,documentId,runId,pageId,JSON.stringify(payload),JSON.stringify([citation])]);
      const decision={candidateId,decision:"approved",rationale:"Checked this exact source area",checkedCitations:true,riskClass:"low",requiresHuman:false,confidence:1};
      await client.query(`INSERT INTO codex_candidate_decision_proposals(id,candidate_entity_id,status,requested_decision,applied_decision,
        proposed_decision_json,rationale,checked_citations,risk_class) VALUES($1,$2,'proposed','approved','approved',$3,$4,true,'low')`,
        [proposalId,candidateId,JSON.stringify(decision),decision.rationale]);
    }
    const body={action:"approve",reviewerName:"Isolated Platform reviewer",topomareUserId:actor};
    const result=await finalizeCodexCandidateDecisionProposalInTransaction({client,proposalId:ids[0]!.proposalId,body});
    assert.equal((result.result as {status:string}).status,"applied");
    let rows=(await client.query("SELECT id,status,final_reviewer_id,finalized_at FROM codex_candidate_decision_proposals WHERE id=ANY($1::uuid[])",[ids.map(item=>item.proposalId)])).rows;
    assert.equal(rows.find(row=>row.id===ids[0]!.proposalId)?.status,"applied");
    assert.equal(rows.find(row=>row.id===ids[0]!.proposalId)?.final_reviewer_id,actor);
    for(const item of ids.slice(1)){
      assert.equal(rows.find(row=>row.id===item.proposalId)?.status,"proposed");
      assert.equal(rows.find(row=>row.id===item.proposalId)?.finalized_at,null);
    }
    await finalizeCodexCandidateDecisionProposalInTransaction({client,proposalId:ids[1]!.proposalId,
      body:{...body,action:"refuse",refusalAction:"abort"}});
    rows=(await client.query("SELECT id,status FROM codex_candidate_decision_proposals WHERE id=ANY($1::uuid[])",[ids.map(item=>item.proposalId)])).rows;
    assert.deepEqual(ids.map(item=>rows.find(row=>row.id===item.proposalId)?.status),["applied","refused","proposed"]);
    assert.equal((await client.query("SELECT count(*)::int AS n FROM document_final_stamps WHERE source_document_id=$1",[documentId])).rows[0].n,0);
    await assert.rejects(finalizeCodexCandidateDecisionProposalInTransaction({client,proposalId:ids[0]!.proposalId,body}),/not proposed/u);
  }finally{await client.query("ROLLBACK");client.release();await pool.end();}
});
