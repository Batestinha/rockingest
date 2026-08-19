import "dotenv/config";
import { z } from "zod";
import { TOPOMARE_INTERNAL_API_ORIGIN } from "./topomareBrowser.js";

export const CLIMBING_INGEST_CANONICAL_ORIGIN = "https://rockingest.topomare.de" as const;

const ExactTransportOriginSchema = z.string().url().superRefine((value, context) => {
  const parsed = new URL(value);
  const isExactInternalOrigin = value === TOPOMARE_INTERNAL_API_ORIGIN;
  if (!isExactInternalOrigin && (
    parsed.protocol !== "https:"
    || parsed.username
    || parsed.password
    || parsed.port
    || parsed.pathname !== "/"
    || parsed.search
    || parsed.hash
    || parsed.origin !== value
  )) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "must be exact internal Central or one credential-free HTTPS origin without a port or path"
    });
  }
});

const EnvSchema = z.object({
  DATABASE_URL: z.string().min(1),
  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: z.coerce.number().int().positive().default(4100),
  STORAGE_DIR: z.string().default("./storage"),
  TOPOMARE_API_ORIGIN: ExactTransportOriginSchema,
  TOPOMARE_API_TIMEOUT_MS: z.coerce.number().int().min(500).max(30_000).default(5_000)
}).superRefine((value, context) => {
  if (value.TOPOMARE_API_ORIGIN === CLIMBING_INGEST_CANONICAL_ORIGIN) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["TOPOMARE_API_ORIGIN"],
      message: "transport origin must be distinct from the browser origin"
    });
  }
});

export type ApiConfig = z.infer<typeof EnvSchema>;

export function parseApiConfig(input: NodeJS.ProcessEnv): ApiConfig {
  return EnvSchema.parse(input);
}

export const config = parseApiConfig(process.env);
