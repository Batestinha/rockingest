import assert from "node:assert/strict";
import { describe, it } from "node:test";
import Fastify from "fastify";
import type { CatalogPublicationService } from "../catalogPublication.js";
import { registerCatalogPublicationRoutes } from "./catalogPublications.js";

const proposalId = "11111111-1111-4111-8111-111111111111";

describe("Catalog publication route", () => {
  it("fails closed when the central Catalog is not configured", async () => {
    const app = Fastify();
    await registerCatalogPublicationRoutes(app, undefined);
    const response = await app.inject({
      method: "POST",
      url: `/api/codex/candidate-decision-proposals/${proposalId}/catalog-proposal`,
      headers: { authorization: "Bearer reviewer-token" },
      payload: { selection: { visibility: "MEMBERS" } }
    });
    assert.equal(response.statusCode, 503);
    assert.equal(response.json().error, "catalog_not_configured");
    await app.close();
  });

  it("requires and forwards the caller bearer identity without persisting it", async () => {
    const calls: unknown[][] = [];
    const service = {
      async submit(...args: unknown[]) {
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
    await registerCatalogPublicationRoutes(app, service);

    const missingAuth = await app.inject({
      method: "POST",
      url: `/api/codex/candidate-decision-proposals/${proposalId}/catalog-proposal`,
      payload: { selection: { visibility: "MEMBERS" } }
    });
    assert.equal(missingAuth.statusCode, 401);

    const wrongScheme = await app.inject({
      method: "POST",
      url: `/api/codex/candidate-decision-proposals/${proposalId}/catalog-proposal`,
      headers: { authorization: "Basic reviewer-token" },
      payload: { selection: { visibility: "MEMBERS" } }
    });
    assert.equal(wrongScheme.statusCode, 401);

    const response = await app.inject({
      method: "POST",
      url: `/api/codex/candidate-decision-proposals/${proposalId}/catalog-proposal`,
      headers: { authorization: "Bearer reviewer-token" },
      payload: { selection: { visibility: "MEMBERS" } }
    });
    assert.equal(response.statusCode, 201);
    assert.deepEqual(calls, [[
      proposalId,
      { selection: { visibility: "MEMBERS" } },
      "Bearer reviewer-token"
    ]]);
    await app.close();
  });
});
