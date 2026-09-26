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
  ROCKDB_SOURCE_COPY_ORIGIN: z.string().url().refine(value=>{
    const url=new URL(value);
    return value===url.origin&&!url.username&&!url.password&&
      (url.protocol==="https:"||value==="http://rockdb-media:3201");
  }).optional(),
  ROCKDB_SOURCE_COPY_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  PROVIDER_TIMEOUT_MS: z.coerce.number().int().min(500).max(30_000).default(5_000),
  INTERNAL_MUTATION_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  CATALOG_EVIDENCE_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  CATALOG_SOURCE_TOKEN_FILE: z.string().refine(isAbsolute).optional(),
  CATALOG_PROVIDER_TLS_CERT_FILE: z.string().refine(isAbsolute).optional(),
  CATALOG_PROVIDER_TLS_KEY_FILE: z.string().refine(isAbsolute).optional(),
  MONITORING_HOST: z.string().default("0.0.0.0"),
  MONITORING_PORT: z.coerce.number().int().positive().default(4102),
  TOPO_RECORD_PIPELINE_ENABLED: z.enum(["true", "false"]).default("false")
}).superRefine((value, context) => {
  const providerKeys = ["CATALOG_EVIDENCE_TOKEN_FILE", "CATALOG_SOURCE_TOKEN_FILE", "CATALOG_PROVIDER_TLS_CERT_FILE", "CATALOG_PROVIDER_TLS_KEY_FILE"] as const;
  if (providerKeys.some(key => value[key]) && !providerKeys.every(key => value[key])) {
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["CATALOG_PROVIDER_TLS_CERT_FILE"], message: "Catalog tokens and private TLS certificate/key must be configured together" });
  }
  const files = [...providerKeys.map(key => value[key]), value.INTERNAL_MUTATION_TOKEN_FILE].filter(Boolean);
  if (new Set(files).size !== files.length) context.addIssue({ code: z.ZodIssueCode.custom, path: ["CATALOG_PROVIDER_TLS_KEY_FILE"], message: "Catalog provider credentials and TLS material must use distinct secret files" });
  if (value.CATALOG_PROVIDER_TLS_KEY_FILE && [value.API_PORT, value.MONITORING_PORT].includes(4103)) {
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["API_PORT"], message: "Port 4103 is reserved for the private Catalog TLS provider" });
  }
  if (Boolean(value.CATALOG_EVIDENCE_TOKEN_FILE) !== Boolean(value.CATALOG_SOURCE_TOKEN_FILE)) {
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["CATALOG_EVIDENCE_TOKEN_FILE"], message: "Catalog evidence and source-byte providers must be configured together" });
  }
  if(Boolean(value.ROCKDB_SOURCE_COPY_ORIGIN)!==Boolean(value.ROCKDB_SOURCE_COPY_TOKEN_FILE))
    context.addIssue({code:z.ZodIssueCode.custom,path:["ROCKDB_SOURCE_COPY_TOKEN_FILE"],message:"Source-copy origin and token must be configured together"});
  if (value.CATALOG_EVIDENCE_TOKEN_FILE && (value.CATALOG_EVIDENCE_TOKEN_FILE === value.CATALOG_SOURCE_TOKEN_FILE || value.CATALOG_EVIDENCE_TOKEN_FILE === value.INTERNAL_MUTATION_TOKEN_FILE || value.CATALOG_SOURCE_TOKEN_FILE === value.INTERNAL_MUTATION_TOKEN_FILE)) {
    context.addIssue({ code: z.ZodIssueCode.custom, path: ["CATALOG_SOURCE_TOKEN_FILE"], message: "Catalog provider credentials must use distinct secret files" });
  }
  if (value.NODE_ENV === "production") {
    for (const key of ["INTERNAL_MUTATION_TOKEN_FILE"] as const) {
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
