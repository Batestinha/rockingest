import "dotenv/config";
import { isAbsolute } from "node:path";
import { z } from "zod";
import {
  PLATFORM_INTERNAL_API_ORIGIN,
  ROCKDB_INTERNAL_API_ORIGIN
} from "./topomareBrowser.js";

export const ROCKINGEST_CANONICAL_ORIGIN = "https://rockingest.topomare.de" as const;

function exactTransportOriginSchema(internalOrigin: string, owner: "Platform" | "RockDB") {
  return z.string().url().superRefine((value, context) => {
    const parsed = new URL(value);
    const isExactInternalOrigin = value === internalOrigin;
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
        message: `must be exact internal ${owner} or one credential-free HTTPS origin without a port or path`
      });
    }
  });
}

const EnvSchema = z.object({
  NODE_ENV: z.enum(["development", "test", "production"]).default("development"),
  DATABASE_URL: z.string().min(1),
  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: z.coerce.number().int().positive().default(4100),
  STORAGE_DIR: z.string().default("./storage"),
  PLATFORM_API_ORIGIN: exactTransportOriginSchema(PLATFORM_INTERNAL_API_ORIGIN, "Platform"),
  ROCKDB_API_ORIGIN: exactTransportOriginSchema(ROCKDB_INTERNAL_API_ORIGIN, "RockDB"),
  PROVIDER_TIMEOUT_MS: z.coerce.number().int().min(500).max(30_000).default(5_000),
  MODEL_CREDENTIAL_PUBLIC_KEY_FILE: z.string().refine(isAbsolute).optional(),
  MODEL_PROXY_INTERNAL_ORIGIN: z.literal("http://model-budget-proxy:4101").default(
    "http://model-budget-proxy:4101"
  ),
  MODEL_PROXY_CONTROL_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  INTERNAL_MUTATION_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  MONITORING_HOST: z.string().default("0.0.0.0"),
  MONITORING_PORT: z.coerce.number().int().positive().default(4102)
}).superRefine((value, context) => {
  const modelAdministrationFiles = [
    value.MODEL_CREDENTIAL_PUBLIC_KEY_FILE,
    value.MODEL_PROXY_CONTROL_TOKEN_FILE
  ];
  if (modelAdministrationFiles.some(Boolean) && !modelAdministrationFiles.every(Boolean)) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["MODEL_CREDENTIAL_PUBLIC_KEY_FILE"],
      message: "model administration requires both the public key and proxy control token files"
    });
  }
  if (value.NODE_ENV === "production") {
    for (const key of [
      "MODEL_CREDENTIAL_PUBLIC_KEY_FILE",
      "MODEL_PROXY_CONTROL_TOKEN_FILE",
      "INTERNAL_MUTATION_TOKEN_FILE"
    ] as const) {
      if (!value[key]) {
        context.addIssue({
          code: z.ZodIssueCode.custom,
          path: [key],
          message: "is required in production"
        });
      }
    }
  }
  for (const key of ["PLATFORM_API_ORIGIN", "ROCKDB_API_ORIGIN"] as const) {
    if (value[key] === ROCKINGEST_CANONICAL_ORIGIN) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: [key],
        message: "provider transport origin must be distinct from the browser origin"
      });
    }
  }
  if (value.PLATFORM_API_ORIGIN === value.ROCKDB_API_ORIGIN) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["ROCKDB_API_ORIGIN"],
      message: "Platform and RockDB must use distinct transport origins"
    });
  }
});

export type ApiConfig = z.infer<typeof EnvSchema>;

export function parseApiConfig(input: NodeJS.ProcessEnv): ApiConfig {
  return EnvSchema.parse(input);
}

export const config = parseApiConfig(process.env);
