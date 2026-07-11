import "dotenv/config";
import { z } from "zod";

const EnvSchema = z.object({
  DATABASE_URL: z.string().min(1),
  API_HOST: z.string().default("0.0.0.0"),
  API_PORT: z.coerce.number().int().positive().default(4100),
  STORAGE_DIR: z.string().default("./storage"),
  LLM_PROVIDER: z.enum(["disabled", "openai", "gemini", "anthropic"]).default("disabled"),
  OPENAI_MODEL: z.string().default("gpt-5.6"),
  OPENAI_API_KEY: z.string().optional(),
  GEMINI_API_KEY: z.string().optional(),
  ANTHROPIC_API_KEY: z.string().optional()
});

export const config = EnvSchema.parse(process.env);
