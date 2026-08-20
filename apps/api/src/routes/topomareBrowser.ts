import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import { CatalogPublicationError } from "../catalogPublication.js";
import {
  TOPOMARE_BROWSER_ROUTE_MAPPINGS,
  TopomareBrowserError,
  type TopomareBrowserUpstream
} from "../topomareBrowser.js";

const FORWARDED_RESPONSE_HEADERS = [
  "cache-control",
  "content-type",
  "expires",
  "location",
  "pragma",
  "retry-after"
] as const;

function rawUpstreamPath(request: FastifyRequest, externalPath: string, upstreamPath: string): string {
  const rawUrl = request.raw.url ?? externalPath;
  const suffix = rawUrl.slice(externalPath.length);
  if (!rawUrl.startsWith(externalPath) || (suffix !== "" && !suffix.startsWith("?"))) {
    throw new TopomareBrowserError("central_rejected", "Invalid browser proxy path.", 400);
  }
  return `${upstreamPath}${suffix}`;
}

async function relayResponse(
  response: Response,
  reply: FastifyReply,
  allowSetCookie: boolean
): Promise<FastifyReply> {
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = response.headers.get(name);
    if (value !== null) reply.header(name, value);
  }
  if (allowSetCookie) {
    const setCookies = response.headers.getSetCookie();
    if (setCookies.length) reply.header("set-cookie", setCookies);
  }
  reply.code(response.status);
  if (response.status === 204 || response.status === 304) return reply.send();
  return reply.send(Buffer.from(await response.arrayBuffer()));
}

function errorResponse(error: unknown, reply: FastifyReply): FastifyReply {
  if (error instanceof TopomareBrowserError) {
    return reply.code(error.statusCode).send({ error: error.code, message: error.message });
  }
  if (error instanceof CatalogPublicationError) {
    const status = error.code === "authentication_required"
      ? 401
      : error.code === "permission_denied"
      ? 403
      : 502;
    return reply.code(status).send({
      error: "catalog_replay_denied",
      message: status === 502
        ? "RockDB replay authorization is unavailable."
        : "The authenticated browser is not authorized for Catalog replay."
    });
  }
  throw error;
}

export async function registerTopomareBrowserRoutes(
  app: FastifyInstance,
  upstreams: Readonly<{
    platform: TopomareBrowserUpstream;
    rockdb: TopomareBrowserUpstream;
  }>,
  exactReceiptedCatalogReplayBody: (
    body: unknown,
    context: ReturnType<TopomareBrowserUpstream["context"]>
  ) => Promise<string | null>
): Promise<void> {
  for (const mapping of TOPOMARE_BROWSER_ROUTE_MAPPINGS) {
    app.route({
      method: mapping.method,
      url: mapping.externalPath,
      bodyLimit: 1024 * 1024,
      handler: async (request, reply) => {
        reply.header("cache-control", "no-store");
        try {
          const upstream = upstreams[mapping.provider];
          const context = upstream.context(request.headers);
          let exactReplayBody: string | null = null;
          if (mapping.upstreamPath === "/v1/catalog/proposals") {
            exactReplayBody = await exactReceiptedCatalogReplayBody(request.body, context);
            if (exactReplayBody === null) {
              throw new TopomareBrowserError(
                "central_rejected",
                "Direct browser-authored Catalog proposals are forbidden; only exact receipted ingest replays are accepted.",
                403
              );
            }
          }
          const body = exactReplayBody ?? (mapping.method === "POST" && request.body !== undefined
            ? JSON.stringify(request.body)
            : undefined);
          const response = await upstream.fetch({
            method: mapping.method,
            pathAndQuery: rawUpstreamPath(request, mapping.externalPath, mapping.upstreamPath),
            context,
            ...(body === undefined ? {} : { body, contentType: "application/json" })
          });
          return await relayResponse(
            response,
            reply,
            mapping.provider === "platform" && mapping.upstreamPath.startsWith("/v1/auth/")
          );
        } catch (error) {
          return errorResponse(error, reply);
        }
      }
    });
  }
}

export const topomareBrowserRouteInternals = { rawUpstreamPath };
