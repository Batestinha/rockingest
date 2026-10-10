import assert from 'node:assert/strict';
import pg from 'pg';
import http from 'node:http';
import {existsSync,readFileSync} from 'node:fs';
import {pendingHeavyWork} from '../../ops/production/pending-heavy-work.mjs';

const db=new pg.Client({connectionString:process.env.DATABASE_URL});
const expected=existsSync('/fixtures/expected-pages.json')?JSON.parse(readFileSync('/fixtures/expected-pages.json')):
  {website:2,pdfs:{'qualification-topo.pdf':3,'linked-topo.pdf':1}};
await db.connect();
const headers={host:'rockingest.topomare.de',cookie:'__Host-topomare-session=rockingest-e2e-session; __Host-topomare-csrf=rockingest-e2e-csrf',
  origin:'https://rockingest.topomare.de','x-topomare-csrf':'rockingest-e2e-csrf'};
async function overview(){
  // Node fetch normalizes Host to its connection URL. Exercise the actual
  // forwarded browser host explicitly, just as the native gateway does.
  const response=await new Promise((resolve,reject)=>{
    http.get('http://api:4100/api/workspace/v1/sources-overview/v2?workflowProgress=1',{headers},reply=>{
      const parts=[];reply.on('data',part=>parts.push(part));reply.on('end',()=>resolve(
        new Response(Buffer.concat(parts),{status:reply.statusCode})));
    }).on('error',reject);
  });
  assert.equal(response.status,200,await response.clone().text());return response.json();
}
try{
  switch(process.argv[2]){
    case 'checkpoint':{
      const rows=(await db.query(`SELECT j.state,j.checkpoint,(SELECT count(*) FROM processing_checkpoints p
        WHERE p.resource_type='capture' AND p.resource_id=j.capture_id AND p.evidence ? 'completedPages') AS checkpoints
        FROM capture_preparation_jobs j ORDER BY j.created_at`)).rows;
      assert.equal(rows.length,1);
      if(rows[0].state==='queued')assert.ok(Number(rows[0].checkpoints)>0,'yielded PDF preparation persists page results');
      else assert.equal((await db.query('SELECT count(*)::int n FROM source_finalization_checkpoints WHERE passed')).rows[0].n,4,
        'completed preparation retains all four finalization proofs');
      assert.ok(['queued','succeeded'].includes(rows[0].state),'normal quantum leaves resumable or complete work');
      break;
    }
    case 'all-checkpoints':{
      const rows=(await db.query('SELECT state,checkpoint FROM capture_preparation_jobs')).rows;
      assert.equal(rows.length,Object.keys(expected.pdfs).length);
      assert.ok(rows.every(row=>row.state==='succeeded'),'all preparations resumed to completion');
      assert.equal((await db.query('SELECT count(*)::int n FROM source_finalization_checkpoints WHERE passed')).rows[0].n,
        4*rows.length,'all immutable original, rendering, structure and text proofs survived');
      break;
    }
    case 'capture':{
      const sources=(await db.query('SELECT id FROM web_sources')).rows;assert.equal(sources.length,1);
      const snapshot=(await db.query('SELECT status,page_count FROM web_snapshots')).rows;
      assert.equal(snapshot.length,1);assert.equal(snapshot[0].status,'completed');assert.equal(snapshot[0].page_count,expected.website);
      const attachments=(await db.query("SELECT filename,origin FROM source_captures WHERE origin->>'kind'='web_attachment'")).rows;
      assert.equal(attachments.length,Object.keys(expected.pdfs).length-1,'each relevant linked topo is admitted exactly once');
      assert.ok(attachments.every(row=>row.filename in expected.pdfs),'irrelevant flora PDF never queued');
      const data=await overview();
      assert.equal(data.items.filter(row=>row.parentSourceId).length,attachments.length,'linked topos appear as children');
      for(const child of data.items.filter(row=>row.parentSourceId))assert.equal(child.parentSourceId,sources[0].id);
      const fixture=await (await fetch('http://rockingest-local-model:8000/__state')).json();
      assert.ok(!fixture.requests.includes('/flora.pdf'),'relevance filtering happens before downloading');
      break;
    }
    case 'provider-block':{
      const jobs=await pendingHeavyWork(db);
      assert.ok(Object.values(jobs).some(job=>job.background.blocked>0),'missing provider work remains visible');
      const data=await overview();
      assert.ok(data.items.length>=2);
      assert.ok(data.items.every(row=>!row.progress.automatedComplete));
      assert.ok(data.items.some(row=>row.progress.issues.some(issue=>issue.kind==='external')),'provider absence is an external blocker');
      assert.equal((await db.query('SELECT count(*)::int n FROM fact_decisions')).rows[0].n,0);
      break;
    }
    case 'complete':{
      const data=await overview();
      assert.ok(data.items.length>=2);
      for(const row of data.items){
        assert.equal(row.progress.automatedComplete,true,JSON.stringify(row.progress));
        assert.equal(row.progress.workflow?.state,'completed','completion requires the shared workflow authority');
        assert.equal(row.progress.workflow.remainingTasks,0);
        assert.equal(row.progress.workflow.discoveryClosed,true);
        assert.deepEqual(row.progress.remaining,[]);assert.deepEqual(row.progress.issues,[]);
        assert.equal(row.progress.facts.awaitingVerification,0);
        assert.equal(row.progress.extraction.completed,row.progress.extraction.total);
        assert.equal(row.progress.verification.completed,row.progress.verification.total);
        assert.equal(row.progress.presentation.completed,row.progress.presentation.total);
      }
      const jobs=await pendingHeavyWork(db);
      assert.equal(Object.values(jobs).reduce((sum,job)=>sum+job.foreground.queued+job.foreground.active+
        job.foreground.blocked+job.background.queued+job.background.active+job.background.blocked,0),0,
        '100% requires no technical jobs, including blocked work');
      const revisions=(await db.query(`SELECT DISTINCT ON(r.source_document_id) r.source_document_id,r.records,r.source_units,d.media_type
        FROM topo_record_revisions r JOIN source_documents d ON d.id=r.source_document_id
        ORDER BY r.source_document_id,r.created_at DESC,r.id DESC`)).rows;
      const pageNumbers=new Map((await db.query('SELECT id,page_number FROM source_pages')).rows.map(row=>[row.id,row.page_number]));
      assert.equal(revisions.length,1+Object.keys(expected.pdfs).length,'both roots and all relevant linked topos');
      let routes=0;
      for(const revision of revisions){
        const units=new Map(revision.source_units.map(unit=>[unit.key,unit]));
        const byPage=new Map();
        for(const record of revision.records.filter(record=>['sport_route','boulder_problem'].includes(record.kind))){
          const page=units.get(record.sourceUnitKey).pageId;
          if(!byPage.has(page))byPage.set(page,[]);
          byPage.get(page).push([record.fields.name,record.fields.grade]);routes++;
        }
        assert.ok(byPage.size>0,'completion cannot be obtained by dropping all climbing facts');
        for(const [page,actual] of byPage){
          const gold=[['Moonlit Arete','6a'],['Sunlit Slab','6b']];
          if(revision.media_type!=='application/pdf'&&pageNumbers.get(page)===1)gold.push(
            ['Granite Gate','6c'],['Ocean Traverse','7a'],['West Ridge','5c'],['Salt Corner','6a+'],
            ['Tidal Crack','6b+'],['Wind Wall','7b'],['Harbour Steps','5b'],['Evening Pillar','6c+']);
          assert.deepEqual(actual.sort(),gold.sort(),
            'every printed route and grade agrees with the independent fixture gold');
        }
      }
      assert.equal(routes,8+2*(expected.website+Object.values(expected.pdfs).reduce((a,b)=>a+b,0)),
        'every expected source page retains both printed routes');
      break;
    }
    default:throw new Error('Unknown qualification assertion');
  }
  console.log(JSON.stringify({check:process.argv[2],passed:true}));
}finally{await db.end();}
