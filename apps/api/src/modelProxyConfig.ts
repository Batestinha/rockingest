import { lstat, readFile } from "node:fs/promises";
import type { Stats } from "node:fs";
import { isAbsolute } from "node:path";
import { z } from "zod";

const AbsoluteFileSchema = z.string().min(1).refine(
  (value) => isAbsolute(value) && !value.includes("/../"),
  "must be an absolute normalized file path"
);

const ProxyEnvSchema = z.object({
  DATABASE_URL: z.string().min(1),
  MODEL_PROXY_HOST: z.string().default("0.0.0.0"),
  MODEL_PROXY_PORT: z.coerce.number().int().positive().default(4101),
  MODEL_CREDENTIAL_PRIVATE_KEY_FILE: AbsoluteFileSchema,
  MODEL_PROXY_CONTROL_TOKEN_FILE: AbsoluteFileSchema,
  MODEL_PROXY_CLIENT_TOKEN_FILE: AbsoluteFileSchema,
  MODEL_PRICE_CATALOG_FILE: AbsoluteFileSchema,
  MODEL_PRICE_CATALOG_SHA256: z.string().regex(/^[a-f0-9]{64}$/u),
  OPENAI_API_ORIGIN: z.literal("https://api.openai.com").default("https://api.openai.com"),
  MODEL_UPSTREAM_TIMEOUT_MS: z.coerce.number().int().min(1_000).max(30 * 60_000).default(15 * 60_000)
}).strict();

export type ModelProxyConfig = z.infer<typeof ProxyEnvSchema>;

export function parseModelProxyConfig(env: NodeJS.ProcessEnv): ModelProxyConfig {
  return ProxyEnvSchema.parse({
    DATABASE_URL: env.DATABASE_URL,
    MODEL_PROXY_HOST: env.MODEL_PROXY_HOST,
    MODEL_PROXY_PORT: env.MODEL_PROXY_PORT,
    MODEL_CREDENTIAL_PRIVATE_KEY_FILE: env.MODEL_CREDENTIAL_PRIVATE_KEY_FILE,
    MODEL_PROXY_CONTROL_TOKEN_FILE: env.MODEL_PROXY_CONTROL_TOKEN_FILE,
    MODEL_PROXY_CLIENT_TOKEN_FILE: env.MODEL_PROXY_CLIENT_TOKEN_FILE,
    MODEL_PRICE_CATALOG_FILE: env.MODEL_PRICE_CATALOG_FILE,
    MODEL_PRICE_CATALOG_SHA256: env.MODEL_PRICE_CATALOG_SHA256,
    OPENAI_API_ORIGIN: env.OPENAI_API_ORIGIN,
    MODEL_UPSTREAM_TIMEOUT_MS: env.MODEL_UPSTREAM_TIMEOUT_MS
  });
}

export function hasPrivateRuntimeFilePermissions(
  metadata: Pick<Stats, "uid" | "gid" | "mode">,
  effectiveUid = process.geteuid?.() ?? -1,
  effectiveGid = process.getegid?.() ?? -1
): boolean {
  const mode = metadata.mode & 0o777;
  const processOwned = metadata.uid === effectiveUid && (mode === 0o400 || mode === 0o600);
  const productionGroupReadable = metadata.uid === 0 && metadata.gid === effectiveGid && mode === 0o440;
  return processOwned || productionGroupReadable;
}

export async function readPrivateRuntimeFile(path: string, maxBytes: number): Promise<Buffer> {
  const metadata = await lstat(path);
  if (!metadata.isFile() || metadata.isSymbolicLink() || metadata.size < 1 || metadata.size > maxBytes) {
    throw new Error("Private runtime file has an invalid type or size.");
  }
  if (!hasPrivateRuntimeFilePermissions(metadata)) {
    throw new Error("Private runtime file permissions do not match the runtime identity.");
  }
  return readFile(path);
}

export async function readRuntimeToken(path: string): Promise<string> {
  const bytes = await readPrivateRuntimeFile(path, 4_096);
  try {
    const token = bytes.toString("utf8").trim();
    if (token.length < 32 || token.length > 512 || /\s/u.test(token)) {
      throw new Error("Runtime token has an invalid shape.");
    }
    return token;
  } finally {
    bytes.fill(0);
  }
}
