import { createHash } from "node:crypto";
import http from "node:http";
import {readFileSync} from 'node:fs';
import {ApprovedFactsEnvelopeSchema} from '@topomare/rockingest-core';
import { ClimbingIngestCatalogEnvelopeSchema } from "../../../apps/api/dist/rockdbProposalContract.js";
import { canonicalJson } from "../../../apps/api/dist/rockdb-contract/canonical-json.js";

const userId = "11111111-1111-4111-8111-111111111111";
const boulderId = "44444444-4444-4444-8444-444444444444";
const accepted = new Map();
const copied=new Map(),deliveries=new Map();
const digest=value=>createHash('sha256').update(value).digest('hex');
const token=name=>readFileSync(`/run/secrets/${name}`,'utf8').trim();

function json(response, status, body) {
  response.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  response.end(JSON.stringify(body));
}

function browserSession(request, mutation = false) {
  const cookie = request.headers.cookie?.split(";").map(part => part.trim()) ?? [];
  return request.headers.host === "rockingest.topomare.de"
    && request.headers.authorization === undefined
    && cookie.includes("__Host-topomare-session=rockingest-e2e-session")
    && (!mutation || (request.headers.origin === "https://rockingest.topomare.de"
      && request.headers["x-topomare-csrf"] === "rockingest-e2e-csrf"
      && cookie.includes("__Host-topomare-csrf=rockingest-e2e-csrf")));
}

function receiptId(hash) {
  const hex = hash.slice(0, 32);
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-4${hex.slice(13, 16)}-8${hex.slice(17, 20)}-${hex.slice(20, 32)}`;
}

async function readJson(request) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > 1024 * 1024) throw new Error("proposal_too_large");
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

http.createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://rockdb-api:3200");
  console.log(JSON.stringify({ method: request.method, path: url.pathname, host: request.headers.host }));
  const mutation = request.method === "POST";
  if(request.method==='GET'&&url.pathname==='/__state')return json(response,200,{copied:[...copied.keys()],deliveries:[...deliveries.values()]});
  if(mutation&&url.pathname==='/v1/catalog/approved-deliveries'){
    if(request.headers.authorization!==`Bearer ${token('approved-delivery')}`)return json(response,403,{error:'service_token_required'});
    const body=await readJson(request),payload=ApprovedFactsEnvelopeSchema.parse(body.payload);
    if(body.contract!=='catalog.approved-delivery.v1'||payload.submittedByUserId!==userId||!copied.get(payload.sourceDocumentId)?.receipt)
      return json(response,422,{error:'unbound_delivery'});
    const hash=digest(canonicalJson(payload)),previous=deliveries.get(payload.idempotencyKey);
    if(previous&&previous.payloadSha256!==hash)return json(response,409,{error:'idempotency_conflict'});
    const receipt={id:receiptId(hash),payloadSha256:hash,idempotencyKey:payload.idempotencyKey};
    deliveries.set(payload.idempotencyKey,{...receipt,submittedByUserId:payload.submittedByUserId,factCount:payload.facts.length});
    return json(response,previous?200:201,receipt);
  }
  if (!browserSession(request, mutation)) return json(response, 403, { error: "browser_boundary_rejected" });
  if (request.method === "GET" && url.pathname === "/v2/catalog/search") {
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    const results = q.length < 2 || !"test boulder".includes(q) ? [] : [{
      id: boulderId, entityKind: "PLACE", placeKind: "BOULDER", name: "Test Boulder", ancestors: [],
      visibility: "PUBLIC", version: 1, updatedAt: "2026-09-01T00:00:00.000Z", rank: 1
    }];
    return json(response, 200, { results, total: results.length,
      limit: Number(url.searchParams.get("limit") ?? 20), offset: Number(url.searchParams.get("offset") ?? 0) });
  }
  if (request.method === "POST" && url.pathname === "/v1/catalog/proposals") {
    let body;
    try { body = await readJson(request); } catch { return json(response, 400, { error: "invalid_json" }); }
    const parsed = ClimbingIngestCatalogEnvelopeSchema.safeParse(body);
    if (!parsed.success || parsed.data.submittedByUserId !== userId) {
      return json(response, 422, { error: "strict_v1_rejected" });
    }
    const hash = createHash("sha256").update(canonicalJson(parsed.data)).digest("hex");
    const id = receiptId(hash);
    const created = !accepted.has(parsed.data.idempotencyKey);
    const previous = accepted.get(parsed.data.idempotencyKey);
    if (previous && previous !== hash) return json(response, 409, { error: "idempotency_conflict" });
    accepted.set(parsed.data.idempotencyKey, hash);
    console.log(JSON.stringify({ accepted: id, submittedByUserId: parsed.data.submittedByUserId, payloadSha256: hash }));
    return json(response, created ? 201 : 200, { id, state: "SUBMITTED", payloadSha256: hash, created });
  }
  return json(response, 404, { error: "not_found" });
}).listen(3200, "0.0.0.0");

http.createServer(async(request,response)=>{
  try{
    if(request.headers.authorization!==`Bearer ${token('source-copy')}`)return json(response,403,{error:'service_token_required'});
    const match=/^\/v1\/source-copies\/([a-f0-9-]{36})(?:\/(complete)|\/chunks\/(\d+))?$/u.exec(request.url??'');
    if(!match)return json(response,404,{error:'not_found'});
    const id=match[1];let row=copied.get(id);
    if(request.method==='POST'&&!match[2]){
      const input=await readJson(request);
      if(input.sourceDocumentId!==id)return json(response,400,{error:'source_mismatch'});
      if(row&&(row.sha256!==input.sha256||row.sizeBytes!==input.sizeBytes))return json(response,409,{error:'immutable_identity_conflict'});
      if(!row){row={...input,parts:[],offset:0,receipt:null};copied.set(id,row);}
    }else if(request.method==='PUT'&&row){
      if(Number(match[3])!==row.offset)return json(response,409,{error:'offset_mismatch'});
      const chunks=[];for await(const chunk of request)chunks.push(chunk);const bytes=Buffer.concat(chunks);
      if(bytes.length>1048576||digest(bytes)!==request.headers['x-chunk-sha256'])return json(response,422,{error:'chunk_hash_mismatch'});
      row.parts.push(bytes);row.offset+=bytes.length;
    }else if(request.method==='POST'&&match[2]&&row){
      if(row.offset!==row.sizeBytes||digest(Buffer.concat(row.parts))!==row.sha256)return json(response,422,{error:'source_hash_mismatch'});
      const unsigned={contract:'topomare.rockdb.source-copy.v1',sourceDocumentId:id,sha256:row.sha256,sizeBytes:row.sizeBytes,
        objectKey:`source-copies/objects/${row.sha256}`,verifiedAt:new Date().toISOString()};
      row.receipt={...unsigned,receiptSha256:digest(canonicalJson(unsigned))};
      return json(response,200,row.receipt);
    }else return json(response,404,{error:'upload_not_found'});
    return json(response,200,{offset:row.offset,complete:!!row.receipt,receipt:row.receipt});
  }catch(error){console.error('Source-copy fixture rejected request:',error.message);json(response,400,{error:'fixture_request_invalid'});}
}).listen(3201,'0.0.0.0');
