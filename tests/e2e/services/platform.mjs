import http from "node:http";
import {randomUUID} from 'node:crypto';

const userId = "11111111-1111-4111-8111-111111111111";
const session = "rockingest-e2e-session";
const csrf = "rockingest-e2e-csrf";
const origin = "https://rockingest.topomare.de";
let workspaceSignedOut = false;

function json(response, status, body) {
  response.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  response.end(JSON.stringify(body));
}

function authenticated(request) {
  return !workspaceSignedOut && request.headers.host === "rockingest.topomare.de"
    && request.headers.authorization === undefined
    && request.headers.cookie?.split(";").some(part => part.trim() === `__Host-topomare-session=${session}`);
}

http.createServer(async(request, response) => {
  const url = new URL(request.url ?? "/", "http://platform-api:3200");
  const path = url.pathname;
  console.log(JSON.stringify({ method: request.method, path, host: request.headers.host, origin: request.headers.origin ?? null, hasCookie: !!request.headers.cookie }));
  if (request.headers.host !== "rockingest.topomare.de" || request.headers.authorization !== undefined) {
    return json(response, 400, { error: "invalid_browser_boundary" });
  }
  if (request.method === "GET" && path === "/v1/auth/login") {
    const returnTo = url.searchParams.get("returnTo") ?? "/";
    if (!returnTo.startsWith("/") || returnTo.startsWith("//")) return json(response, 400, { error: "invalid_return_to" });
    workspaceSignedOut = false;
    response.writeHead(302, {
      location: returnTo,
      "cache-control": "no-store",
      "set-cookie": [
        `__Host-topomare-session=${session}; Secure; HttpOnly; SameSite=Lax; Path=/`,
        `__Host-topomare-csrf=${csrf}; Secure; SameSite=Lax; Path=/`
      ]
    });
    return response.end();
  }
  if (!authenticated(request)) {
    const hasKnownCookie=request.headers.cookie?.split(";").some(part=>part.trim()===`__Host-topomare-session=${session}`);
    return json(response, 401, { error: workspaceSignedOut && hasKnownCookie ? "session_signed_out" : "session_required" });
  }
  if(request.method==='POST'&&path==='/v1/integrations/climbing-ingest/approved-delivery-authorizations'){
    if(request.headers.origin!==origin||request.headers['x-topomare-csrf']!==csrf)
      return json(response,403,{error:'csrf_mismatch'});
    const chunks=[];for await(const chunk of request)chunks.push(chunk);
    const body=JSON.parse(Buffer.concat(chunks).toString());
    if(!/^[a-f0-9]{64}$/u.test(body.payloadSha256)||body.destination!=='rockdb')return json(response,400,{error:'invalid_seal'});
    return json(response,201,{schemaVersion:1,contract:'platform.approved-delivery.v1',id:randomUUID(),
      payloadSha256:body.payloadSha256,idempotencyKey:body.idempotencyKey,approvingUserId:userId,
      destination:'rockdb',applicationKey:'climbing-ingest'});
  }
  if (request.method === "GET" && path === "/v1/auth/session") {
    return json(response, 200, { authenticated: true, user: { id: userId, displayName: "E2E Operator" } });
  }
  if (request.method === "GET" && path.startsWith("/v1/integrations/climbing-ingest/") && path.endsWith("-authorization")) {
    const grant = path.slice("/v1/integrations/climbing-ingest/".length, -"-authorization".length);
    const permission = { view: "view", review: "review", operation: "operate", submission: "submit", configuration: "configure" }[grant];
    if (!permission) return json(response, 404, { error: "not_found" });
    return json(response, 200, { schemaVersion: 1, authorized: true, applicationKey: "climbing-ingest",
      permissionKey: `climbing_ingest.${permission}`, topomareUserId: userId, accountStatus: "ACTIVE" });
  }
  if (request.method === "GET" && path === "/v1/auth/hub") {
    response.writeHead(302, { location: origin, "cache-control": "no-store" });
    return response.end();
  }
  if (request.method === "POST" && path.startsWith("/v1/auth/logout")) {
    if (request.headers.origin !== origin || request.headers["x-topomare-csrf"] !== csrf) {
      return json(response, 403, { error: "csrf_mismatch" });
    }
    if (path === "/v1/auth/logout/workspace") {
      // Match Platform's current workspace contract, preserving the invalid
      // opaque cookie so the UI distinguishes deliberate logout from expiry.
      workspaceSignedOut = true;
      return json(response, 200, { logoutUrl: `${origin}/signed-out` });
    }
    response.writeHead(204, { "set-cookie": [
      "__Host-topomare-session=; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=0",
      "__Host-topomare-csrf=; Secure; SameSite=Lax; Path=/; Max-Age=0"
    ] });
    return response.end();
  }
  return json(response, 404, { error: "not_found" });
}).listen(3200, "0.0.0.0");
