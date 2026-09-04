import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { describe, it } from "node:test";
import {
  decryptModelCredential,
  encryptModelCredential,
  modelCredentialDisplayFingerprint,
  modelCredentialRecipientFingerprint
} from "./modelCredentialCrypto.js";

describe("model credential envelope", () => {
  it("round-trips only with the addressed X25519 private key", () => {
    const recipient = generateKeyPairSync("x25519");
    const other = generateKeyPairSync("x25519");
    const secret = "sk-project-test-value-that-is-never-persisted";
    const encrypted = encryptModelCredential(secret, recipient.publicKey);

    assert.equal(
      encrypted.envelope.recipientKeyFingerprint,
      modelCredentialRecipientFingerprint(recipient.publicKey)
    );
    assert.equal(encrypted.credentialFingerprint, modelCredentialDisplayFingerprint(secret));
    assert.equal(decryptModelCredential(encrypted.envelope, recipient.privateKey).toString("utf8"), secret);
    assert.throws(() => decryptModelCredential(encrypted.envelope, other.privateKey), /another key/u);
    assert.equal(JSON.stringify(encrypted).includes(secret), false);
  });

  it("rejects tampering and non-X25519 recipients", () => {
    const recipient = generateKeyPairSync("x25519");
    const rsa = generateKeyPairSync("rsa", { modulusLength: 2048 });
    const encrypted = encryptModelCredential(
      "sk-project-test-value-that-is-long-enough",
      recipient.publicKey
    );
    const tampered = {
      ...encrypted.envelope,
      ciphertext: `${encrypted.envelope.ciphertext.slice(0, -4)}AAAA`
    };
    assert.throws(() => decryptModelCredential(tampered, recipient.privateKey), /authentication failed/u);
    assert.throws(
      () => encryptModelCredential("sk-project-test-value-that-is-long-enough", rsa.publicKey),
      /must be X25519/u
    );
  });
});
