import test from "node:test";
import assert from "node:assert/strict";
import { localReleaseTargets, sha256 } from "../lib/local-release-contract.mjs";
import { RELEASE_CHECKS } from "../lib/local-verification.mjs";
import { promoteRetainedAssets, retainedAssetContainerArgs, validateRetainedAssetCleanup,
  validateRetainedAssetContainer, validateRetainedAssetImage, validateRetainedAssetInputs,
  validateRetainedAssetInventory, validateRetainedAssetRecord, validateRetainedAssetResult,
  validateRetainedAssetRuntime, validateRetainedAssetSecretMetadata } from "../../ops/local-release/retained-assets.mjs";

const runId = "11111111-1111-4111-8111-111111111111", pageId = "22222222-2222-4222-8222-222222222222";
const owner = "33333333-3333-4333-8333-333333333333";
const digest = `sha256:${"a".repeat(64)}`, imageId = `sha256:${"b".repeat(64)}`;
const source = { commit: "c".repeat(40), tree: "d".repeat(40) };
const signer = { namespace: "topomare-local-release-v1", principal: "production-host-release",
  privateKeyFile: "/etc/topomare/signing/key", allowedSignersFile: "/etc/topomare/signing/allowed",
  allowedSignersSha256: "e".repeat(64) };
const registry = "169.254.74.1:5055/topomare";
const networkName = "topomare-rockingest-database-v1", volume = "topomare-rockingest-evidence-v1";
const secret = "/etc/topomare/rockingest/secrets/rockingest-runtime-database-url";
const networkId = "5".repeat(64), databaseId = "6".repeat(64), containerId = "7".repeat(64);
const verification = { schemaVersion: "rockingest.local-verification.v1", ok: true, source,
  baseCommit: "f".repeat(40), protectedBaseline: true, triggerFixed: true,
  checks: RELEASE_CHECKS.map(name => ({ name, ok: true, exitCode: 0, logSha256: "0".repeat(64) })) };
const verificationBytes = Buffer.from(JSON.stringify(verification));
function inventoryFixture() {
  return { schemaVersion: "rockingest.oci-release-inventory.v4", createdAt: "2026-09-15T00:00:00.000Z",
    source: { ...source }, composeSha256: "0".repeat(64), codexCliVersion: "0.153.4", registry,
    cutoverPhase: "evidence_review", migrationCeiling: "038_priority_ingestion_checkpoints.sql", verificationSha256: sha256(verificationBytes),
    providerContracts: { browserBoundaryVersion: 3, catalogProposalVersion: 2, platformCommit: "1".repeat(40), rockdbCommit: "2".repeat(40) },
    artifacts: localReleaseTargets(registry).map(target => ({ role: target.role, runtimeKey: target.runtimeKey,
      reference: `${target.repository}@${digest}`, digest, archive: `${target.role}.oci.tar`, archiveBytes: 100,
      archiveSha256: "3".repeat(64), metadata: `${target.role}.metadata.json`, metadataBytes: 100, metadataSha256: "4".repeat(64),
      dockerfileSha256: "5".repeat(64), attestations: Object.fromEntries(["sbom", "provenance"].map(kind => [kind, {
        digest, subjectDigest: digest, reference: `${target.repository}@${digest}`,
        predicateType: kind === "sbom" ? "https://spdx.dev/Document" : "https://slsa.dev/provenance/v1",
      }])) })) };
}
function fixture() {
  const inventory = inventoryFixture(), artifact = inventory.artifacts.find(item => item.role === "ingestion");
  const target = localReleaseTargets(registry).find(item => item.role === "ingestion");
  const receipt = { schemaVersion: "rockingest.local-image.v1", verifiedAt: inventory.createdAt, source: { ...source },
    role: "ingestion", immutableReference: artifact.reference, digest, imageId, dockerfile: target.dockerfile,
    dockerfileSha256: artifact.dockerfileSha256, buildReceiptSha256: artifact.metadataSha256, signerPrincipal: signer.principal };
  const imageInspect = { Id: imageId, RepoDigests: [artifact.reference], Os: "linux", Architecture: "amd64",
    Config: { User: "62005:62005", Labels: { "org.opencontainers.image.revision": source.commit, "de.topomare.source.tree": source.tree } } };
  const model = { name: "rockingest", services: {
    "ingestion-worker": { image: artifact.reference, user: "62005:62005", networks: { database: {} },
      secrets: [{ source: "runtime_database_url", target: "runtime-database-url" }],
      volumes: [{ type: "volume", source: "immutable_evidence", target: "/var/lib/rockingest/evidence" }] },
    database: { image: inventory.artifacts[0].reference, networks: { database: {} } } },
    secrets: { runtime_database_url: { file: secret } },
    volumes: { immutable_evidence: { name: volume, external: true } }, networks: { database: { name: networkName, external: true } } };
  const database = { Id: databaseId, State: { Running: true, OOMKilled: false }, Config: { Image: inventory.artifacts[0].reference,
    Labels: { "com.docker.compose.project": "rockingest", "com.docker.compose.service": "database" } },
    NetworkSettings: { Networks: { [networkName]: { NetworkID: networkId } } } };
  const network = { Id: networkId, Name: networkName, Internal: true, Driver: "bridge", Scope: "local", Containers: { [databaseId]: {} } };
  const image = validateRetainedAssetImage(inventory, receipt, imageInspect, signer);
  const runtime = validateRetainedAssetRuntime(model, database, network, inventory);
  return { inventory, receipt, imageInspect, model, database, network, image, runtime };
}
function inputFixture() {
  return { config: { schemaVersion: "rockingest.local-release-authority.v1", registry,
    artifactsRoot: "/srv/topomare-data/release-authority/artifacts" },
    profile: { storage: { bulk: { mountPoint: "/srv/topomare-data", filesystemUuid: runId, luksUuid: pageId } },
      security: { localReleaseSigner: signer } }, signer, runId, pageId, execute() { throw new Error("must not execute"); }, signBlob() {} };
}
function inspectFixture() {
  const { image, runtime } = fixture(), args = retainedAssetContainerArgs({ owner, runId, pageId, image, runtime });
  const imageIndex = args.indexOf(image.reference);
  return { Id: containerId, Name: `/rockingest-retained-assets-${owner}`, Image: imageId,
    Config: { Image: image.reference, User: "62005:62005", Entrypoint: ["/bin/sh"], Cmd: args.slice(imageIndex + 1),
      Labels: { "topomare.rockingest.retained-assets-owner": owner, "topomare.rockingest.retained-run": runId, "topomare.rockingest.retained-page": pageId } },
    HostConfig: { ReadonlyRootfs: true, Privileged: false, CapDrop: ["ALL"], CapAdd: null, SecurityOpt: ["no-new-privileges:true"],
      NanoCpus: 1_000_000_000, Memory: 1024 ** 3, MemorySwap: 1024 ** 3, PidsLimit: 64, NetworkMode: networkId,
      PortBindings: {}, ExtraHosts: null, Binds: null, Devices: [], DeviceRequests: null, VolumesFrom: null, PidMode: "", RestartPolicy: { Name: "no" },
      Tmpfs: { "/tmp": args[args.indexOf("--tmpfs") + 1].slice(5) }, LogConfig: { Type: "local", Config: { "max-size": "128k", "max-file": "1" } } },
    NetworkSettings: { Networks: { [networkName]: { NetworkID: networkId } } }, Mounts: [
      { Type: "bind", Source: secret, Destination: "/run/secrets/runtime-database-url", RW: false, Propagation: "rprivate" },
      { Type: "volume", Name: volume, Destination: "/var/lib/rockingest/evidence", RW: true },
    ] };
}
function mutations(value, list, validate) { for (const mutation of list) { const changed = structuredClone(value); mutation(changed); assert.throws(() => validate(changed), undefined, String(mutation)); } }

test("only two canonical UUID inputs enter the controller; no caller command/image/path/environment", async () => {
  const input = inputFixture(); assert.equal(validateRetainedAssetInputs(input), input);
  for (const value of [runId.toUpperCase().replace("1", "A"), ` ${runId}`, runId.replaceAll("-", ""), `${runId}\n`, "--help", "$(id)", null, 42]) {
    await assert.rejects(promoteRetainedAssets({ ...input, runId: value }), /input_uuid/u);
    assert.throws(() => validateRetainedAssetInputs({ ...input, pageId: value }), /input_uuid/u);
  }
  for (const key of ["image", "command", "path", "env", "timeout", "actor", "containerName"]) {
    await assert.rejects(promoteRetainedAssets({ ...input, [key]: "untrusted" }), /input_keys/u);
  }
  assert.throws(() => validateRetainedAssetInputs({ ...input, config: { ...input.config, artifactsRoot: "/tmp/evidence" } }), /artifacts_root/u);
  assert.throws(() => validateRetainedAssetInputs({ ...input, signer: { ...signer, principal: "other" } }), /signer_profile/u);
});

test("active service and signed inventory require the exact evidence V2/038 phase", () => {
  const { inventory } = fixture();
  const service = { ok: true, service: "rockingest", commit: source.commit, releaseSetSha256: "8".repeat(64) };
  assert.equal(validateRetainedAssetInventory(inventory, registry, service).role, "ingestion");
  mutations(inventory, [v => { v.migrationCeiling = "036_reconciliation_coordinator.sql"; },
    v => { v.cutoverPhase = "local_parser_releases"; v.migrationCeiling = "030_local_parser_releases.sql"; v.providerContracts.catalogProposalVersion = 1; },
    v => { v.providerContracts.catalogProposalVersion = 1; }, v => { v.source.tree = "main"; },
    v => { v.artifacts[4].reference = "image:latest"; }, v => { v.artifacts.splice(4, 1); }], v => validateRetainedAssetInventory(v, registry, service));
  assert.throws(() => validateRetainedAssetInventory(inventory, "127.0.0.1:5055/topomare", service));
  for (const change of [{ ok: false }, { service: "rockdb" }, { commit: "9".repeat(40) }, { releaseSetSha256: "" }]) {
    assert.throws(() => validateRetainedAssetInventory(inventory, registry, { ...service, ...change }));
  }
});

test("ingestion requires its source-bound build receipt, image ID, RepoDigest, Linux architecture and rootless user", () => {
  const { inventory, receipt, imageInspect } = fixture();
  mutations(imageInspect, [v => { v.RepoDigests = []; }, v => { v.Id = digest; }, v => { v.Config.User = "0:0"; },
    v => { v.Config.Labels["org.opencontainers.image.revision"] = "9".repeat(40); },
    v => { v.Config.Labels["de.topomare.source.tree"] = "9".repeat(40); }, v => { v.Architecture = "arm64"; }, v => { v.Os = "windows"; }],
  v => validateRetainedAssetImage(inventory, receipt, v, signer));
  mutations(receipt, [v => { v.role = "automation"; }, v => { v.signerPrincipal = "other-host"; },
    v => { v.source.commit = "9".repeat(40); }, v => { v.buildReceiptSha256 = "9".repeat(64); },
    v => { v.dockerfile = "test/Dockerfile"; }, v => { v.extra = true; }], v => validateRetainedAssetImage(inventory, v, imageInspect, signer));
});

test("only the current Compose database network, runtime secret and immutable evidence volume are admitted", () => {
  const { inventory, model, database, network } = fixture();
  mutations(model, [v => { v.name = "other"; }, v => { v.services["ingestion-worker"].networks.egress = {}; },
    v => { v.services["ingestion-worker"].image = v.services.database.image; }, v => { v.services["ingestion-worker"].build = "."; },
    v => { v.services["ingestion-worker"].secrets.push({ source: "api_database_url" }); },
    v => { v.services["ingestion-worker"].volumes[0].type = "bind"; },
    v => { v.secrets.runtime_database_url.file = "/tmp/forged-secret"; }, v => { v.volumes.immutable_evidence.name = "other"; },
    v => { v.networks.database.external = false; }, v => { v.services.database.networks.egress = {}; }],
  v => validateRetainedAssetRuntime(v, database, network, inventory));
  mutations(database, [v => { v.State.Running = false; }, v => { v.State.OOMKilled = true; },
    v => { v.Config.Labels["com.docker.compose.service"] = "api"; }, v => { v.Config.Image = "database:latest"; },
    v => { v.NetworkSettings.Networks.other = { NetworkID: networkId }; }, v => { v.NetworkSettings.Networks[networkName].NetworkID = "8".repeat(64); }],
  v => validateRetainedAssetRuntime(model, v, network, inventory));
  mutations(network, [v => { v.Internal = false; }, v => { v.Driver = "host"; }, v => { v.Scope = "swarm"; },
    v => { v.Id = "8".repeat(64); }, v => { v.Containers = {}; }, v => { v.Name = "other"; }],
  v => validateRetainedAssetRuntime(model, database, v, inventory));
});

test("the established runtime secret is a direct, private 62005:62005 mode 0400 file", () => {
  const metadata = { uid: 62005, gid: 62005, mode: 0o100400, size: 131, nlink: 1,
    isFile: () => true, isSymbolicLink: () => false };
  assert.equal(validateRetainedAssetSecretMetadata(metadata), metadata);
  for (const change of [{ uid: 0 }, { gid: 0 }, { mode: 0o100440 }, { mode: 0o100600 }, { mode: 0o100444 },
    { nlink: 2 }, { size: 0 }, { size: 16385 }, { isFile: () => false }, { isSymbolicLink: () => true }]) {
    assert.throws(() => validateRetainedAssetSecretMetadata({ ...metadata, ...change }), /secret_metadata/u);
  }
});

test("the constructed Docker argv fixes every resource bound and invokes only the installed retained-page module", () => {
  const { image, runtime } = fixture();
  const args = retainedAssetContainerArgs({ owner, runId, pageId, image, runtime });
  assert.deepEqual(args.slice(0, 6), ["run", "--detach", "--pull=never", "--name", `rockingest-retained-assets-${owner}`, "--label"]);
  for (const [flag, value] of [["--network", networkId], ["--user", "62005:62005"], ["--cap-drop", "ALL"],
    ["--security-opt", "no-new-privileges"], ["--cpus", "1"], ["--memory", "1024m"], ["--memory-swap", "1024m"],
    ["--pids-limit", "64"], ["--stop-timeout", "1"], ["--restart", "no"], ["--entrypoint", "/bin/sh"]]) {
    assert.equal(args.filter(value => value === flag).length, 1); assert.equal(args[args.indexOf(flag) + 1], value);
  }
  assert.ok(args.includes("--read-only"));
  assert.equal(args.filter(value => value === "--mount").length, 2);
  assert.ok(args.includes(`type=bind,source=${secret},target=/run/secrets/runtime-database-url,readonly,bind-propagation=rprivate`));
  assert.ok(args.includes(`type=volume,source=${volume},target=/var/lib/rockingest/evidence,volume-nocopy`));
  assert.ok(args.includes("/tmp:rw,noexec,nosuid,nodev,size=256m,uid=62005,gid=62005,mode=0700"));
  const index = args.indexOf(image.reference);
  assert.deepEqual(args.slice(index + 3), ["retained-assets", "--ingestion-run-id", runId, "--source-page-id", pageId]);
  assert.equal(args[index + 2], 'exec 2>&1\nDATABASE_URL="$(cat /run/secrets/runtime-database-url)"\nexport DATABASE_URL\nexec timeout --signal=KILL 120s python -m climbing_ingest_worker.promote_retained_assets "$@"');
  assert.equal(args[index + 1], "-euc");
  for (const forbidden of ["--privileged", "--publish", "-p", "--pid", "--device", "--volume", "--env-file", "--network=host", "docker.sock"]) {
    assert.ok(!args.some(arg => arg === forbidden || arg.includes("docker.sock")));
  }
  const env = args.flatMap((arg, index) => arg === "--env" ? [args[index + 1]] : []);
  assert.deepEqual(env, ["STORAGE_DIR=/var/lib/rockingest/evidence", "PYTHONDONTWRITEBYTECODE=1",
    "OMP_NUM_THREADS=1", "OPENBLAS_NUM_THREADS=1", "MKL_NUM_THREADS=1", "NUMEXPR_NUM_THREADS=1", "MALLOC_ARENA_MAX=2"]);
});

test("Docker argv rejects replacement image, network, secret, volume and UUIDs even at the pure construction boundary", () => {
  const { image, runtime } = fixture();
  for (const change of [{ reference: "attacker:latest" }, { imageId: "latest" }, { digest: `sha256:${"9".repeat(64)}` }]) {
    assert.throws(() => retainedAssetContainerArgs({ owner, runId, pageId, image: { ...image, ...change }, runtime }));
  }
  for (const change of [{ network: "host" }, { networkId: "none" }, { secret: "/etc/shadow" }, { volume: "other" }, { databaseId: "" }]) {
    assert.throws(() => retainedAssetContainerArgs({ owner, runId, pageId, image, runtime: { ...runtime, ...change } }));
  }
  assert.throws(() => retainedAssetContainerArgs({ owner: "../../other", runId, pageId, image, runtime }));
});

test("observed Docker policy must preserve limits, exact mounts/network and literal command", () => {
  const { image, runtime } = fixture(), observed = inspectFixture(), binding = { owner, runId, pageId, image, runtime };
  assert.equal(validateRetainedAssetContainer(observed, binding), observed);
  mutations(observed, [v => { v.HostConfig.Privileged = true; }, v => { v.HostConfig.MemorySwap *= 2; },
    v => { v.HostConfig.ReadonlyRootfs = false; }, v => { v.HostConfig.CapAdd = ["SYS_ADMIN"]; }, v => { v.HostConfig.NanoCpus *= 2; },
    v => { v.HostConfig.PidsLimit = 0; }, v => { v.HostConfig.PortBindings = { "80/tcp": [{}] }; },
    v => { v.HostConfig.Tmpfs["/tmp"] = "size=2g"; }, v => { v.HostConfig.Devices = [{}]; },
    v => { v.HostConfig.LogConfig.Config["max-file"] = "10"; }, v => { v.HostConfig.PidMode = "host"; },
    v => { v.NetworkSettings.Networks.egress = { NetworkID: networkId }; }, v => { v.Mounts[0].RW = true; },
    v => { v.Mounts[1].Name = "other"; }, v => { v.Mounts.push({ Type: "bind", Source: "/", Destination: "/host", RW: false }); },
    v => { v.Config.Cmd[1] = "exec shell"; }, v => { v.Config.User = "root"; }], v => validateRetainedAssetContainer(v, binding));
});

test("cleanup never removes a container without the exact owner, name, image reference and ID binding", () => {
  const { image } = fixture(), observed = inspectFixture();
  assert.equal(validateRetainedAssetCleanup(observed, { owner, image }), containerId);
  mutations(observed, [v => { v.Config.Labels["topomare.rockingest.retained-assets-owner"] = runId; },
    v => { v.Name = "/production-database"; }, v => { v.Config.Image = "other:latest"; },
    v => { v.Image = digest; }, v => { v.Id = "--all"; }], v => validateRetainedAssetCleanup(v, { owner, image }));
});

test("retained attempt requires byte-exact active inventory, source, and successful independently bound verification", () => {
  const { inventory } = fixture(), activeBytes = Buffer.from(JSON.stringify(inventory));
  const record = { source: { ...source }, inventorySha256: sha256(activeBytes), envelopeSha256: "9".repeat(64), verifiedAt: inventory.createdAt };
  assert.doesNotThrow(() => validateRetainedAssetRecord(record, activeBytes, activeBytes, verificationBytes, inventory));
  mutations(record, [v => { v.source.tree = "9".repeat(40); }, v => { v.inventorySha256 = "9".repeat(64); },
    v => { v.envelopeSha256 = ""; }, v => { v.verifiedAt = "invalid"; }, v => { v.extra = true; }],
  v => validateRetainedAssetRecord(v, activeBytes, activeBytes, verificationBytes, inventory));
  assert.throws(() => validateRetainedAssetRecord(record, Buffer.concat([activeBytes, Buffer.from("\n")]), activeBytes, verificationBytes, inventory));
  assert.throws(() => validateRetainedAssetRecord(record, activeBytes, activeBytes, Buffer.from("{}"), inventory));
  const failedVerification = Buffer.from(JSON.stringify({ ...verification, ok: false }));
  assert.throws(() => validateRetainedAssetRecord(record, activeBytes, activeBytes, failedVerification,
    { ...inventory, verificationSha256: sha256(failedVerification) }));
});

test("bounded success result binds the original run/page and explicitly creates no human stamp", () => {
  const value = { state: "completed", artifactId: owner, sourceDocumentId: owner, ingestionRunId: runId, sourcePageId: pageId,
    assetIds: [owner], humanStampCreated: false };
  assert.deepEqual(validateRetainedAssetResult(JSON.stringify(value), 0, runId, pageId), value);
  mutations(value, [v => { v.ingestionRunId = pageId; }, v => { v.sourcePageId = runId; }, v => { v.humanStampCreated = true; },
    v => { delete v.humanStampCreated; }, v => { v.assetIds = ["invalid"]; }, v => { v.assetIds = Array.from({ length: 1025 }, () => owner); },
    v => { v.artifactId = "invalid"; }, v => { v.actor = owner; }, v => { v.state = "accepted"; }],
  v => validateRetainedAssetResult(JSON.stringify(v), 0, runId, pageId));
  for (const code of [1, 75, 137, 255]) assert.throws(() => validateRetainedAssetResult(JSON.stringify(value), code, runId, pageId));
  assert.throws(() => validateRetainedAssetResult(" ".repeat(64 * 1024 + 1), 0, runId, pageId));
  assert.throws(() => validateRetainedAssetResult(JSON.stringify(value) + "\n{}", 0, runId, pageId));
});

test("admission pause is only exact worker pause JSON together with exit75", () => {
  const value = { state: "paused", reason: "heavy_job_admission" };
  assert.deepEqual(validateRetainedAssetResult(JSON.stringify(value), 75, runId, pageId), value);
  for (const change of [{ state: "completed" }, { reason: "" }, { reason: "x".repeat(501) }, { reason: "\nsecret" }, { actor: owner }]) {
    assert.throws(() => validateRetainedAssetResult(JSON.stringify({ ...value, ...change }), 75, runId, pageId));
  }
  for (const code of [0, 1, 137]) assert.throws(() => validateRetainedAssetResult(JSON.stringify(value), code, runId, pageId));
});
