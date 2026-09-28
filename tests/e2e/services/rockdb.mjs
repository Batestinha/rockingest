import { createHash } from "node:crypto";
import http from "node:http";
import { ClimbingIngestCatalogEnvelopeSchema } from "../../../apps/api/dist/rockdbProposalContract.js";
import { canonicalJson } from "../../../apps/api/dist/rockdb-contract/canonical-json.js";

const userId = "11111111-1111-4111-8111-111111111111";
const boulderId = "44444444-4444-4444-8444-444444444444";
const accepted = new Map();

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
