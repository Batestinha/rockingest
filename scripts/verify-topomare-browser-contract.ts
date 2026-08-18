import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import {
  TOPOMARE_BROWSER_ROUTE_MAPPINGS,
  TOPOMARE_CSRF_COOKIE,
  TOPOMARE_CSRF_HEADER,
  TOPOMARE_LOGIN_COOKIE,
  TOPOMARE_SESSION_COOKIE
} from "../apps/api/src/topomareBrowser.js";

const platformRoot = process.env.TOPOMARE_PLATFORM_ROOT;
if (!platformRoot || !resolve(platformRoot).startsWith("/")) {
  throw new Error("TOPOMARE_PLATFORM_ROOT must be an absolute path to the reviewed Central source tree.");
}

const contractUrl = pathToFileURL(resolve(
  platformRoot,
  "packages/contracts/src/climbing-ingest.ts"
)).href;
const central = await import(contractUrl) as {
  CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V1: {
    requestBinding: {
      preserveExactHost: boolean;
      preserveOrigin: boolean;
      stripExternalApiPrefix: string;
      browserAuthorizationHeader: string;
    };
    credentials: {
      sessionCookieName: string;
      loginCookieName: string;
      csrfCookieName: string;
      csrfHeaderName: string;
    };
    routes: Record<string, { method: "GET" | "POST"; externalPath: string; centralPath: string }>;
  };
};
const boundary = central.CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V1;

assert.deepEqual(TOPOMARE_BROWSER_ROUTE_MAPPINGS, Object.values(boundary.routes));
assert.deepEqual(boundary.requestBinding, {
  preserveExactHost: true,
  preserveOrigin: true,
  stripExternalApiPrefix: "/api",
  browserAuthorizationHeader: "FORBIDDEN"
});
assert.deepEqual(boundary.credentials, {
  sessionCookieName: TOPOMARE_SESSION_COOKIE,
  loginCookieName: TOPOMARE_LOGIN_COOKIE,
  csrfCookieName: TOPOMARE_CSRF_COOKIE,
  csrfHeaderName: TOPOMARE_CSRF_HEADER
});

console.log("Climbing-ingest browser-session contract exactly matches Central.");
