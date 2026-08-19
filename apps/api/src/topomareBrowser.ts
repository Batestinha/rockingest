import { request as httpRequest, type IncomingHttpHeaders } from "node:http";
import { z } from "zod";

export const TOPOMARE_SESSION_COOKIE = "__Host-topomare-session" as const;
export const TOPOMARE_CSRF_COOKIE = "__Host-topomare-csrf" as const;
export const TOPOMARE_LOGIN_COOKIE = "__Host-topomare-login" as const;
export const TOPOMARE_CSRF_HEADER = "x-topomare-csrf" as const;
export const TOPOMARE_INTERNAL_API_ORIGIN = "http://topomare-central-api:3200" as const;

export const TOPOMARE_BROWSER_ROUTE_MAPPINGS = [
  { method: "GET", externalPath: "/api/v1/auth/login", centralPath: "/v1/auth/login" },
  { method: "GET", externalPath: "/api/v1/auth/callback", centralPath: "/v1/auth/callback" },
  { method: "GET", externalPath: "/api/v1/auth/session", centralPath: "/v1/auth/session" },
  { method: "POST", externalPath: "/api/v1/auth/logout", centralPath: "/v1/auth/logout" },
  {
    method: "GET",
    externalPath: "/api/v1/integrations/climbing-ingest/submission-authorization",
    centralPath: "/v1/integrations/climbing-ingest/submission-authorization"
  },
  { method: "GET", externalPath: "/api/v1/catalog/search", centralPath: "/v1/catalog/search" },
  { method: "GET", externalPath: "/api/v1/catalog/tree", centralPath: "/v1/catalog/tree" },
  { method: "POST", externalPath: "/api/v1/catalog/proposals", centralPath: "/v1/catalog/proposals" }
] as const;

const UuidSchema = z.string().uuid();

export const TopomareBrowserSessionSchema = z.object({
  authenticated: z.literal(true),
  user: z.object({
    id: UuidSchema,
    displayName: z.string().trim().min(1).max(240)
  }).strict()
}).strict();

export type TopomareBrowserSession = z.infer<typeof TopomareBrowserSessionSchema>;

export const TopomareSubmissionAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.submit"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

export type TopomareSubmissionAuthorization = z.infer<typeof TopomareSubmissionAuthorizationSchema>;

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

function requestWithExactHost(input: {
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
      response.on("data", (chunk: Buffer) => chunks.push(chunk));
      response.on("error", reject);
      response.on("end", () => {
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
  readonly #origin: string;
  readonly #allowedOriginsByHost: ReadonlyMap<string, string>;
  readonly #fetch: typeof fetch | undefined;
  readonly #timeoutMs: number;

  constructor(input: {
    origin: string;
    browserOrigins: readonly string[];
    fetcher?: typeof fetch;
    timeoutMs?: number;
  }) {
    const parsedOrigin = new URL(input.origin);
    const isExactInternalOrigin = input.origin === TOPOMARE_INTERNAL_API_ORIGIN;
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
        "Topomare transport origin must be exact internal Central or one credential-free HTTPS origin."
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
    const centralPath = input.pathAndQuery.split("?", 1)[0];
    const mapping = TOPOMARE_BROWSER_ROUTE_MAPPINGS.find((candidate) => (
      candidate.method === input.method && candidate.centralPath === centralPath
    ));
    if (!mapping || input.pathAndQuery.includes("#")) {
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
      if (this.#origin === TOPOMARE_INTERNAL_API_ORIGIN && this.#fetch === undefined) {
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
        "Central Topomare browser session service is unavailable or timed out.",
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
        "Central rejected the climbing-ingest browser session.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareBrowserSessionSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Central returned an invalid climbing-ingest browser session.",
        502
      );
    }
    return parsed.data;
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
        "Central denied climbing-ingest submission authorization.",
        response.status === 401 ? 401 : response.status === 403 ? 403 : 502
      );
    }
    const parsed = TopomareSubmissionAuthorizationSchema.safeParse(body);
    if (!parsed.success) {
      throw new TopomareBrowserError(
        "central_response_invalid",
        "Central returned an invalid climbing-ingest submission authorization.",
        502
      );
    }
    return parsed.data;
  }
}

export const topomareBrowserInternals = { cookieValue, requestWithExactHost };
