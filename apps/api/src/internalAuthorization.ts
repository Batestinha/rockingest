import { timingSafeEqual } from "node:crypto";
import type { FastifyInstance, FastifyRequest } from "fastify";

const BROWSER_AUTHORIZED_MUTATION_ROUTES = new Set([
  "/api/v1/auth/logout",
  "/api/v1/catalog/proposals",
  "/api/review/catalog-proposals/:id/finalize",
  "/api/review/catalog-proposals/:id/submit",
  "/api/admin/model-credentials/openai",
  "/api/admin/model-credentials/openai/revoke"
]);

export function isInternalMutationRoute(method: string, routeUrl: string): boolean {
  return ["POST", "PUT", "PATCH", "DELETE"].includes(method)
    && routeUrl.startsWith("/api/")
    && !BROWSER_AUTHORIZED_MUTATION_ROUTES.has(routeUrl);
}

export function hasInternalBearer(request: FastifyRequest, expected: string): boolean {
  const authorization = request.headers.authorization;
  if (!authorization?.startsWith("Bearer ")) return false;
  const actual = Buffer.from(authorization.slice(7), "utf8");
  const wanted = Buffer.from(expected, "utf8");
  return actual.length === wanted.length && timingSafeEqual(actual, wanted);
}

export function requireInternalBearer(request: FastifyRequest, expected: string): void {
  if (!hasInternalBearer(request, expected)) {
    throw Object.assign(new Error("Internal mutation authorization failed."), { statusCode: 401 });
  }
}

export async function registerInternalMutationAuthorization(
  app: FastifyInstance,
  token: string | undefined
): Promise<void> {
  app.addHook("onRequest", async (request, reply) => {
    const routeUrl = request.routeOptions.url;
    if (!routeUrl || !isInternalMutationRoute(request.method, routeUrl)) return;
    if (!token) {
      return reply.code(503).send({ error: "internal_mutation_disabled" });
    }
    try {
      requireInternalBearer(request, token);
    } catch {
      return reply.code(401).send({ error: "internal_authorization_failed" });
    }
  });
}
