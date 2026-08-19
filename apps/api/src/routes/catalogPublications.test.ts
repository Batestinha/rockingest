import assert from "node:assert/strict";
import { describe, it } from "node:test";
import Fastify from "fastify";
import type { CatalogPublicationService } from "../catalogPublication.js";
import {
  requireBrowserMutationCsrf,
  type TopomareBrowserRequestContext,
  TopomareBrowserUpstream
} from "../topomareBrowser.js";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_test";
process.env.TOPOMARE_API_ORIGIN ??= "https://api.topomare.test";
process.env.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN ??= "https://ingest.example-tailnet.ts.net";

const { registerCatalogPublicationRoutes } = await import("./catalogPublications.js");

const proposalId = "11111111-1111-4111-8111-111111111111";

function upstream(): TopomareBrowserUpstream {
  return new TopomareBrowserUpstream({
    origin: "https://api.topomare.test",
    browserOrigins: ["https://rockingest.topomare.de", "https://ingest.example-tailnet.ts.net"],
    fetcher: async () => new Response(null, { status: 500 })
  });
}

describe("Catalog publication route", () => {
  it("accepts only the host-bound session and exact Origin/CSRF mutation context", async () => {
    const calls: unknown[][] = [];
    const service = {
      async submit(...args: unknown[]) {
        const context = args[2] as TopomareBrowserRequestContext;
        requireBrowserMutationCsrf(context);
        calls.push(args);
        return {
          snapshotId: "33333333-3333-4333-8333-333333333333",
          centralProposalId: "44444444-4444-4444-8444-444444444444",
          centralState: "SUBMITTED",
          envelopeSha256: "a".repeat(64),
          replayed: false
        };
      }
    } as unknown as CatalogPublicationService;
    const app = Fastify();
    await registerCatalogPublicationRoutes(app, service, upstream());
    const url = `/api/review/catalog-proposals/${proposalId}/submit`;
    const payload = { selection: { visibility: "MEMBERS" } };

    const unknownHost = await app.inject({ method: "POST", url, payload });
    assert.equal(unknownHost.statusCode, 400);
    assert.equal(unknownHost.json().error, "untrusted_host");

    const missingCsrf = await app.inject({
      method: "POST",
      url,
      headers: { host: "rockingest.topomare.de", origin: "https://rockingest.topomare.de" },
      payload
    });
    assert.equal(missingCsrf.statusCode, 403);
    assert.equal(missingCsrf.json().error, "csrf_mismatch");

    const browserBearer = await app.inject({
      method: "POST",
      url,
      headers: {
        host: "rockingest.topomare.de",
        origin: "https://rockingest.topomare.de",
        cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
        "x-topomare-csrf": "csrf",
        authorization: "Bearer forbidden"
      },
      payload
    });
    assert.equal(browserBearer.statusCode, 400);
    assert.equal(browserBearer.json().error, "browser_authorization_forbidden");

    const response = await app.inject({
      method: "POST",
      url,
      headers: {
        host: "rockingest.topomare.de",
        origin: "https://rockingest.topomare.de",
        cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
        "x-topomare-csrf": "csrf"
      },
      payload
    });
    assert.equal(response.statusCode, 201);
    assert.equal(calls.length, 1);
    assert.equal(calls[0]?.[0], proposalId);
    assert.deepEqual(calls[0]?.[1], payload);
    assert.deepEqual(calls[0]?.[2], {
      host: "rockingest.topomare.de",
      expectedOrigin: "https://rockingest.topomare.de",
      origin: "https://rockingest.topomare.de",
      cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
      csrf: "csrf",
      browserAuthorizationPresent: false
    });
    await app.close();
  });
});
