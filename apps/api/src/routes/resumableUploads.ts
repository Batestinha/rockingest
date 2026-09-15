import type { FastifyInstance, FastifyReply, FastifyRequest } from "fastify";
import { z } from "zod";
import { SOURCE_UPLOAD_CHUNK_BYTES } from "@topomare/rockingest-core";
import { ResumableUploadError } from "../resumableUploadFiles.js";
import type { ResumableUploadService } from "../resumableUploadService.js";
import { workspaceActorForRequest } from "../workspaceFacade.js";

const Params = z.object({ id: z.string().uuid().transform((id) => id.toLowerCase()) });
const ChunkParams = Params.extend({ offset: z.string().regex(/^(0|[1-9][0-9]{0,10})$/u).transform(Number) });
const streams = new WeakMap<object, AsyncIterable<Uint8Array>>();

function owner(request: FastifyRequest): string {
  const actor = workspaceActorForRequest(request);
  if (!actor) throw new ResumableUploadError("browser_actor_required", "A current Platform browser session is required.", 401);
  return actor.topomareUserId;
}

async function response(reply: FastifyReply, action: () => Promise<unknown>): Promise<unknown> {
  try { return await action(); } catch (error) {
    if (error instanceof ResumableUploadError) return reply.code(error.statusCode).send({ code: error.code, error: error.message });
    if (error instanceof z.ZodError) return reply.code(400).send({ code: "invalid_upload_request", error: "Invalid upload request.", issues: error.issues });
    throw error;
  }
}

export async function registerResumableUploadRoutes(app: FastifyInstance, service: ResumableUploadService): Promise<void> {
  // Keep the stream outside request.body so the identity guard sees only JSON
  // mutation fields. Authentication and CSRF checks run before this parser.
  app.addContentTypeParser("application/octet-stream", (request, payload, done) => {
    streams.set(request.raw, payload);
    done(null, undefined);
  });
  app.post("/api/source-uploads", (request, reply) => response(reply, () => service.create(owner(request), request.body)));
  app.get("/api/source-uploads/:id", (request, reply) => response(reply, () => service.get(owner(request), Params.parse(request.params).id)));
  app.put("/api/source-uploads/:id/chunks/:offset", { bodyLimit: SOURCE_UPLOAD_CHUNK_BYTES }, (request, reply) => response(reply, async () => {
    const ownerId = owner(request);
    const params = ChunkParams.parse(request.params);
    const sha256 = z.string().regex(/^[a-f0-9]{64}$/u).parse(request.headers["x-upload-sha256"]);
    const length = Number(request.headers["content-length"]);
    if (!Number.isSafeInteger(length) || length < 1 || length > SOURCE_UPLOAD_CHUNK_BYTES) {
      throw new ResumableUploadError("invalid_chunk_length", "A bounded Content-Length is required for each chunk.", 400);
    }
    const body = streams.get(request.raw);
    if (!body) throw new ResumableUploadError("invalid_chunk_type", "Chunk body must be application/octet-stream.", 415);
    streams.delete(request.raw);
    return service.chunk(ownerId, params.id, params.offset, sha256, body);
  }));
  app.post("/api/source-uploads/:id/complete", (request, reply) => response(reply, () => service.complete(owner(request), Params.parse(request.params).id)));
  app.post("/api/source-uploads/:id/cancel", (request, reply) => response(reply, () => service.cancel(owner(request), Params.parse(request.params).id)));
}
