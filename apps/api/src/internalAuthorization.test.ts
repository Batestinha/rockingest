import assert from "node:assert/strict";
import { describe, it } from "node:test";
import Fastify, { type FastifyRequest } from "fastify";
import {
  hasInternalBearer,
  isInternalMutationRoute,
  registerInternalMutationAuthorization,
  requireInternalBearer
} from "./internalAuthorization.js";

function request(authorization?: string): FastifyRequest {
  return { headers: authorization === undefined ? {} : { authorization } } as FastifyRequest;
}

describe("internal mutation authorization", () => {
  it("accepts only the exact bearer token", () => {
    const token = "internal-token-value-xxxxxxxxxxxxxxxx";
    assert.equal(hasInternalBearer(request(`Bearer ${token}`), token), true);
    assert.equal(hasInternalBearer(request(`Bearer ${token}x`), token), false);
    assert.equal(hasInternalBearer(request("Basic value"), token), false);
    assert.equal(hasInternalBearer(request(), token), false);
  });

  it("rejects absent and mismatched internal credentials", () => {
    const token = "internal-token-value-xxxxxxxxxxxxxxxx";
    assert.throws(() => requireInternalBearer(request(), token), /authorization failed/u);
    assert.throws(() => requireInternalBearer(request("Bearer wrong"), token), /authorization failed/u);
    assert.doesNotThrow(() => requireInternalBearer(request(`Bearer ${token}`), token));
  });

  it("classifies every non-browser API write as internal", () => {
    assert.equal(isInternalMutationRoute("POST", "/api/documents"), true);
    assert.equal(isInternalMutationRoute("DELETE", "/api/web-sources/:id"), true);
    assert.equal(isInternalMutationRoute("GET", "/api/runtime-settings"), false);
    for (const route of [
      "/api/v1/auth/logout",
      "/api/v1/catalog/proposals",
      "/api/review/catalog-proposals/:id/finalize",
      "/api/review/catalog-proposals/:id/submit",
      "/api/admin/model-credentials/openai",
      "/api/admin/model-credentials/openai/revoke"
    ]) {
      assert.equal(isInternalMutationRoute(route.endsWith("openai") ? "PUT" : "POST", route), false);
    }
  });

  it("fails closed without a token and accepts only the exact token", async () => {
    const token = "internal-token-value-xxxxxxxxxxxxxxxx";
    for (const configuredToken of [undefined, token]) {
      const app = Fastify();
      await registerInternalMutationAuthorization(app, configuredToken);
      app.post("/api/documents", async () => ({ ok: true }));
      app.post("/api/v1/auth/logout", async () => ({ ok: true }));

      const absent = await app.inject({ method: "POST", url: "/api/documents" });
      assert.equal(absent.statusCode, configuredToken ? 401 : 503);
      const wrong = await app.inject({
        method: "POST",
        url: "/api/documents",
        headers: { authorization: "Bearer wrong" }
      });
      assert.equal(wrong.statusCode, configuredToken ? 401 : 503);
      const exact = await app.inject({
        method: "POST",
        url: "/api/documents",
        headers: { authorization: `Bearer ${token}` }
      });
      assert.equal(exact.statusCode, configuredToken ? 200 : 503);
      assert.equal((await app.inject({ method: "POST", url: "/api/v1/auth/logout" })).statusCode, 200);
      await app.close();
    }
  });
});
