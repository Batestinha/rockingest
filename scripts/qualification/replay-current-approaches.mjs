// Offline diagnostic of an independently retained rejected envelope and issued
// proof ledger. This is a compiler projection, NOT a new envelope or receipt.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {spawnSync} from 'node:child_process';
import {performance} from 'node:perf_hooks';
import {createHash} from 'node:crypto';
import path from 'node:path';

const [dir,compiler]=process.argv.slice(2);
if(!dir||!compiler)throw Error('usage: node replay-current-approaches.mjs evidence-dir compiled-assembler.mjs');
const canon=v=>v===null||typeof v!=='object'?JSON.stringify(v):Array.isArray(v)?'['+v.map(canon).join(',')+']':
  '{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canon(v[k])).join(',')+'}';
const sha=v=>createHash('sha256').update(canon(v)).digest('hex');
const read=(name,gzip=false)=>{let b=readFileSync(path.join(dir,name));return JSON.parse((gzip?gunzipSync(b):b).toString())};
const captured=read('real-approach-readback.json'),payload=read('rejected-sealed-payload.json.gz',true);
const known=read('source-approach-evidence.json.gz',true);
assert.equal(sha(payload),captured.outbox.payloadSha256);
assert.equal(payload.sourceId,captured.source);
const proofBySha=new Map;
for(const row of captured.proofs){
  const {network}=known;
  assert.deepEqual(network.binding,row.network.binding);
  assert.deepEqual(network.shards.map(x=>x.shardId),row.network.shardIds);
  const proof={schemaVersion:2,contract:known.contract,sourceId:row.source_id,request:row.request,
    issuedAt:new Date(row.issued_at).toISOString(),expiresAt:new Date(row.expires_at).toISOString(),
    coverage:row.coverage,graphSha256:row.graph_sha256,trace:row.trace,authoredSections:row.authored_sections,network,
    ...(row.route?{route:row.route}:{})};
  // Reconstruct only bytes whose independent issued digest actually matches.
  assert.equal(sha(proof),row.proof_sha256);
  proofBySha.set(row.proof_sha256,{...proof,proofSha256:row.proof_sha256});
}
const shape=s=>s.mode==='FREE'?{mode:s.mode,coordinates:s.coordinates,classification:s.path?.classification??null,
  trail:s.traversal&&s.path?{segmentId:s.path.segmentId,revision:s.path.revision,traversal:s.traversal}:null}:
  {mode:s.mode,coordinates:s.coordinates,network:s.network,radiusMetres:s.radiusMetres,anchors:s.anchors,steps:s.steps,
   connectors:s.connectors.map(c=>c.coordinates)};
const segments=[];
let totalMs=0;
for(const r of payload.records){
  if(r.referenceRevision!==undefined||r.fields.kind!=='PATH_SEGMENT')continue;
  const [comparison]=r.fields.traceComparisons;
  assert.equal(r.fields.traceComparisons.length,1);
  assert.equal(comparison.mode,'TRACE');
  const proof=proofBySha.get(comparison.proofSha256);
  assert.equal(sha(proof.request.trace),comparison.traceSha256);
  const section={mode:'FREE',coordinates:proof.request.trace,backing:'ROCKDEV',path:{schemaVersion:1,
    segmentId:comparison.chunkId,revision:1,classification:'UNVERIFIED',
    sources:[{sourceId:payload.sourceId,edition:'ledger',kind:'GUIDEBOOK',permission:'UNKNOWN',recordedAt:proof.issuedAt}],
    evidence:{method:'UNKNOWN',notes:'',photoIds:[]},attributes:{},derivedFrom:[]}};
  function run(comparisonRules){
    const before=performance.now();
    const subprocess=spawnSync(process.execPath,[compiler],{input:JSON.stringify({operation:'alignGuideSection',
      input:{sourceId:payload.sourceId,request:proof.request,proof,section,chunkId:comparison.chunkId,
        first:comparison.first,last:comparison.last,retained:true,comparisonRules}}),encoding:'utf8',maxBuffer:8*1024*1024,timeout:30000});
    const elapsedMs=performance.now()-before;
    if(subprocess.status!==0)throw Error(subprocess.stderr||'compiler stopped');
    return {result:JSON.parse(subprocess.stdout),elapsedMs};
  }
  const old=run(6),current=run(7);
  totalMs+=current.elapsedMs;
  assert.deepEqual(old.result.sections.map(shape),r.fields.pathSections.map(shape),'legacy geometry must really match captured');
  assert.deepEqual(old.result.comparison,comparison,'legacy comparison must really match captured');
  const changedGeometry=canon(old.result.sections.map(shape))!==canon(current.result.sections.map(shape));
  const changedComparison=canon(old.result.comparison)!==canon(current.result.comparison);
  segments.push({id:r.id,proofSha256:proof.proofSha256,changedGeometry,changedComparison,gaps:current.result.comparison.gaps??[],
    previousShape:sha(old.result.sections.map(shape)),currentShape:sha(current.result.sections.map(shape)),
    currentComparison:current.result.comparison,elapsedMs:Math.round(current.elapsedMs),
    // Local comparison projection for the separate owner's geometry reproducer.
    // These sections use readback-constructed source metadata, not producer DB
    // revision/provenance; they must never become a delivery.
    projectedSections:current.result.sections});
}
console.log(JSON.stringify({diagnostic:'offline compiler projection; not an owner receipt or new delivery',
  payloadSha256:sha(payload),proofs:proofBySha.size,totalMs:Math.round(totalMs),segments}));
