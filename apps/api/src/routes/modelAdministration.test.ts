import assert from "node:assert/strict";
import Fastify, { LogController } from "fastify";
import type { IncomingHttpHeaders } from "node:http";
import { afterEach, test } from "node:test";
import type { ModelBudgetStore } from "../modelBudgetStore.js";
import type { ModelCredentialService } from "../modelCredentialService.js";
import {
  TOPOMARE_CSRF_COOKIE,
  TOPOMARE_CSRF_HEADER,
  TopomareBrowserError,
  type TopomareBrowserRequestContext,
  type TopomareBrowserUpstream
} from "../topomareBrowser.js";
import { registerModelAdministrationRoutes } from "./modelAdministration.js";

const actorUserId = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const apps: ReturnType<typeof Fastify>[] = [];

afterEach(async () => {
  await Promise.all(apps.splice(0).map((app) => app.close()));
});

function platform(input: { authorize?: boolean } = {}): TopomareBrowserUpstream {
  return {
    context(headers: IncomingHttpHeaders): TopomareBrowserRequestContext {
      const origin = typeof headers.origin === "string" ? headers.origin : undefined;
      const cookie = typeof headers.cookie === "string" ? headers.cookie : undefined;
      const csrf = typeof headers[TOPOMARE_CSRF_HEADER] === "string"
        ? headers[TOPOMARE_CSRF_HEADER]
        : undefined;
      return {
        host: String(headers.host ?? ""),
        expectedOrigin: "https://rockingest.topomare.de",
        ...(origin === undefined ? {} : { origin }),
        ...(cookie === undefined ? {} : { cookie }),
        ...(csrf === undefined ? {} : { csrf }),
        browserAuthorizationPresent: headers.authorization !== undefined
      };
    },
    async requireConfigurationAuthorization() {
      if (input.authorize === false) {
        throw new TopomareBrowserError("central_rejected", "Platform denied configuration.", 403);
      }
      return {
        schemaVersion: 1,
        authorized: true,
        applicationKey: "climbing-ingest",
        permissionKey: "climbing_ingest.configure",
        topomareUserId: actorUserId,
        accountStatus: "ACTIVE"
      };
    }
  } as unknown as TopomareBrowserUpstream;
}

async function build(input: {
  authorize?: boolean;
  rotate?: (actor: string, key: string) => Promise<Record<string, unknown>>;
}) {
  const app = Fastify({
    logger: false,
    logController: new LogController({ disableRequestLogging: true })
  });
  apps.push(app);
  const credentials = {
    state: async () => ({ provider: "openai", configured: false }),
    rotate: input.rotate ?? (async () => ({ provider: "openai", configured: true })),
    revoke: async () => ({ provider: "openai", configured: false, paused: true })
  } as unknown as ModelCredentialService;
  const budget = {
    summary: async () => ({ timezone: "Europe/Lisbon", daily: {}, monthly: {} })
  } as unknown as ModelBudgetStore;
  await registerModelAdministrationRoutes(app, {
    platform: platform(input.authorize === undefined ? {} : { authorize: input.authorize }),
    credentials,
    budget
  });
  return app;
}

const mutationHeaders = {
  host: "rockingest.topomare.de",
  origin: "https://rockingest.topomare.de",
  cookie: `${TOPOMARE_CSRF_COOKIE}=one-time-csrf`,
  [TOPOMARE_CSRF_HEADER]: "one-time-csrf",
  "content-type": "application/json"
};

test("model credential rotation rechecks the opaque Platform grant and treats the key as write-only", async () => {
  const plaintext = `sk-${"x".repeat(48)}`;
  let observed: [string, string] | undefined;
  const app = await build({
    rotate: async (actor, key) => {
      observed = [actor, key];
      return { provider: "openai", configured: true, fingerprint: "sha256:0123456789abcdef" };
    }
  });
  const response = await app.inject({
    method: "PUT",
    url: "/api/admin/model-credentials/openai",
    headers: mutationHeaders,
    payload: { apiKey: plaintext }
  });

  assert.equal(response.statusCode, 200);
  assert.deepEqual(observed, [actorUserId, plaintext]);
  assert.doesNotMatch(response.body, new RegExp(plaintext));
  assert.equal(response.headers["cache-control"], "no-store");
});

test("credential mutations fail closed on CSRF, bearer, invalid input, and denied grants without reflecting plaintext", async () => {
  const plaintext = "secret with spaces that must never be reflected";
  let rotations = 0;
  const app = await build({
    rotate: async () => {
      rotations += 1;
      return {};
    }
  });
  const rejectedHeaders = [
    { ...mutationHeaders, [TOPOMARE_CSRF_HEADER]: "wrong" },
    { ...mutationHeaders, authorization: "Bearer forbidden" }
  ];
  for (const [index, headers] of rejectedHeaders.entries()) {
    const response = await app.inject({
      method: "PUT", url: "/api/admin/model-credentials/openai", headers,
      payload: { apiKey: `sk-${"x".repeat(48)}` }
    });
    assert.equal(response.statusCode, index === 1 ? 400 : 403);
  }
  const invalid = await app.inject({
    method: "PUT", url: "/api/admin/model-credentials/openai",
    headers: mutationHeaders, payload: { apiKey: plaintext }
  });
  assert.equal(invalid.statusCode, 400);
  assert.doesNotMatch(invalid.body, new RegExp(plaintext));
  assert.equal(rotations, 0);

  const denied = await build({ authorize: false, rotate: async () => { rotations += 1; return {}; } });
  const deniedResponse = await denied.inject({
    method: "PUT", url: "/api/admin/model-credentials/openai",
    headers: mutationHeaders, payload: { apiKey: `sk-${"x".repeat(48)}` }
  });
  assert.equal(deniedResponse.statusCode, 403);
  assert.equal(rotations, 0);
});

test("credential state and budget reads require the Platform configuration grant", async () => {
  const app = await build({ authorize: false });
  for (const url of ["/api/admin/model-credentials/openai", "/api/admin/model-budget"]) {
    const response = await app.inject({ method: "GET", url, headers: { host: "rockingest.topomare.de" } });
    assert.equal(response.statusCode, 403);
    assert.equal(response.headers["cache-control"], "no-store");
  }
});
