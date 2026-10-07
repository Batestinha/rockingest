import assert from "node:assert/strict";
import Fastify from "fastify";
import test from "node:test";
import {
  registerWorkspaceFacadeHooks,
  workspaceFacadeRewriteUrl
} from "./workspaceFacade.js";
import { TopomareBrowserError, type TopomareBrowserRequestContext } from "./topomareBrowser.js";

const userId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const webSourceId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const candidateId = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const origin = "https://rockingest.topomare.de";

function platform() {
  const calls: string[] = [];
  return {
    calls,
    context(headers: Record<string, unknown>): TopomareBrowserRequestContext {
      return {
        host: String(headers.host ?? ""),
        expectedOrigin: origin,
        ...(typeof headers.origin === "string" ? { origin: headers.origin } : {}),
        ...(typeof headers.cookie === "string" ? { cookie: headers.cookie } : {}),
        ...(typeof headers["x-topomare-csrf"] === "string" ? { csrf: headers["x-topomare-csrf"] } : {}),
        browserAuthorizationPresent: headers.authorization !== undefined
      };
    },
    async requireSession() {
      calls.push("session");
      return { authenticated: true as const, user: { id: userId, displayName: "Editor" } };
    },
    async requireViewAuthorization() {
      calls.push("view");
      return { topomareUserId: userId } as never;
    },
    async requireReviewAuthorization() {
      calls.push("review");
      return { topomareUserId: userId } as never;
    },
    async requireOperationAuthorization() {
      calls.push("operate");
      return { topomareUserId: userId } as never;
    },
    async requireSubmissionAuthorization() {
      calls.push("submit");
      return { topomareUserId: userId } as never;
    },
    async requireConfigurationAuthorization() {
      calls.push("configure");
      return { topomareUserId: userId } as never;
    }
  };
}

const mutationHeaders = {
  host: "rockingest.topomare.de",
  origin,
  cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
  "x-topomare-csrf": "csrf"
};

test("source workflow status uses the review grant without granting operational access", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  const authorization = platform();
  await registerWorkspaceFacadeHooks(app, {
    platform: authorization,
    database: { async query() { return { rowCount: 0, rows: [] }; }, async connect() { throw new Error("No mutation expected"); } }
  });
  app.get("/api/internal/workspace/workflow-status", async (request) => ({ query: request.query }));
  try {
    const response = await app.inject({ method: "GET", url: `/api/workspace/v1/review/workflow-status?sourceId=${webSourceId}`, headers: mutationHeaders });
    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.json(), { query: { sourceId: webSourceId } });
    assert.deepEqual(authorization.calls, ["session", "review"]);
  } finally { await app.close(); }
});

test("Viewer may read sources but cannot read provider settings", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  const authorization = platform();
  authorization.requireConfigurationAuthorization = async () => {
    authorization.calls.push("configure");
    throw new TopomareBrowserError("central_rejected", "Configuration grant required", 403);
  };
  await registerWorkspaceFacadeHooks(app, {
    platform: authorization,
    database: { async query() { return { rowCount: 0, rows: [] }; }, async connect() { throw new Error("No mutation expected"); } }
  });
  app.get("/api/internal/source-queue", async () => ({ items: [] }));
  app.get("/api/internal/source-settings", async () => ({ readiness: "private" }));
  try {
    const sources = await app.inject({ method: "GET", url: "/api/workspace/v1/source-queue", headers: mutationHeaders });
    assert.equal(sources.statusCode, 200);
    const settings = await app.inject({ method: "GET", url: "/api/workspace/v1/source-settings", headers: mutationHeaders });
    assert.equal(settings.statusCode, 403);
    assert.ok(!settings.body.includes("private"));
    assert.deepEqual(authorization.calls, ["session", "view", "session", "configure"]);
  } finally { await app.close(); }
});

test("rewrites only exact allowlisted workspace paths and exposes admin removal and batch retry", () => {
  const mapped = { method: "GET", url: `/api/workspace/v1/web-sources/${webSourceId}/snapshots?limit=5` };
  assert.equal(
    workspaceFacadeRewriteUrl(mapped),
    `/api/web-sources/${webSourceId}/snapshots?limit=5`
  );
  const deletion = { method: "DELETE", url: `/api/workspace/v1/documents/${webSourceId}` };
  assert.equal(workspaceFacadeRewriteUrl(deletion), deletion.url);
  assert.equal(workspaceFacadeRewriteUrl({method:'POST',url:`/api/workspace/v1/agent-connections/${webSourceId}/disconnect`}),
    `/api/internal/agent-connections/${webSourceId}/disconnect`);
  assert.equal(workspaceFacadeRewriteUrl({method:'DELETE',url:`/api/workspace/v1/agent-connections/${webSourceId}`}),
    `/api/workspace/v1/agent-connections/${webSourceId}`);
  assert.equal(workspaceFacadeRewriteUrl({method:'POST',url:`/api/workspace/v1/agent-connections/${webSourceId}/capability-tiers/maximum/verify`}),
    `/api/internal/agent-connections/${webSourceId}/capability-tiers/maximum/verify`);
  assert.equal(workspaceFacadeRewriteUrl({method:'GET',url:`/api/workspace/v1/agent-connections/${webSourceId}/tests/${candidateId}`}),
    `/api/internal/agent-connections/${webSourceId}/tests/${candidateId}`);
  assert.equal(workspaceFacadeRewriteUrl({method:'POST',url:`/api/workspace/v1/agent-connections/${webSourceId}/login/${candidateId}/cancel`}),
    `/api/internal/agent-connections/${webSourceId}/login/${candidateId}/cancel`);
  assert.equal(workspaceFacadeRewriteUrl({method:"POST",url:`/api/workspace/v1/sources/${webSourceId}/remove`}),
    `/api/internal/sources/${webSourceId}/remove`);
  assert.equal(workspaceFacadeRewriteUrl({method:"POST",url:`/api/workspace/v1/sources/${webSourceId}/batches/${candidateId}/retry`}),
    `/api/internal/sources/${webSourceId}/batches/${candidateId}/retry`);
  assert.equal(workspaceFacadeRewriteUrl({method:"GET",url:"/api/workspace/v1/source-settings"}),
    "/api/internal/source-settings");
  assert.equal(workspaceFacadeRewriteUrl({method:"GET",url:"/api/workspace/v1/source-queue/v2?limit=30"}),
    "/api/internal/source-queue/v2?limit=30");
  const forbiddenQueueMutation={method:"POST",url:"/api/workspace/v1/source-queue/v2"};
  assert.equal(workspaceFacadeRewriteUrl(forbiddenQueueMutation),forbiddenQueueMutation.url);
  assert.equal(workspaceFacadeRewriteUrl({method:'POST',url:`/api/workspace/v1/sources/${webSourceId}/pages/${candidateId}/runtime-review-retry`}),
    `/api/internal/sources/${webSourceId}/pages/${candidateId}/runtime-review-retry`);
  const forbiddenRetry={method:'GET',url:`/api/workspace/v1/sources/${webSourceId}/pages/${candidateId}/runtime-review-retry`};
  assert.equal(workspaceFacadeRewriteUrl(forbiddenRetry),forbiddenRetry.url);
  const raw = { method: "GET", url: "/api/documents" };
  assert.equal(workspaceFacadeRewriteUrl(raw), raw.url);
  assert.equal(
    workspaceFacadeRewriteUrl({ method: "GET", url: "/api/workspace/v1/operations/codex-auth" }),
    "/api/internal/workspace/codex-auth"
  );
  assert.equal(
    workspaceFacadeRewriteUrl({ method: "POST", url: "/api/workspace/v1/operations/codex-auth/sessions" }),
    "/api/internal/workspace/codex-auth/sessions"
  );
});

test("freshly authorizes and audits a successful mutation with the Platform UUID", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  const authorization = platform();
  const auditValues: unknown[][] = [];
  await registerWorkspaceFacadeHooks(app, {
    platform: authorization,
    database: {
      async query(_statement: string, values?: unknown[]) {
        auditValues.push(values ?? []);
        return { rowCount: 1, rows: [{ id: "audit" }] };
      },
      async connect() { throw new Error("upload lease was not expected"); }
    }
  });
  app.post("/api/web-sources", async () => ({ webSource: { id: webSourceId } }));

  const response = await app.inject({
    method: "POST",
    url: "/api/workspace/v1/web-sources",
    headers: mutationHeaders,
    payload: { startUrl: "https://example.test" }
  });
  assert.equal(response.statusCode, 200);
  assert.deepEqual(authorization.calls, ["session", "operate"]);
  assert.equal(auditValues.length, 1);
  assert.equal(auditValues[0]?.[0], userId);
  assert.equal(auditValues[0]?.[1], "web_source.create");
  assert.equal(auditValues[0]?.[3], webSourceId);
  await app.close();
});

test("rejects browser-authored reviewer identity before a review handler runs", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  let handled = false;
  await registerWorkspaceFacadeHooks(app, {
    platform: platform(),
    database: {
      async query() { return { rowCount: 1, rows: [{ id: "audit" }] }; },
      async connect() { throw new Error("unexpected"); }
    }
  });
  app.post("/api/candidates/:id/review", async () => {
    handled = true;
    return { ok: true };
  });
  const response = await app.inject({
    method: "POST",
    url: `/api/workspace/v1/candidates/${candidateId}/review`,
    headers: mutationHeaders,
    payload: { decision: "rejected", reviewerName: "Forged reviewer" }
  });
  assert.equal(response.statusCode, 400);
  assert.equal(response.json().error, "forged_identity");
  assert.equal(handled, false);
  await app.close();
});

test("fails a second browser upload closed when the global upload lease is held", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  let released = false;
  await registerWorkspaceFacadeHooks(app, {
    platform: platform(),
    database: {
      async query() { return { rowCount: 1, rows: [{ id: "audit" }] }; },
      async connect() {
        return {
          async query() { return { rowCount: 1, rows: [{ acquired: false }] }; },
          release() { released = true; }
        };
      }
    }
  });
  app.post("/api/documents", async () => ({ unexpected: true }));
  const response = await app.inject({
    method: "POST",
    url: "/api/workspace/v1/documents",
    headers: mutationHeaders,
    payload: "irrelevant"
  });
  assert.equal(response.statusCode, 409);
  assert.equal(response.json().error, "upload_already_active");
  assert.equal(released, true);
  await app.close();
});

test("rewrites raw evidence URLs in JSON responses back into the façade", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  await registerWorkspaceFacadeHooks(app, {
    platform: platform(),
    database: {
      async query() { return { rowCount: 1, rows: [{ id: "audit" }] }; },
      async connect() { throw new Error("unexpected"); }
    }
  });
  app.get("/api/candidates/:id", async () => ({
    candidate: { imageUrl: `/api/source-pages/${webSourceId}/image` }
  }));
  const response = await app.inject({
    method: "GET",
    url: `/api/workspace/v1/candidates/${candidateId}`,
    headers: { host: "rockingest.topomare.de" }
  });
  assert.equal(response.statusCode, 200);
  assert.equal(
    response.json().candidate.imageUrl,
    `/api/workspace/v1/source-pages/${webSourceId}/image`
  );
  await app.close();
});

test("evidence boundary preserves sealed bytes and permits only exact revision and snapshot reads", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl });
  await registerWorkspaceFacadeHooks(app, { platform: platform(), database: {
    async query() { return { rowCount: 1, rows: [{ id: "audit" }] }; }, async connect() { throw new Error("unexpected"); }
  } });
  const sealed = { envelope: { imageUrl: `/api/source-pages/${webSourceId}/image`, sourceWording: `Literal /api/review/source-pages/${candidateId}/image`, citation: { imageUrl: `/api/source-pages/${webSourceId}/image` } } };
  app.get("/api/internal/evidence/subjects/:id/publications/:snapshotId", async () => sealed);
  const response = await app.inject({ method: "GET", url: `/api/workspace/v1/evidence/subjects/${candidateId}/publications/${webSourceId}`, headers: mutationHeaders });
  assert.equal(response.statusCode, 200);
  assert.equal(response.body, JSON.stringify(sealed));
  const revision = { method: "GET", url: `/api/workspace/v1/evidence/subjects/${candidateId}/revisions/12` };
  assert.equal(workspaceFacadeRewriteUrl(revision), `/api/internal/evidence/subjects/${candidateId}/revisions/12`);
  for (const url of [`/api/workspace/v1/evidence/subjects/${candidateId}/revisions/0`, `/api/workspace/v1/evidence/subjects/${candidateId}/revisions/12extra`, "/api/workspace/v1/internal/v1/catalog-source", "/api/workspace/v1/catalog/proposals", "/api/v2/catalog/proposals"]) {
    const request = { method: "POST", url }; assert.equal(workspaceFacadeRewriteUrl(request), url);
  }
  await app.close();
});

test("subject actions use fresh review authority and reject missing CSRF", async () => {
  const app = Fastify({ rewriteUrl: workspaceFacadeRewriteUrl }); const authorization = platform();
  const handled: string[] = []; const auditValues: unknown[][] = [];
  await registerWorkspaceFacadeHooks(app, { platform: authorization, database: {
    async query(_sql: string, values?: unknown[]) { auditValues.push(values ?? []); return { rowCount: 1, rows: [{ id: "audit" }] }; }, async connect() { throw new Error("unexpected"); }
  } });
  for (const action of ["stamps", "publication-preview", "publications", "geographic-features"]) app.post(`/api/internal/evidence/subjects/:id/${action}`, async () => { handled.push(action); return { ok: true }; });
  for (const action of ["stamps", "publication-preview", "publications", "geographic-features"]) {
    authorization.calls.length = 0;
    const response = await app.inject({ method: "POST", url: `/api/workspace/v1/evidence/subjects/${candidateId}/${action}`, headers: mutationHeaders, payload: { requestId: webSourceId } });
    assert.equal(response.statusCode, 200, response.body);
    assert.deepEqual(authorization.calls, ["session", "review"]);
    const { "x-topomare-csrf": csrf, ...withoutCsrf } = mutationHeaders;
    const rejected = await app.inject({ method: "POST", url: `/api/workspace/v1/evidence/subjects/${candidateId}/${action}`, headers: withoutCsrf, payload: {} });
    assert.equal(rejected.statusCode, 403, rejected.body);
  }
  assert.equal(handled.length, 4);
  assert.equal(auditValues.length, 4);
  assert.ok(auditValues.every((values) => values[0] === userId));
  await app.close();
});
