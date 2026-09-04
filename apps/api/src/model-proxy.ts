import { createPrivateKey } from "node:crypto";
import pg from "pg";
import { loadModelPriceCatalog } from "./modelPriceCatalog.js";
import { parseModelProxyConfig, readPrivateRuntimeFile, readRuntimeToken } from "./modelProxyConfig.js";
import { buildModelProxyApp } from "./modelProxyServer.js";

const config = parseModelProxyConfig(process.env);
const [privateKeyBytes, controlToken, clientToken] = await Promise.all([
  readPrivateRuntimeFile(config.MODEL_CREDENTIAL_PRIVATE_KEY_FILE, 16_384),
  readRuntimeToken(config.MODEL_PROXY_CONTROL_TOKEN_FILE),
  readRuntimeToken(config.MODEL_PROXY_CLIENT_TOKEN_FILE)
]);
const privateKey = createPrivateKey(privateKeyBytes);
privateKeyBytes.fill(0);
if (privateKey.asymmetricKeyType !== "x25519") {
  throw new Error("The model proxy private key is not X25519.");
}
const database = new pg.Pool({ connectionString: config.DATABASE_URL });
const app = buildModelProxyApp({
  database,
  recipientPrivateKey: privateKey,
  controlToken,
  clientToken,
  loadPriceCatalog: () => loadModelPriceCatalog(
    config.MODEL_PRICE_CATALOG_FILE,
    config.MODEL_PRICE_CATALOG_SHA256
  ),
  openAiOrigin: config.OPENAI_API_ORIGIN,
  upstreamTimeoutMs: config.MODEL_UPSTREAM_TIMEOUT_MS
});

const shutdown = async () => {
  await app.close();
  await database.end();
};
process.on("SIGINT", () => { void shutdown().finally(() => process.exit(0)); });
process.on("SIGTERM", () => { void shutdown().finally(() => process.exit(0)); });

await app.listen({ host: config.MODEL_PROXY_HOST, port: config.MODEL_PROXY_PORT });
