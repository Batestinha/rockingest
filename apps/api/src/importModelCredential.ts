import { readFile } from "node:fs/promises";

const maximumInputBytes = 2_048;

async function readBoundedStdin(): Promise<string> {
  const chunks: Buffer[] = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    bytes += buffer.byteLength;
    if (bytes > maximumInputBytes) throw new Error("credential_input_invalid");
    chunks.push(buffer);
  }
  const raw = Buffer.concat(chunks).toString("utf8");
  const value = raw.replace(/\r?\n$/u, "");
  if (value.length < 20 || value.length > 512 || /\s/u.test(value) ||
      (raw !== value && raw !== `${value}\n` && raw !== `${value}\r\n`)) {
    throw new Error("credential_input_invalid");
  }
  return value;
}

async function main(): Promise<void> {
  const tokenFile = process.env.INTERNAL_MUTATION_TOKEN_FILE;
  if (tokenFile !== "/run/secrets/internal-mutation-token") {
    throw new Error("internal_authorization_unavailable");
  }
  const [apiKey, tokenBytes] = await Promise.all([
    readBoundedStdin(),
    readFile(tokenFile)
  ]);
  const token = tokenBytes.toString("utf8").replace(/\r?\n$/u, "");
  tokenBytes.fill(0);
  if (token.length < 32 || token.length > 512 || /\s/u.test(token)) {
    throw new Error("internal_authorization_unavailable");
  }
  const response = await fetch("http://127.0.0.1:4103/api/internal/model-credentials/openai", {
    method: "PUT",
    headers: {
      accept: "application/json",
      authorization: `Bearer ${token}`,
      "content-type": "application/json"
    },
    body: JSON.stringify({ apiKey }),
    redirect: "error",
    signal: AbortSignal.timeout(60_000)
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok || typeof body !== "object" || body === null ||
      !("configured" in body) || body.configured !== true ||
      !("paused" in body) || body.paused !== false) {
    const safeCode = typeof body === "object" && body !== null && "error" in body &&
      typeof body.error === "string" && /^[a-z_]+$/u.test(body.error)
      ? body.error
      : `http_${response.status}`;
    throw new Error(`credential_import_failed_${safeCode}`);
  }
  process.stdout.write("OpenAI credential validated and activated by the production commissioner\n");
}

main().catch((error: unknown) => {
  const code = error instanceof Error && /^[a-z0-9_]+$/u.test(error.message)
    ? error.message
    : "credential_import_failed";
  process.stderr.write(`OpenAI credential import failed: ${code}\n`);
  process.exitCode = 1;
});
