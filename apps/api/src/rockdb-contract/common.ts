import { z } from "zod";

export const UuidSchema = z.string().uuid();
export type Uuid = z.infer<typeof UuidSchema>;

export const Sha256Schema = z.string().regex(/^[a-f0-9]{64}$/u, "expected lowercase SHA-256 hex");
export type Sha256 = z.infer<typeof Sha256Schema>;

export const NonEmptyIdentifierSchema = z
  .string()
  .min(1)
  .max(255)
  .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]*$/u, "invalid stable identifier");

export const IsoDateTimeSchema = z.string().datetime({ offset: true });

export const RockdbServiceOriginSchema = z.string().url().superRefine((value, context) => {
  const url = new URL(value);
  const loopback = ["127.0.0.1", "[::1]", "localhost"].includes(url.hostname);
  const containerName = /^[a-z][a-z0-9-]{0,62}$/u.test(url.hostname);
  if (
    value !== url.origin ||
    url.username.length > 0 ||
    url.password.length > 0 ||
    url.search.length > 0 ||
    url.hash.length > 0 ||
    !(
      url.protocol === "https:" ||
      (url.protocol === "http:" && (loopback || containerName))
    )
  ) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      message:
        "service origin must be exact, credential-free HTTPS or private development/container HTTP",
    });
  }
});

export const GeoJsonPointSchema = z
  .object({
    type: z.literal("Point"),
    coordinates: z.tuple([
      z.number().min(-180).max(180),
      z.number().min(-90).max(90),
    ]),
  })
  .strict();
