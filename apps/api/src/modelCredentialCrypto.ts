import {
  createCipheriv,
  createDecipheriv,
  createHash,
  createPrivateKey,
  createPublicKey,
  diffieHellman,
  generateKeyPairSync,
  hkdfSync,
  randomBytes,
  KeyObject
} from "node:crypto";
import { z } from "zod";

const BASE64_PATTERN = /^[A-Za-z0-9+/]+={0,2}$/u;
const AAD = Buffer.from("rockingest:model-credential:openai:v1", "utf8");

export const ModelCredentialEnvelopeSchema = z.object({
  schemaVersion: z.literal(1),
  algorithm: z.literal("X25519-HKDF-SHA256-AES-256-GCM"),
  ephemeralPublicKey: z.string().regex(BASE64_PATTERN),
  salt: z.string().regex(BASE64_PATTERN),
  iv: z.string().regex(BASE64_PATTERN),
  ciphertext: z.string().regex(BASE64_PATTERN),
  authenticationTag: z.string().regex(BASE64_PATTERN),
  recipientKeyFingerprint: z.string().regex(/^sha256:[a-f0-9]{64}$/u)
}).strict();

export type ModelCredentialEnvelope = z.infer<typeof ModelCredentialEnvelopeSchema>;

function publicKeyDer(key: KeyObject): Buffer {
  return key.export({ format: "der", type: "spki" });
}

export function modelCredentialRecipientFingerprint(publicKey: KeyObject | string | Buffer): string {
  const key = publicKey instanceof KeyObject ? publicKey : createPublicKey(publicKey);
  return `sha256:${createHash("sha256").update(publicKeyDer(key)).digest("hex")}`;
}

export function modelCredentialDisplayFingerprint(secret: string): string {
  return `sha256:${createHash("sha256").update(secret, "utf8").digest("hex").slice(0, 16)}`;
}

function deriveEnvelopeKey(sharedSecret: Buffer, salt: Buffer): Buffer {
  return Buffer.from(hkdfSync("sha256", sharedSecret, salt, AAD, 32));
}

export function encryptModelCredential(
  secret: string,
  recipientPublicKey: string | Buffer | KeyObject
): { envelope: ModelCredentialEnvelope; credentialFingerprint: string } {
  if (secret.length < 20 || secret.length > 512 || secret.trim() !== secret || /\s/u.test(secret)) {
    throw new Error("OpenAI API key has an invalid shape.");
  }
  const recipient = recipientPublicKey instanceof KeyObject
    ? recipientPublicKey
    : createPublicKey(recipientPublicKey);
  if (recipient.asymmetricKeyType !== "x25519") {
    throw new Error("Model credential recipient key must be X25519.");
  }
  const ephemeral = generateKeyPairSync("x25519");
  const sharedSecret = diffieHellman({ privateKey: ephemeral.privateKey, publicKey: recipient });
  const salt = randomBytes(32);
  const iv = randomBytes(12);
  const key = deriveEnvelopeKey(sharedSecret, salt);
  const plaintext = Buffer.from(secret, "utf8");
  try {
    const cipher = createCipheriv("aes-256-gcm", key, iv);
    cipher.setAAD(AAD);
    const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final()]);
    const recipientKeyFingerprint = modelCredentialRecipientFingerprint(recipient);
    return {
      envelope: {
        schemaVersion: 1,
        algorithm: "X25519-HKDF-SHA256-AES-256-GCM",
        ephemeralPublicKey: publicKeyDer(ephemeral.publicKey).toString("base64"),
        salt: salt.toString("base64"),
        iv: iv.toString("base64"),
        ciphertext: ciphertext.toString("base64"),
        authenticationTag: cipher.getAuthTag().toString("base64"),
        recipientKeyFingerprint
      },
      credentialFingerprint: modelCredentialDisplayFingerprint(secret)
    };
  } finally {
    plaintext.fill(0);
    key.fill(0);
    sharedSecret.fill(0);
  }
}

function strictBase64(value: string, expectedBytes?: number): Buffer {
  const decoded = Buffer.from(value, "base64");
  if (decoded.toString("base64") !== value || (expectedBytes !== undefined && decoded.length !== expectedBytes)) {
    throw new Error("Model credential envelope contains invalid binary data.");
  }
  return decoded;
}

export function decryptModelCredential(
  input: ModelCredentialEnvelope,
  recipientPrivateKey: string | Buffer | KeyObject
): Buffer {
  const envelope = ModelCredentialEnvelopeSchema.parse(input);
  const privateKey = recipientPrivateKey instanceof KeyObject
    ? recipientPrivateKey
    : createPrivateKey(recipientPrivateKey);
  if (privateKey.asymmetricKeyType !== "x25519") {
    throw new Error("Model credential private key must be X25519.");
  }
  const publicKey = createPublicKey(privateKey);
  if (modelCredentialRecipientFingerprint(publicKey) !== envelope.recipientKeyFingerprint) {
    throw new Error("Model credential envelope is addressed to another key.");
  }
  const ephemeralPublicKey = createPublicKey({
    key: strictBase64(envelope.ephemeralPublicKey),
    format: "der",
    type: "spki"
  });
  if (ephemeralPublicKey.asymmetricKeyType !== "x25519") {
    throw new Error("Model credential envelope has an invalid ephemeral key.");
  }
  const salt = strictBase64(envelope.salt, 32);
  const iv = strictBase64(envelope.iv, 12);
  const authenticationTag = strictBase64(envelope.authenticationTag, 16);
  const ciphertext = strictBase64(envelope.ciphertext);
  const sharedSecret = diffieHellman({ privateKey, publicKey: ephemeralPublicKey });
  const key = deriveEnvelopeKey(sharedSecret, salt);
  try {
    const decipher = createDecipheriv("aes-256-gcm", key, iv);
    decipher.setAAD(AAD);
    decipher.setAuthTag(authenticationTag);
    return Buffer.concat([decipher.update(ciphertext), decipher.final()]);
  } catch {
    throw new Error("Model credential envelope authentication failed.");
  } finally {
    key.fill(0);
    sharedSecret.fill(0);
  }
}
