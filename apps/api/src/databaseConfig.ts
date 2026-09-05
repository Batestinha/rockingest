import "dotenv/config";
import { z } from "zod";

const DatabaseEnvSchema = z.object({
  DATABASE_URL: z.string().min(1)
});

export type DatabaseConfig = z.infer<typeof DatabaseEnvSchema>;

export function parseDatabaseConfig(input: NodeJS.ProcessEnv): DatabaseConfig {
  return DatabaseEnvSchema.parse(input);
}

// Database-only utilities must not depend on API, provider, IAM, or browser
// configuration. This keeps migrations and access reconciliation operable with
// only their dedicated database credential.
export const databaseConfig = parseDatabaseConfig(process.env);
