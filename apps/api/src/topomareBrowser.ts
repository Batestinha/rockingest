import { request as httpRequest, type IncomingHttpHeaders } from "node:http";
import { z } from "zod";

export const TOPOMARE_SESSION_COOKIE = "__Host-topomare-session" as const;
export const TOPOMARE_CSRF_COOKIE = "__Host-topomare-csrf" as const;
export const TOPOMARE_LOGIN_COOKIE = "__Host-topomare-login" as const;
export const TOPOMARE_CSRF_HEADER = "x-topomare-csrf" as const;
export const PLATFORM_INTERNAL_API_ORIGIN = "http://platform-api:3200" as const;
export const ROCKDB_INTERNAL_API_ORIGIN = "http://rockdb-api:3200" as const;
const MAX_PROVIDER_RESPONSE_BYTES = 8 * 1024 * 1024;

export type RockingestProvider = "platform" | "rockdb";

export const TOPOMARE_BROWSER_ROUTE_MAPPINGS = [
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/hub", upstreamPath: "/v1/auth/hub" },
  { provider: "platform", method: "POST", externalPath: "/api/v1/auth/logout/workspace", upstreamPath: "/v1/auth/logout/workspace" },
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/login", upstreamPath: "/v1/auth/login" },
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/callback", upstreamPath: "/v1/auth/callback" },
  { provider: "platform", method: "GET", externalPath: "/api/v1/auth/session", upstreamPath: "/v1/auth/session" },
  { provider: "platform", method: "POST", externalPath: "/api/v1/auth/logout", upstreamPath: "/v1/auth/logout" },
  {
    provider: "platform",
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/review-authorization",
    upstreamPath: "/v1/integrations/climbing-ingest/review-authorization"
  },
  {
    provider: "platform",
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/view-authorization",
    upstreamPath: "/v1/integrations/climbing-ingest/view-authorization"
  },
  {
    provider: "platform",
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/operation-authorization",
    upstreamPath: "/v1/integrations/climbing-ingest/operation-authorization"
  },
  {
    provider: "platform",
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/submission-authorization",
    upstreamPath: "/v1/integrations/climbing-ingest/submission-authorization"
  },
  {
    provider: "platform",
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/configuration-authorization",
    upstreamPath: "/v1/integrations/climbing-ingest/configuration-authorization"
  },
  { provider: "rockdb", method: "GET", externalPath: "/api/v1/catalog/search", upstreamPath: "/v2/catalog/search" },
  { provider: "rockdb", method: "GET", externalPath: "/api/v1/catalog/tree", upstreamPath: "/v2/catalog/tree" },
  { provider: "rockdb", method: "POST", externalPath: "/api/v1/catalog/proposals", upstreamPath: "/v1/catalog/proposals" }
] as const;

// Only sealed-subject services can use these provider paths. Keeping them out of
// browser route mappings prevents an unsealed V2 proposal passthrough route.
const SUBJECT_PUBLICATION_PROVIDER_PATHS = [
  { provider: "platform", method: "POST", upstreamPath: "/v1/integrations/climbing-ingest/approved-delivery-authorizations" },
  { provider: "rockdb", method: "GET", upstreamPath: "/v2/catalog/capabilities" },
  { provider: "rockdb", method: "POST", upstreamPath: "/v2/catalog/proposals" }
] as const;

const UuidSchema = z.string().uuid();

export const TopomareBrowserSessionSchema = z.object({
  authenticated: z.literal(true),
  user: z.object({
    id: UuidSchema,
    displayName: z.string().trim().min(1).max(240)
  }).strict()
}).strict();

const TopomareBrowserSessionEnvelopeSchema = TopomareBrowserSessionSchema.extend({
  // Platform's shared session endpoint also returns application capabilities.
  // Rockingest must neither consume nor expose that IAM-owned projection.
  capabilities: z.record(z.string(), z.unknown()).optional()
}).strict();

export type TopomareBrowserSession = z.infer<typeof TopomareBrowserSessionSchema>;

export function requireTopomareIdentityMatch(
  session: TopomareBrowserSession,
  projection: { topomareUserId: string }
): void {
  if (projection.topomareUserId !== session.user.id) {
    throw new TopomareBrowserError(
      "identity_projection_mismatch",
      "Platform returned inconsistent Rockingest session and authorization identities.",
      502
    );
  }
}

export function projectTopomareBrowserSession(body: unknown): TopomareBrowserSession {
  const parsed = TopomareBrowserSessionEnvelopeSchema.safeParse(body);
  if (!parsed.success) {
    throw new TopomareBrowserError(
      "central_response_invalid",
      "Platform returned an invalid Rockingest browser session.",
      502
    );
  }
  return {
    authenticated: parsed.data.authenticated,
    user: parsed.data.user
  };
}

export const TopomareSubmissionAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.submit"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareSubmissionAuthorization = z.infer<typeof TopomareSubmissionAuthorizationSchema>;

export const TopomareViewAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.view"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareViewAuthorization = z.infer<typeof TopomareViewAuthorizationSchema>;

export const TopomareReviewAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.review"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareReviewAuthorization = z.infer<typeof TopomareReviewAuthorizationSchema>;

export const TopomareOperationAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.operate"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareOperationAuthorization = z.infer<
  typeof TopomareOperationAuthorizationSchema
>;

export const TopomareConfigurationAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.configure"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareConfigurationAuthorization = z.infer<
  typeof TopomareConfigurationAuthorizationSchema
>;

export const ROCKINGEST_BROWSER_BOUNDARY_V3 = Object.freeze({
  schemaVersion: 3,
  canonicalOrigin: "https://rockingest.topomare.de",
  applicationKey: "climbing-ingest",
  routes: TOPOMARE_BROWSER_ROUTE_MAPPINGS
});

export interface TopomareBrowserRequestContext {
  host: string;
  expectedOrigin: string;
  origin?: string;
  cookie?: string;
  csrf?: string;
  browserAuthorizationPresent: boolean;
}

export type TopomareBrowserErrorCode =
  | "untrusted_host"
  | "browser_authorization_forbidden"
  | "invalid_browser_origin"
  | "csrf_mismatch"
  | "identity_projection_mismatch"
  | "central_unavailable"
  | "central_rejected"
  | "central_response_invalid";

export class TopomareBrowserError extends Error {
  constructor(
    readonly code: TopomareBrowserErrorCode,
    message: string,
    readonly statusCode: number
  ) {
    super(message);
  }
}

export function requestWithExactHost(input: {
  origin: string;
  pathAndQuery: string;
  method: "GET" | "POST";
  headers: Headers;
  body?: string;
  timeoutMs: number;
}): Promise<Response> {
  return new Promise((resolve, reject) => {
    const requestHeaders: Record<string, string> = {};
    input.headers.forEach((value, name) => {
      requestHeaders[name] = value;
    });
    const request = httpRequest(new URL(input.pathAndQuery, input.origin), {
      method: input.method,
      headers: requestHeaders,
      signal: AbortSignal.timeout(input.timeoutMs)
    }, (response) => {
      const chunks: Buffer[] = [];
      let responseBytes = 0;
      let responseRejected = false;
      response.on("data", (chunk: Buffer) => {
        if (responseRejected) return;
        responseBytes += chunk.byteLength;
        if (responseBytes > MAX_PROVIDER_RESPONSE_BYTES) {
          responseRejected = true;
          response.destroy();
          reject(new Error("Topomare provider response exceeded the browser boundary."));
          return;
        }
        chunks.push(chunk);
      });
      response.on("error", reject);
      response.on("end", () => {
        if (responseRejected) return;
        const status = response.statusCode ?? 502;
        const headers = new Headers();
        for (let index = 0; index < response.rawHeaders.length; index += 2) {
          const name = response.rawHeaders[index];
          const value = response.rawHeaders[index + 1];
          if (name !== undefined && value !== undefined) headers.append(name, value);
        }
        const responseBody = status === 204 || status === 304 ? null : Buffer.concat(chunks);
        resolve(new Response(responseBody, {
          status,
          ...(response.statusMessage === undefined ? {} : { statusText: response.statusMessage }),
          headers
        }));
      });
    });
    request.on("error", reject);
    request.end(input.body);
  });
}

function oneHeader(value: string | string[] | undefined): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function cookieValue(cookieHeader: string | undefined, name: string): string | null {
  if (!cookieHeader) return null;
  const matches: string[] = [];
  for (const part of cookieHeader.split(";")) {
    const trimmed = part.trim();
    const separator = trimmed.indexOf("=");
    if (separator <= 0 || trimmed.slice(0, separator) !== name) continue;
    try {
      matches.push(decodeURIComponent(trimmed.slice(separator + 1)));
    } catch {
      return null;
    }
  }
  return matches.length === 1 ? matches[0] ?? null : null;
}

export function requireNoBrowserAuthorization(context: TopomareBrowserRequestContext): void {
  if (context.browserAuthorizationPresent) {
    throw new TopomareBrowserError(
      "browser_authorization_forbidden",
      "Browser Authorization headers are forbidden for climbing-ingest sessions.",
      400
    );
  }
}

export function requireBrowserMutationCsrf(context: TopomareBrowserRequestContext): void {
  requireNoBrowserAuthorization(context);
  if (context.origin !== context.expectedOrigin) {
    throw new TopomareBrowserError(
      "invalid_browser_origin",
      "Mutation Origin does not match the exact climbing-ingest browser origin.",
      403
    );
  }
  const csrfCookie = cookieValue(context.cookie, TOPOMARE_CSRF_COOKIE);
  if (!csrfCookie || !context.csrf || context.csrf !== csrfCookie) {
    throw new TopomareBrowserError(
      "csrf_mismatch",
      "Mutation CSRF header does not match the climbing-ingest session.",
      403
    );
  }
}

export interface TopomareUpstreamRequest {
  method: "GET" | "POST";
  pathAndQuery: string;
  context: TopomareBrowserRequestContext;
  body?: string;
  contentType?: string;
}

export class TopomareBrowserUpstream {
  readonly #provider: RockingestProvider;
  readonly #origin: string;
  readonly #allowedOriginsByHost: ReadonlyMap<string, string>;
  readonly #fetch: typeof fetch | undefined;
  readonly #timeoutMs: number;

  constructor(input: {
    provider: RockingestProvider;
    origin: string;
    browserOrigins: readonly string[];
    fetcher?: typeof fetch;
    timeoutMs?: number;
  }) {
    const parsedOrigin = new URL(input.origin);
    const exactInternalOrigin = input.provider === "platform"
      ? PLATFORM_INTERNAL_API_ORIGIN
      : ROCKDB_INTERNAL_API_ORIGIN;
    const isExactInternalOrigin = input.origin === exactInternalOrigin;
    if (!isExactInternalOrigin && (
      parsedOrigin.protocol !== "https:"
      || parsedOrigin.username
      || parsedOrigin.password
      || parsedOrigin.port
      || parsedOrigin.pathname !== "/"
      || parsedOrigin.search
      || parsedOrigin.hash
      || parsedOrigin.origin !== input.origin
    )) {
      throw new Error(
        `Rockingest ${input.provider} transport origin must be its exact internal origin or one credential-free HTTPS origin.`
      );
    }
    if (
      input.browserOrigins.length !== 1
      || input.browserOrigins[0] !== "https://rockingest.topomare.de"
    ) {
      throw new Error("Climbing-ingest requires only its exact canonical public origin.");
    }
    const originsByHost = new Map<string, string>();
    for (const originValue of input.browserOrigins) {
      const origin = new URL(originValue);
      if (
        origin.protocol !== "https:"
        || origin.username
        || origin.password
        || origin.port
        || origin.pathname !== "/"
        || origin.search
        || origin.hash
        || origin.origin !== originValue
      ) {
        throw new Error("Climbing-ingest browser origins must be exact HTTPS origins.");
      }
      originsByHost.set(origin.host, origin.origin);
    }
    const timeoutMs = input.timeoutMs ?? 5_000;
    if (!Number.isInteger(timeoutMs) || timeoutMs < 500 || timeoutMs > 30_000) {
      throw new Error("Topomare upstream timeout must be an integer from 500 through 30000.");
    }
    this.#provider = input.provider;
    this.#origin = parsedOrigin.origin;
    this.#allowedOriginsByHost = originsByHost;
    this.#fetch = input.fetcher;
    this.#timeoutMs = timeoutMs;
  }

  context(headers: IncomingHttpHeaders): TopomareBrowserRequestContext {
    const host = oneHeader(headers.host);
    const expectedOrigin = host ? this.#allowedOriginsByHost.get(host) : undefined;
    if (!host || !expectedOrigin) {
      throw new TopomareBrowserError(
        "untrusted_host",
        "Request Host is not a configured climbing-ingest origin.",
        400
      );
    }
    const origin = oneHeader(headers.origin);
    const cookie = oneHeader(headers.cookie);
    const csrf = oneHeader(headers[TOPOMARE_CSRF_HEADER]);
    return {
      host,
      expectedOrigin,
      ...(origin ? { origin } : {}),
      ...(cookie ? { cookie } : {}),
      ...(csrf ? { csrf } : {}),
      browserAuthorizationPresent: headers.authorization !== undefined
    };
  }

  async fetch(input: TopomareUpstreamRequest): Promise<Response> {
    requireNoBrowserAuthorization(input.context);
    const upstreamPath = input.pathAndQuery.split("?", 1)[0];
    const mapping = [...TOPOMARE_BROWSER_ROUTE_MAPPINGS, ...SUBJECT_PUBLICATION_PROVIDER_PATHS].find((candidate) => (
      candidate.provider === this.#provider
      && candidate.method === input.method
      && candidate.upstreamPath === upstreamPath
    ));
    // Only the sealed publication service can request this exact owner review
    // detail. No external browser route maps to Catalog's curator endpoints.
    const ownerReviewDetail = this.#provider === "rockdb" && input.method === "GET"
      && /^\/v2\/catalog\/review\/proposals\/[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/iu.test(input.pathAndQuery)
      && UuidSchema.safeParse(input.pathAndQuery.slice("/v2/catalog/review/proposals/".length)).success;
    if ((!mapping && !ownerReviewDetail) || input.pathAndQuery.includes("#")) {
      throw new Error("Topomare upstream request is outside the allowlisted browser boundary.");
    }
    if (this.#allowedOriginsByHost.get(input.context.host) !== input.context.expectedOrigin) {
      throw new TopomareBrowserError(
        "untrusted_host",
        "Browser request context is not bound to a configured climbing-ingest origin.",
        400
      );
    }
    const headers = new Headers({ accept: "application/json", host: input.context.host });
    if (input.context.origin) headers.set("origin", input.context.origin);
    if (input.context.cookie) headers.set("cookie", input.context.cookie);
    if (input.context.csrf) headers.set(TOPOMARE_CSRF_HEADER, input.context.csrf);
    if (input.contentType) headers.set("content-type", input.contentType);

    try {
      const internalOrigin = this.#provider === "platform"
        ? PLATFORM_INTERNAL_API_ORIGIN
        : ROCKDB_INTERNAL_API_ORIGIN;
      if (this.#origin === internalOrigin && this.#fetch === undefined) {
        return await requestWithExactHost({
          origin: this.#origin,
          pathAndQuery: input.pathAndQuery,
          method: input.method,
          headers,
          ...(input.body === undefined ? {} : { body: input.body }),
          timeoutMs: this.#timeoutMs
        });
      }
      return await (this.#fetch ?? fetch)(`${this.#origin}${input.pathAndQuery}`, {
        method: input.method,
        headers,
        ...(input.body === undefined ? {} : { body: input.body }),
        redirect: "manual",
        signal: AbortSignal.timeout(this.#timeoutMs)
      });
    } catch {
      throw new TopomareBrowserError(
        "central_unavailable",
        `${this.#provider === "platform" ? "Platform" : "RockDB"} is unavailable or timed out.`,
        502
      );
    }
  }

  async requireSession(context: TopomareBrowserRequestContext): Promise<TopomareBrowserSession> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({ method: "GET", pathAndQuery: "/v1/auth/session", context });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform rejected the Rockingest browser session.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    return projectTopomareBrowserSession(body);
  }

  async requireSubmissionAuthorization(
    context: TopomareBrowserRequestContext
  ): Promise<TopomareSubmissionAuthorization> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({
      method: "GET",
      pathAndQuery: "/v1/integrations/climbing-ingest/submission-authorization",
      context
    });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform denied Rockingest submission authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareSubmissionAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Platform returned an invalid Rockingest submission authorization.",
        502
      );
    }
    return parsed.data;
  }

  async requireViewAuthorization(
    context: TopomareBrowserRequestContext
  ): Promise<TopomareViewAuthorization> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({
      method: "GET",
      pathAndQuery: "/v1/integrations/climbing-ingest/view-authorization",
      context
    });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform denied Rockingest view authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareViewAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Platform returned an invalid Rockingest view authorization.",
        502
      );
    }
    return parsed.data;
  }

  async requireReviewAuthorization(
    context: TopomareBrowserRequestContext
  ): Promise<TopomareReviewAuthorization> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({
      method: "GET",
      pathAndQuery: "/v1/integrations/climbing-ingest/review-authorization",
      context
    });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform denied Rockingest review authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareReviewAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Platform returned an invalid Rockingest review authorization.",
        502
      );
    }
    return parsed.data;
  }

  async requireOperationAuthorization(
    context: TopomareBrowserRequestContext
  ): Promise<TopomareOperationAuthorization> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({
      method: "GET",
      pathAndQuery: "/v1/integrations/climbing-ingest/operation-authorization",
      context
    });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform denied Rockingest operation authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareOperationAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Platform returned an invalid Rockingest operation authorization.",
        502
      );
    }
    return parsed.data;
  }

  async requireConfigurationAuthorization(
    context: TopomareBrowserRequestContext
  ): Promise<TopomareConfigurationAuthorization> {
    requireNoBrowserAuthorization(context);
    const response = await this.fetch({
      method: "GET",
      pathAndQuery: "/v1/integrations/climbing-ingest/configuration-authorization",
      context
    });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      throw new TopomareBrowserError(
        "central_rejected",
        "Platform denied Rockingest configuration authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareConfigurationAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Platform returned an invalid Rockingest configuration authorization.",
        502
      );
    }
    return parsed.data;
  }
}

export const topomareBrowserInternals = { cookieValue, requestWithExactHost };
