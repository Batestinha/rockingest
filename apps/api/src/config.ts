import "dotenv/config";
import { z } from "zod";

export const CLIMBING_INGEST_CANONICAL_ORIGIN = "https://rockingest.topomare.de" as const;

const ExactHttpsOriginSchema = z.string().url().superRefine((value, context) => {
  const parsed = new URL(value);
  if (
    parsed.protocol !== "https:"
    || parsed.username
    || parsed.password
    || parsed.port
    || parsed.pathname !== "/"
    || parsed.search
    || parsed.hash
    || parsed.origin !== value
  ) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "must be one exact credential-free HTTPS origin without a port or path"
    });
  }
});

const TailscaleOriginSchema = ExactHttpsOriginSchema.superRefine((value, context) => {
  const hostname = new URL(value).hostname;
  if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net$/u.test(hostname)) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message: "must use one exact two-label Tailscale HTTPS hostname"
    });
  }
});

const EnvSchema = z.object({
  DATABASE_URL: z.string().min(1),
  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: z.coerce.number().int().positive().default(4100),
  STORAGE_DIR: z.string().default("./storage"),
  TOPOMARE_API_ORIGIN: ExactHttpsOriginSchema,
  TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN: TailscaleOriginSchema,
  TOPOMARE_API_TIMEOUT_MS: z.coerce.number().int().min(500).max(30_000).default(5_000)
}).superRefine((value, context) => {
  if (value.TOPOMARE_API_ORIGIN === CLIMBING_INGEST_CANONICAL_ORIGIN) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["TOPOMARE_API_ORIGIN"],
      message: "transport origin must be distinct from the browser origin"
    });
  }
  if (value.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN === CLIMBING_INGEST_CANONICAL_ORIGIN) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN"],
      message: "Tailscale and canonical browser origins must be distinct"
    });
  }
  if (value.TOPOMARE_API_ORIGIN === value.TOPOMARE_CLIMBING_INGEST_TAILSCALE_ORIGIN) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["TOPOMARE_API_ORIGIN"],
      message: "transport and Tailscale browser origins must be distinct"
    });
  }
});

export type ApiConfig = z.infer<typeof EnvSchema>;

export function parseApiConfig(input: NodeJS.ProcessEnv): ApiConfig {
  return EnvSchema.parse(input);
}

export const config = parseApiConfig(process.env);
