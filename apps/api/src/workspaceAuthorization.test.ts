import assert from "node:assert/strict";
import test from "node:test";
import {
  authorizeWorkspaceRequest,
  type WorkspacePlatformAuthorization
} from "./workspaceAuthorization.js";
import {
  TOPOMARE_CSRF_COOKIE,
  TOPOMARE_CSRF_HEADER,
  TopomareBrowserError,
  type TopomareBrowserRequestContext
} from "./topomareBrowser.js";

const userId = "11111111-1111-4111-8111-111111111111";

function platform(input: {
  projectedUserId?: string;
  calls?: string[];
} = {}): WorkspacePlatformAuthorization {
  const calls = input.calls ?? [];
  const context: TopomareBrowserRequestContext = {
    host: "rockingest.topomare.de",
    expectedOrigin: "https://rockingest.topomare.de",
    origin: "https://rockingest.topomare.de",
    cookie: `${TOPOMARE_CSRF_COOKIE}=csrf-value`,
    csrf: "csrf-value",
    browserAuthorizationPresent: false
  };
  const projection = (permissionKey: string) => ({
    schemaVersion: 1 as const,
    authorized: true as const,
    applicationKey: "climbing-ingest" as const,
    permissionKey,
    topomareUserId: input.projectedUserId ?? userId,
    accountStatus: "ACTIVE" as const
  });
  return {
    context() {
      calls.push("context");
      return context;
    },
    async requireSession() {
      calls.push("session");
      return { authenticated: true as const, user: { id: userId, displayName: "Editor" } };
    },
    async requireViewAuthorization() {
      calls.push("view");
      return projection("climbing_ingest.view") as never;
    },
    async requireReviewAuthorization() {
      calls.push("review");
      return projection("climbing_ingest.review") as never;
    },
    async requireOperationAuthorization() {
      calls.push("operate");
      return projection("climbing_ingest.operate") as never;
    },
    async requireSubmissionAuthorization() {
      calls.push("submit");
      return projection("climbing_ingest.submit") as never;
    },
    async requireConfigurationAuthorization() {
      calls.push("configure");
      return projection("climbing_ingest.configure") as never;
    }
  };
}

test("authorizes a fresh operation projection and derives the actor from Platform", async () => {
  const calls: string[] = [];
  const authorization = await authorizeWorkspaceRequest(platform({ calls }), {
    host: "rockingest.topomare.de",
    origin: "https://rockingest.topomare.de",
    cookie: `${TOPOMARE_CSRF_COOKIE}=csrf-value`,
    [TOPOMARE_CSRF_HEADER]: "csrf-value"
  }, { permission: "operate", mutation: true });

  assert.deepEqual(calls, ["context", "session", "operate"]);
  assert.deepEqual(authorization.actor, { topomareUserId: userId, displayName: "Editor" });
});

test("authorizes read with only the view projection", async () => {
  const calls: string[] = [];
  const authorization = await authorizeWorkspaceRequest(platform({ calls }), {
    host: "rockingest.topomare.de"
  }, { permission: "read", mutation: false });
  assert.deepEqual(calls, ["context", "session", "view"]);
  assert.equal(authorization.permission, "read");
  assert.equal(authorization.actor.topomareUserId, userId);
});

test("rejects a projection UUID that differs from the authenticated session", async () => {
  await assert.rejects(
    authorizeWorkspaceRequest(platform({
      projectedUserId: "22222222-2222-4222-8222-222222222222"
    }), { host: "rockingest.topomare.de" }, { permission: "review", mutation: false }),
    (error: unknown) => error instanceof TopomareBrowserError
      && error.code === "identity_projection_mismatch"
      && error.statusCode === 502
  );
});

test("rejects browser bearer credentials before contacting Platform", async () => {
  const calls: string[] = [];
  const upstream = platform({ calls });
  upstream.context = () => ({
    host: "rockingest.topomare.de",
    expectedOrigin: "https://rockingest.topomare.de",
    browserAuthorizationPresent: true
  });
  await assert.rejects(
    authorizeWorkspaceRequest(upstream, {
      host: "rockingest.topomare.de",
      authorization: "Bearer forged"
    }, { permission: "review", mutation: false }),
    (error: unknown) => error instanceof TopomareBrowserError
      && error.code === "browser_authorization_forbidden"
  );
  assert.deepEqual(calls, []);
});

test("requires exact origin and matching CSRF for mutations", async () => {
  const upstream = platform();
  upstream.context = () => ({
    host: "rockingest.topomare.de",
    expectedOrigin: "https://rockingest.topomare.de",
    origin: "https://evil.example",
    cookie: `${TOPOMARE_CSRF_COOKIE}=csrf-value`,
    csrf: "csrf-value",
    browserAuthorizationPresent: false
  });
  await assert.rejects(
    authorizeWorkspaceRequest(upstream, { host: "rockingest.topomare.de" }, {
      permission: "operate",
      mutation: true
    }),
    (error: unknown) => error instanceof TopomareBrowserError
      && error.code === "invalid_browser_origin"
  );
});
