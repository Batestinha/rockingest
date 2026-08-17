import "dotenv/config";
import { z } from "zod";

const EnvSchema = z.object({
  DATABASE_URL: z.string().min(1),
  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: z.coerce.number().int().positive().default(4100),
  STORAGE_DIR: z.string().default("./storage"),
  TOPOMARE_API_ORIGIN: z.preprocess(
    (value) => value === "" ? undefined : value,
    z.string().url().optional()
  ),
  TOPOMARE_API_TIMEOUT_MS: z.coerce.number().int().min(500).max(30_000).default(5_000)
});

export type ApiConfig = z.infer<typeof EnvSchema>;

export function parseApiConfig(input: NodeJS.ProcessEnv): ApiConfig {
  return EnvSchema.parse(input);
}

export const config = parseApiConfig(process.env);
