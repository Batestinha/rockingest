import assert from "node:assert/strict";
import { createServer } from "node:http";
import { describe, it } from "node:test";
import Fastify from "fastify";
import { registerTopomareBrowserRoutes } from "./routes/topomareBrowser.js";
import {
  PLATFORM_INTERNAL_API_ORIGIN,
  projectTopomareBrowserSession,
  ROCKDB_INTERNAL_API_ORIGIN,
  requireBrowserMutationCsrf,
  topomareBrowserInternals,
  TopomareBrowserError,
  TopomareBrowserUpstream
} from "./topomareBrowser.js";

function createUpstream(fetcher: typeof fetch, provider: "platform" | "rockdb" = "platform"): TopomareBrowserUpstream {
  return new TopomareBrowserUpstream({
    provider,
    origin: provider === "platform" ? "https://platform.topomare.test" : "https://rockdb.topomare.test",
    browserOrigins: ["https://rockingest.topomare.de"],
    fetcher
  });
}

describe("Topomare climbing-ingest browser boundary", () => {
  it("allows one exact owner review lookup without exposing curator routes to the browser", async () => {
    const received: string[] = [];
    const fetcher: typeof fetch = async input => { received.push(String(input)); return Response.json({ ok: true }); };
    const rockdb = createUpstream(fetcher, "rockdb"), platform = createUpstream(fetcher, "platform");
    const headers = { host: "rockingest.topomare.de", cookie: "__Host-topomare-session=exact" };
    const path = "/v2/catalog/review/proposals/10000000-0000-4000-8000-000000000001", context = rockdb.context(headers);
    await rockdb.fetch({ method: "GET", pathAndQuery: path, context });
    for (const pathAndQuery of [path + "/accept", path + "?include=all", path + "/", path + "#fragment", path.replace("10000000", "invalid"), "/v2/catalog/review/proposals"]) {
      await assert.rejects(rockdb.fetch({ method: "GET", pathAndQuery, context }));
    }
    await assert.rejects(rockdb.fetch({ method: "POST", pathAndQuery: path, context }));
    await assert.rejects(platform.fetch({ method: "GET", pathAndQuery: path, context }));
    const app = Fastify();
    try {
      await registerTopomareBrowserRoutes(app, { platform, rockdb }, async () => null);
      for (const prefix of ["/api/v1/catalog/review/proposals/", "/api/v2/catalog/review/proposals/"]) {
        assert.equal((await app.inject({ method: "GET", url: prefix + path.split("/").at(-1), headers })).statusCode, 404);
      }
      assert.deepEqual(received, ["https://rockdb.topomare.test" + path]);
    } finally { await app.close(); }
  });
  it("allows fixed V2 publication transport only through sealed services", async () => {
    const received: Array<{ url: string; headers: Headers }> = [];
    const rockdb = createUpstream(async (input, init) => { received.push({ url: String(input), headers: new Headers(init?.headers) }); return Response.json({ ok: true }); }, "rockdb");
    const headers = { host: "rockingest.topomare.de", origin: "https://rockingest.topomare.de", cookie: "__Host-topomare-session=exact; __Host-topomare-csrf=csrf", "x-topomare-csrf": "csrf" };
    const context = rockdb.context(headers);
    await rockdb.fetch({ method: "GET", pathAndQuery: "/v2/catalog/capabilities", context });
    await rockdb.fetch({ method: "POST", pathAndQuery: "/v2/catalog/proposals", context, body: "{}", contentType: "application/json" });
    assert.equal(received.length, 2);
    assert.ok(received.every((call) => call.headers.get("cookie") === headers.cookie && call.headers.get("authorization") === null));
    await assert.rejects(rockdb.fetch({ method: "POST", pathAndQuery: "/v2/catalog/proposals/extra", context, body: "{}", contentType: "application/json" }));
    const app = Fastify();
    await registerTopomareBrowserRoutes(app, { platform: createUpstream(fetch), rockdb }, async () => null);
    try {
      for (const url of ["/api/v2/catalog/proposals", "/api/v2/catalog/capabilities"]) assert.equal((await app.inject({ method: "POST", url, headers, payload: {} })).statusCode, 404);
      assert.equal(received.length, 2);
    } finally { await app.close(); }
  });
  it("relays Hub navigation and shared logout, guards CSRF, and keeps notifications private", async () => {
    const calls: string[] = [];
    const platform = createUpstream(async (input) => {
      const path = new URL(String(input)).pathname;
      calls.push(path);
      if (path.endsWith("/hub")) return new Response(null, { status: 302, headers: { location: "https://hub.topomare.test/" } });
      if (path.endsWith("/session")) return Response.json({ code: "session_signed_out" }, { status: 401 });
      return Response.json({ logoutUrl: "https://auth.topomare.test/realms/test/protocol/openid-connect/logout?client_id=test" });
    });
    const app = Fastify();
    await registerTopomareBrowserRoutes(app, { platform, rockdb: createUpstream(fetch, "rockdb") }, async () => null);
    try {
      const headers = { host: "rockingest.topomare.de", origin: "https://rockingest.topomare.de", cookie: "__Host-topomare-session=test; __Host-topomare-csrf=csrf" };
      const hub = await app.inject({ url: "/api/v1/auth/hub", headers });
      assert.equal(hub.statusCode, 302);
      assert.equal(hub.headers.location, "https://hub.topomare.test/");
      assert.equal((await app.inject({ method: "POST", url: "/api/v1/auth/logout/workspace", headers })).statusCode, 403);
      const logout = await app.inject({ method: "POST", url: "/api/v1/auth/logout/workspace", headers: { ...headers, "x-topomare-csrf": "csrf" } });
      assert.equal(logout.statusCode, 200);
      assert.ok(logout.json().logoutUrl);
      const revoked = await app.inject({ url: "/api/v1/auth/session", headers });
      assert.equal(revoked.statusCode, 401);
      assert.equal(revoked.json().code, "session_signed_out");
      assert.equal((await app.inject({ method: "POST", url: "/api/v1/auth/backchannel-logout", headers })).statusCode, 404);
      assert.deepEqual(calls, ["/v1/auth/hub", "/v1/auth/logout/workspace", "/v1/auth/session"]);
    } finally { await app.close(); }
  });
  it("projects only the opaque user from Platform's shared browser session", () => {
    const session = {
      authenticated: true,
      user: {
        id: "00000000-0000-4000-8000-000000000001",
        displayName: "Reviewer"
      }
    } as const;
    assert.deepEqual(projectTopomareBrowserSession({
      ...session,
      capabilities: {
        workspaceAdministration: null,
        topomareAdministration: false
      }
    }), session);

    for (const invalid of [
      { ...session, bearerToken: "must-not-cross" },
      { ...session, user: { ...session.user, email: "must-not-cross@example.test" } },
      { ...session, authenticated: false },
      { ...session, capabilities: [] }
    ]) {
      assert.throws(
        () => projectTopomareBrowserSession(invalid),
        (error: unknown) => error instanceof TopomareBrowserError
          && error.code === "central_response_invalid"
      );
    }
  });

  it("accepts only the exact internal Central HTTP transport", async () => {
    const requests: string[] = [];
    const upstream = new TopomareBrowserUpstream({
      provider: "platform",
      origin: PLATFORM_INTERNAL_API_ORIGIN,
      browserOrigins: ["https://rockingest.topomare.de"],
      fetcher: async (input) => {
        requests.push(String(input));
        return new Response(JSON.stringify({ authenticated: true, user: {
          id: "00000000-0000-4000-8000-000000000001",
          displayName: "Reviewer"
        } }), { status: 200, headers: { "content-type": "application/json" } });
      }
    });
    await upstream.requireSession(upstream.context({ host: "rockingest.topomare.de" }));
    assert.deepEqual(requests, [`${PLATFORM_INTERNAL_API_ORIGIN}/v1/auth/session`]);

    for (const origin of [
      "http://platform-api",
      "http://platform-api:3201",
      "http://platform-api:3200/path"
    ]) {
      assert.throws(() => new TopomareBrowserUpstream({
        provider: "platform",
        origin,
        browserOrigins: ["https://rockingest.topomare.de"]
      }), /exact internal origin/u);
    }
    assert.doesNotThrow(() => new TopomareBrowserUpstream({
      provider: "rockdb",
      origin: ROCKDB_INTERNAL_API_ORIGIN,
      browserOrigins: ["https://rockingest.topomare.de"]
    }));
  });

  it("preserves the public Host on the real internal HTTP wire", async () => {
    let receivedHost: string | undefined;
    let receivedCookie: string | undefined;
    const server = createServer((request, response) => {
      receivedHost = request.headers.host;
      receivedCookie = request.headers.cookie;
      response.setHeader("content-type", "application/json");
      response.setHeader("set-cookie", [
        "__Host-topomare-session=session; Secure; HttpOnly; Path=/; SameSite=Lax",
        "__Host-topomare-csrf=csrf; Secure; Path=/; SameSite=Lax"
      ]);
      response.end('{"ok":true}');
    });
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    try {
      const address = server.address();
      assert.ok(address && typeof address === "object");
      const response = await topomareBrowserInternals.requestWithExactHost({
        origin: `http://127.0.0.1:${address.port}`,
        pathAndQuery: "/v1/auth/session",
        method: "GET",
        headers: new Headers({
          accept: "application/json",
          cookie: "__Host-topomare-session=session",
          host: "rockingest.topomare.de"
        }),
        timeoutMs: 1_000
      });
      assert.equal(receivedHost, "rockingest.topomare.de");
      assert.equal(receivedCookie, "__Host-topomare-session=session");
      assert.deepEqual(response.headers.getSetCookie(), [
        "__Host-topomare-session=session; Secure; HttpOnly; Path=/; SameSite=Lax",
        "__Host-topomare-csrf=csrf; Secure; Path=/; SameSite=Lax"
      ]);
      assert.deepEqual(await response.json(), { ok: true });
    } finally {
      await new Promise<void>((resolve, reject) => server.close((error) => (
        error ? reject(error) : resolve()
      )));
    }
  });

  it("bounds real internal provider responses before buffering them", async () => {
    const server = createServer((_request, response) => {
      response.setHeader("content-type", "application/json");
      response.end(Buffer.alloc(8 * 1024 * 1024 + 1, 0x20));
    });
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    try {
      const address = server.address();
      assert.ok(address && typeof address === "object");
      await assert.rejects(
        topomareBrowserInternals.requestWithExactHost({
          origin: `http://127.0.0.1:${address.port}`,
          pathAndQuery: "/v1/auth/session",
          method: "GET",
          headers: new Headers({ host: "rockingest.topomare.de" }),
          timeoutMs: 5_000
        }),
        /exceeded the browser boundary/u
      );
    } finally {
      await new Promise<void>((resolve, reject) => server.close((error) => (
        error ? reject(error) : resolve()
      )));
    }
  });

  it("rejects every alternate browser-origin configuration", () => {
    for (const browserOrigins of [
      ["https://climbing-guide-ingest.example.ts.net"],
      ["https://*.topomare.de"],
      ["https://rockingest.topomare.de", "https://climbing-guide-ingest.example.ts.net"]
    ]) {
      assert.throws(
        () => new TopomareBrowserUpstream({
          provider: "platform",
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

  it("proxies only exact mappings and preserves the browser boundary headers", async () => {
    const requests: Array<{ url: string; init?: RequestInit }> = [];
    const fetcher: typeof fetch = async (input, init) => {
      const url = String(input);
      requests.push({ url, ...(init ? { init } : {}) });
      const headers = new Headers({
        "cache-control": "no-store",
        "content-type": "application/json",
        location: "/after-login"
      });
      headers.append("set-cookie", "__Host-topomare-session=session; Secure; HttpOnly; Path=/; SameSite=Lax");
      headers.append("set-cookie", "__Host-topomare-csrf=csrf; Secure; Path=/; SameSite=Lax");
      const responseBody = url.endsWith("/v1/auth/session") ? {
        authenticated: true,
        user: {
          id: "00000000-0000-4000-8000-000000000001",
          displayName: "Reviewer"
        },
        capabilities: {
          workspaceAdministration: null,
          topomareAdministration: false
        }
      } : { ok: true };
      return new Response(JSON.stringify(responseBody), { status: 200, headers });
    };
    const platform = createUpstream(fetcher, "platform");
    const rockdb = createUpstream(fetcher, "rockdb");
    const app = Fastify();
    const guardedBodies: unknown[] = [];
    await registerTopomareBrowserRoutes(app, { platform, rockdb }, async (body) => {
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
        "x-topomare-csrf": "csrf"
      }
    });
    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.json(), { ok: true });
    assert.equal(requests[0]?.url, "https://rockdb.topomare.test/v2/catalog/search?q=Serra%20Azul&limit=5");
    const requestHeaders = new Headers(requests[0]?.init?.headers);
    assert.equal(requestHeaders.get("host"), "rockingest.topomare.de");
    assert.equal(requestHeaders.get("origin"), "https://rockingest.topomare.de");
    assert.equal(requestHeaders.get("cookie"), "__Host-topomare-session=session; __Host-topomare-csrf=csrf");
    assert.equal(requestHeaders.get("x-topomare-csrf"), "csrf");
    assert.equal(requestHeaders.get("authorization"), null);
    assert.equal(response.headers["cache-control"], "no-store");
    assert.equal(response.headers.location, "/after-login");
    assert.equal(response.headers["set-cookie"], undefined);

    const bearerResponse = await app.inject({
      method: "GET",
      url: "/api/v1/catalog/search?q=Serra%20Azul&limit=5",
      headers: {
        host: "rockingest.topomare.de",
        authorization: "Bearer browser-value-must-be-rejected"
      }
    });
    assert.equal(bearerResponse.statusCode, 400);
    assert.equal(bearerResponse.json().error, "browser_authorization_forbidden");
    assert.equal(requests.length, 1);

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

    const sessionResponse = await app.inject({
      method: "GET",
      url: "/api/v1/auth/session",
      headers: { host: "rockingest.topomare.de" }
    });
    const sessionCookies = sessionResponse.headers["set-cookie"];
    assert.ok(Array.isArray(sessionCookies));
    assert.equal(sessionCookies.length, 2);
    assert.deepEqual(sessionResponse.json(), {
      authenticated: true,
      user: {
        id: "00000000-0000-4000-8000-000000000001",
        displayName: "Reviewer"
      }
    });
    assert.equal(requests[2]?.url, "https://platform.topomare.test/v1/auth/session");
    await app.close();
  });

  it("requires the strict opaque Platform configuration grant projection", async () => {
    const fixture = {
      schemaVersion: 1,
      authorized: true,
      applicationKey: "climbing-ingest",
      permissionKey: "climbing_ingest.configure",
      topomareUserId: "00000000-0000-4000-8000-000000000001",
      accountStatus: "ACTIVE"
    } as const;
    const context = createUpstream(async () => new Response(null, { status: 500 }))
      .context({ host: "rockingest.topomare.de" });
    const valid = createUpstream(async () => new Response(JSON.stringify(fixture), {
      status: 200,
      headers: { "content-type": "application/json" }
    }));
    assert.deepEqual(await valid.requireConfigurationAuthorization(context), fixture);

    const wrongPermission = createUpstream(async () => new Response(JSON.stringify({
      ...fixture,
      permissionKey: "climbing_ingest.submit"
    }), { status: 200, headers: { "content-type": "application/json" } }));
    await assert.rejects(
      wrongPermission.requireConfigurationAuthorization(context),
      (error: unknown) => error instanceof TopomareBrowserError
        && error.code === "central_response_invalid"
    );
  });
});
