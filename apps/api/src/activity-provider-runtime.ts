// Private, read-only Hub telemetry. Keep this wire implementation identical across providers.
import Fastify from "fastify";
import type { ServerOptions } from "node:https";
import { timingSafeEqual } from "node:crypto";
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import { z } from "zod";
import {
  ActivityQuerySchema,
  ActivityProviderPageSchema,
  type ActivityQuery,
  type ActivityProviderPage,
} from "./activity-contract.js";

type Reader = (query: ActivityQuery) => Promise<ActivityProviderPage>;

export function createActivityProvider(
  read: Reader,
  token: string,
  options: { https?: ServerOptions } = {},
) {
  if (!/^[A-Za-z0-9._~-]{32,8192}$/u.test(token))
    throw new Error("invalid activity token");
  const server = Fastify({
    ...options,
    logger: false,
    bodyLimit: 65536,
    requestTimeout: 10000,
  });
  const expected = Buffer.from(token);
  server.addHook("onRequest", async (request, reply) => {
    const supplied = Buffer.from(
      request.headers.authorization?.replace(/^Bearer /u, "") ?? "",
    );
    if (
      !request.headers.authorization?.startsWith("Bearer ") ||
      supplied.length !== expected.length ||
      !timingSafeEqual(supplied, expected)
    )
      return reply.code(401).send({ error: "activity_reader_required" });
  });
  server.addHook("onSend", async (_request, reply, payload) => {
    reply.header("cache-control", "no-store");
    return payload;
  });
  server.post("/v1/activity/query", async (request, reply) => {
    const query = ActivityQuerySchema.safeParse(request.body);
    if (!query.success)
      return reply.code(400).send({ error: "invalid_activity_query" });
    try {
      return ActivityProviderPageSchema.parse(await read(query.data));
    } catch {
      return reply.code(503).send({ error: "activity_unavailable" });
    }
  });
  return server;
}

async function privateRead(file: string) {
  const handle = await open(
    file,
    constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK,
  );
  try {
    const stat = await handle.stat();
    if (
      !stat.isFile() ||
      (stat.mode & 0o077) !== 0 ||
      stat.size > 65536 ||
      ![0, process.getuid?.()].includes(stat.uid)
    )
      throw new Error("unsafe activity private file");
    return await handle.readFile("utf8");
  } finally {
    await handle.close();
  }
}

export async function startActivityProvider(
  read: Reader,
  environment: NodeJS.ProcessEnv = process.env,
) {
  const filename = environment.TOPOMARE_ACTIVITY_PROVIDER_CONFIG_FILE;
  if (!filename) return undefined;
  const config = z
    .object({
      host: z.string().default("0.0.0.0"),
      port: z.number().int().min(1024).max(65535).default(4115),
      tokenFile: z.string().startsWith("/"),
      certificateFile: z.string().startsWith("/"),
      keyFile: z.string().startsWith("/"),
    })
    .strict()
    .parse(JSON.parse(await privateRead(filename)));
  const server = createActivityProvider(
    read,
    (await privateRead(config.tokenFile)).trim(),
    {
      https: {
        key: await privateRead(config.keyFile),
        cert: await privateRead(config.certificateFile),
        minVersion: "TLSv1.2",
      },
    },
  );
  try {
    await server.listen({ host: config.host, port: config.port });
    return server;
  } catch (error) {
    await server.close();
    throw error;
  }
}
