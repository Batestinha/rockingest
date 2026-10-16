import assert from "node:assert/strict";
import { generateKeyPairSync, sign, X509Certificate, type KeyObject } from "node:crypto";
import { chmod, link, mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { request } from "node:https";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { buildCatalogProviderTlsApp } from "./catalogProviderTls.js";
import { EvidenceReviewError } from "./evidenceReviewStore.js";
import { readPrivateRuntimeFile, readRuntimeToken } from "./runtimeSecret.js";

// Generate private certificates for each test process. No committed keys, CLI,
// certificate authority service, or network outside the test container is used.
function der(tag: number, ...parts: Buffer[]): Buffer {
  const body = Buffer.concat(parts);
  const length = body.length < 128 ? Buffer.from([body.length]) : (() => {
    const bytes: number[] = []; let size = body.length;
    while (size) { bytes.unshift(size & 255); size >>>= 8; }
    return Buffer.from([128 + bytes.length, ...bytes]);
  })();
  return Buffer.concat([Buffer.from([tag]), length, body]);
}
const sequence = (...parts: Buffer[]) => der(0x30, ...parts);
const oid = (hex: string) => der(6, Buffer.from(hex, "hex"));
const algorithm = sequence(oid("2a864886f70d01010b"), der(5)); // SHA256 with RSA
const name = (commonName: string) => sequence(der(0x31, sequence(oid("550403"), der(12, Buffer.from(commonName)))));
const pem = (bytes: Buffer) => `-----BEGIN CERTIFICATE-----\n${bytes.toString("base64").match(/.{1,64}/gu)!.join("\n")}\n-----END CERTIFICATE-----\n`;
const keys = () => generateKeyPairSync("rsa", { modulusLength: 2048 });
function certificate(options: { key: KeyObject; signer: KeyObject; ca?: boolean; hostname?: string; expired?: boolean }): string {
  const now = Date.now();
  const date = (value: number) => der(0x18, Buffer.from(new Date(value).toISOString().replace(/[-:T]/gu, "").replace(/\.\d{3}Z$/u, "Z")));
  const extensions = [sequence(oid("551d13"), der(1, Buffer.from([255])), der(4, options.ca ? sequence(der(1, Buffer.from([255]))) : sequence()))];
  if (!options.ca) extensions.push(sequence(oid("551d11"), der(4, sequence(der(0x82, Buffer.from(options.hostname ?? "rockingest-provider"))))));
  const tbs = sequence(der(0xa0, der(2, Buffer.from([2]))), der(2, Buffer.from([1])), algorithm,
    name("Catalog TLS test CA"), sequence(date(now - 120_000), date(now + (options.expired ? -60_000 : 3_600_000))),
    name(options.ca ? "Catalog TLS test CA" : "rockingest-provider"), options.key.export({ format: "der", type: "spki" }) as Buffer,
    der(0xa3, sequence(...extensions)));
  return pem(sequence(tbs, algorithm, der(3, Buffer.from([0]), sign("sha256", tbs, options.signer))));
}
const ca = keys(), leaf = keys();
const caPem = certificate({ key: ca.publicKey, signer: ca.privateKey, ca: true });
const leafPem = certificate({ key: leaf.publicKey, signer: ca.privateKey });
const evidenceToken = "evidence-test-only-" + "e".repeat(48), sourceToken = "source-test-only-" + "s".repeat(48);
const proposalId = "10000000-0000-4000-8000-000000000001";
const missing = () => { throw new EvidenceReviewError(404, "fixture_missing", "Synthetic test proposal is absent"); };

async function files(cert = leafPem, key = leaf.privateKey) {
  const directory = await mkdtemp(join(tmpdir(), "catalog-tls-test-"));
  const certificateFile = join(directory, "certificate"), keyFile = join(directory, "key");
  await writeFile(certificateFile, cert, { mode: 0o600 });
  await writeFile(keyFile, key.export({ format: "pem", type: "pkcs8" }), { mode: 0o600 });
  return { directory, certificateFile, keyFile };
}

test("private TLS listener requires trust, exact hostname and distinct machine credentials", async () => {
  assert.equal(new X509Certificate(leafPem).verify(ca.publicKey), true);
  const fixture = await files(); let evidenceCalls = 0, sourceCalls = 0;
  const app = await buildCatalogProviderTlsApp({ ...fixture, credentials: { evidenceToken, sourceToken },
    provider: { evidence: async () => { evidenceCalls++; return missing(); }, source: async () => { sourceCalls++; return missing(); } } });
  try {
    await app.listen({ port: 0, host: "127.0.0.1" });
    const address = app.server.address(); assert.ok(address && typeof address !== "string");
    const send = (path: string, options: { token?: string; cookie?: string; hostname?: string; trust?: string; body?: string; method?: string } = {}) => new Promise<number>((resolve, reject) => {
      const req = request({ host: "127.0.0.1", port: address.port, servername: options.hostname ?? "rockingest-provider", ca: options.trust ?? caPem,
        method: options.method ?? "POST", path, agent: false,
        headers: { "content-type": "application/json", ...(options.token ? { authorization: `Bearer ${options.token}` } : {}), ...(options.cookie ? { cookie: options.cookie } : {}) } }, res => {
          res.resume(); res.on("end", () => resolve(res.statusCode!));
        });
      req.setTimeout(3_000, () => req.destroy(new Error("TLS test request timed out")));
      req.on("error", reject); req.end(options.body ?? "{}");
    });
    const evidence = `/internal/v1/catalog-evidence/${proposalId}`;
    assert.equal(await send(evidence, { token: evidenceToken }), 404); assert.equal(evidenceCalls, 1);
    assert.equal(await send("/internal/v1/catalog-source", { token: sourceToken }), 404); assert.equal(sourceCalls, 1);
    for (const token of [undefined, sourceToken, "unrelated-machine-credential"]) {
      assert.equal(await send(evidence, token ? { token } : {}), 401);
    }
    assert.equal(await send(evidence, { token: evidenceToken, cookie: "__Host-topomare-session=browser-cookie" }), 401);
    assert.equal(await send("/internal/v1/catalog-source", { token: evidenceToken }), 401);
    assert.equal(await send(evidence, { token: evidenceToken, body: JSON.stringify({ oversized: "x".repeat(70_000) }) }), 413);
    for (const path of ["/health", "/api/internal/evidence/subjects", "/api/internal/runtime/settings", "/api/v1/auth/session"]) {
      assert.equal(await send(path, { token: evidenceToken, method: "GET" }), 404);
    }
    await assert.rejects(send(evidence, { token: evidenceToken, hostname: "another-provider" }), /Hostname\/IP does not match/u);
    const wrong = keys();
    await assert.rejects(send(evidence, { token: evidenceToken, trust: certificate({ key: wrong.publicKey, signer: wrong.privateKey, ca: true }) }));
    assert.equal(evidenceCalls, 1); assert.equal(sourceCalls, 1);
  } finally { await app.close(); await rm(fixture.directory, { recursive: true, force: true }); }
});

test("private TLS startup rejects invalid identity, key, validity and CA leaves", async () => {
  const cases = [
    [certificate({ key: leaf.publicKey, signer: ca.privateKey, hostname: "wrong-provider" }), leaf.privateKey],
    [certificate({ key: leaf.publicKey, signer: ca.privateKey, expired: true }), leaf.privateKey],
    [caPem, ca.privateKey], [leafPem, ca.privateKey]
  ] as const;
  for (const [cert, key] of cases) {
    const fixture = await files(cert, key);
    try {
      await assert.rejects(buildCatalogProviderTlsApp({ ...fixture, credentials: { evidenceToken, sourceToken }, provider: { evidence: async () => missing(), source: async () => missing() } }), /certificate, key, hostname, or validity is invalid/u);
    } finally { await rm(fixture.directory, { recursive: true, force: true }); }
  }
});

test("private runtime reads enforce regular single-link bounded files and secret permissions", async () => {
  const directory = await mkdtemp(join(tmpdir(), "runtime-token-test-")); const file = join(directory, "token");
  try {
    await writeFile(file, evidenceToken, { mode: 0o600 });
    assert.equal(await readRuntimeToken(file), evidenceToken);
    await assert.rejects(readPrivateRuntimeFile(file, 8), /type or size/u);
    await symlink(file, join(directory, "alias"));
    await assert.rejects(readRuntimeToken(join(directory, "alias")), /type or size/u);
    await link(file, join(directory, "hardlink"));
    await assert.rejects(readRuntimeToken(file), /type or size/u);
    await rm(join(directory, "hardlink"));
    await chmod(file, 0o644); await assert.rejects(readRuntimeToken(file), /permissions/u);
    await chmod(file, 0o400); assert.equal(await readRuntimeToken(file), evidenceToken);
    await assert.rejects(readPrivateRuntimeFile(directory, 4096), /type or size/u);
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('V2 seal proof requires its own versioned request and private credential',async()=>{
  const fixture=await files();let calls=0;
  const app=await buildCatalogProviderTlsApp({...fixture,credentials:{evidenceToken,sourceToken},provider:{evidence:async()=>missing(),source:async()=>missing()},
    approvedProof:async raw=>{calls++;return raw;}});
  try{
    const payload={schemaVersion:2,contract:'rockingest.approval-seal.request.v2',idempotencyKey:proposalId,payloadSha256:'a'.repeat(64),authorizationId:proposalId};
    const send=(body:unknown,headers:Record<string,string>={authorization:`Bearer ${evidenceToken}`})=>app.inject({method:'POST',url:'/internal/v2/approval-seal',headers,payload:body as Record<string,unknown>});
    assert.equal((await send(payload)).statusCode,200);
    assert.equal((await send({...payload,schemaVersion:1})).statusCode,400);
    assert.equal((await send(payload,{authorization:`Bearer ${sourceToken}`})).statusCode,401);
    assert.equal((await send(payload,{authorization:`Bearer ${evidenceToken}`,cookie:'browser-session=fixture'})).statusCode,401);
    assert.equal(calls,1);
  }finally{await app.close();await rm(fixture.directory,{recursive:true,force:true});}
});
