import assert from "node:assert/strict";
import { describe, it } from "node:test";
import Fastify from "fastify";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import {
  requireBrowserMutationCsrf,
  topomareBrowserInternals,
  TopomareBrowserError,
  TopomareBrowserUpstream
} from "./topomareBrowser.js";

function createUpstream(fetcher: typeof fetch): TopomareBrowserUpstream {
  return new TopomareBrowserUpstream({
    origin: "https://api.topomare.test",
    browserOrigins: ["https://rockingest.topomare.de"],
    fetcher
  });
}

describe("Topomare climbing-ingest browser boundary", () => {
  it("rejects every alternate browser-origin configuration", () => {
    for (const browserOrigins of [
      ["https://climbing-guide-ingest.example.ts.net"],
      ["https://*.topomare.de"],
      ["https://rockingest.topomare.de", "https://climbing-guide-ingest.example.ts.net"]
    ]) {
      assert.throws(
        () => new TopomareBrowserUpstream({
          origin: "https://api.topomare.test",
          browserOrigins,
          fetcher: async () => new Response(null, { status: 500 })
        }),
        /only its exact canonical public origin/u
      );
    }
  });

  it("binds Host, Origin, cookies and exact CSRF without accepting browser bearer auth", () => {
    const upstream = createUpstream(async () => new Response(null, { status: 500 }));
    const context = upstream.context({
      host: "rockingest.topomare.de",
      origin: "https://rockingest.topomare.de",
      cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf-value",
      "x-topomare-csrf": "csrf-value"
    });
    assert.doesNotThrow(() => requireBrowserMutationCsrf(context));
    assert.equal(
      topomareBrowserInternals.cookieValue(context.cookie, "__Host-topomare-csrf"),
      "csrf-value"
    );

    assert.throws(
      () => upstream.context({ host: "unknown.example" }),
      (error: unknown) => error instanceof TopomareBrowserError && error.code === "untrusted_host"
    );
    assert.throws(
      () => requireBrowserMutationCsrf({ ...context, origin: "https://evil.example" }),
      (error: unknown) => error instanceof TopomareBrowserError && error.code === "invalid_browser_origin"
    );
    assert.throws(
      () => requireBrowserMutationCsrf({
        ...context,
        cookie: `${context.cookie}; __Host-topomare-csrf=duplicate`
      }),
      (error: unknown) => error instanceof TopomareBrowserError && error.code === "csrf_mismatch"
    );
    assert.throws(
      () => requireBrowserMutationCsrf({ ...context, browserAuthorizationPresent: true }),
      (error: unknown) => error instanceof TopomareBrowserError
        && error.code === "browser_authorization_forbidden"
    );
  });

  it("proxies only the eight exact mappings and preserves the browser boundary headers", async () => {
    const requests: Array<{ url: string; init?: RequestInit }> = [];
    const upstream = createUpstream(async (input, init) => {
      requests.push({ url: String(input), ...(init ? { init } : {}) });
      const headers = new Headers({
        "cache-control": "no-store",
        "content-type": "application/json",
        location: "/after-login"
      });
      headers.append("set-cookie", "__Host-topomare-session=session; Secure; HttpOnly; Path=/; SameSite=Lax");
      headers.append("set-cookie", "__Host-topomare-csrf=csrf; Secure; Path=/; SameSite=Lax");
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers });
    });
    const app = Fastify();
    const guardedBodies: unknown[] = [];
    await registerTopomareBrowserRoutes(app, upstream, async (body) => {
      guardedBodies.push(body);
      return (body as { schemaVersion?: unknown } | undefined)?.schemaVersion === 1
        ? '{"canonical":true}'
        : null;
    });

    const response = await app.inject({
      method: "GET",
      url: "/api/v1/catalog/search?q=Serra%20Azul&limit=5",
      headers: {
        host: "rockingest.topomare.de",
        origin: "https://rockingest.topomare.de",
        cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
        "x-topomare-csrf": "csrf",
        authorization: "Bearer browser-value-must-be-stripped"
      }
    });
    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.json(), { ok: true });
    assert.equal(requests[0]?.url, "https://api.topomare.test/v1/catalog/search?q=Serra%20Azul&limit=5");
    const requestHeaders = new Headers(requests[0]?.init?.headers);
    assert.equal(requestHeaders.get("host"), "rockingest.topomare.de");
    assert.equal(requestHeaders.get("origin"), "https://rockingest.topomare.de");
    assert.equal(requestHeaders.get("cookie"), "__Host-topomare-session=session; __Host-topomare-csrf=csrf");
    assert.equal(requestHeaders.get("x-topomare-csrf"), "csrf");
    assert.equal(requestHeaders.get("authorization"), null);
    assert.equal(response.headers["cache-control"], "no-store");
    assert.equal(response.headers.location, "/after-login");
    const responseCookies = response.headers["set-cookie"];
    assert.ok(Array.isArray(responseCookies));
    assert.equal(responseCookies.length, 2);

    const unknownRoute = await app.inject({
      method: "GET",
      url: "/api/v1/catalog/not-allowlisted",
      headers: { host: "rockingest.topomare.de" }
    });
    assert.equal(unknownRoute.statusCode, 404);
    assert.equal(requests.length, 1);

    const receiptedReplay = await app.inject({
      method: "POST",
      url: "/api/v1/catalog/proposals",
      headers: {
        host: "rockingest.topomare.de",
        origin: "https://rockingest.topomare.de",
        cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
        "x-topomare-csrf": "csrf"
      },
      payload: { schemaVersion: 1, attackerAuthored: true }
    });
    assert.equal(receiptedReplay.statusCode, 200);
    assert.deepEqual(guardedBodies, [{ schemaVersion: 1, attackerAuthored: true }]);
    assert.equal(requests.length, 2);
    assert.equal(requests[1]?.init?.body, '{"canonical":true}');

    const deniedProposal = await app.inject({
      method: "POST",
      url: "/api/v1/catalog/proposals",
      headers: {
        host: "rockingest.topomare.de",
        origin: "https://rockingest.topomare.de",
        cookie: "__Host-topomare-session=session; __Host-topomare-csrf=csrf",
        "x-topomare-csrf": "csrf"
      },
      payload: { schemaVersion: 2 }
    });
    assert.equal(deniedProposal.statusCode, 403);
    assert.equal(requests.length, 2);

    const unknownHost = await app.inject({
      method: "GET",
      url: "/api/v1/auth/session",
      headers: { host: "unknown.example" }
    });
    assert.equal(unknownHost.statusCode, 400);
    assert.equal(unknownHost.json().error, "untrusted_host");
    assert.equal(requests.length, 2);
    await app.close();
  });
});
