import assert from "node:assert/strict";
import { access, readFile } from "node:fs/promises";
import test from "node:test";
import {
  releaseTargets,
  validateInventoryShape,
  validatePublicationIndex,
  validatePublicationReceipt,
  validateReleasePriceCatalog
} from "../release-build-contract.mjs";

const releaseCatalog = JSON.parse(await readFile(
  new URL("../../ops/production/model-price-catalog.v1.json", import.meta.url),
  "utf8"
));

test("release build covers every core Rockingest production image", () => {
  assert.deepEqual(releaseTargets.map((target) => target.role),
    ["database", "api", "web", "gateway", "ingestion", "web-capture", "automation"]);
  assert.equal(new Set(releaseTargets.map((target) => target.runtimeKey)).size,
    releaseTargets.length);
  assert.equal(releaseTargets.length, 7);
});

test("database image pins supported PostGIS and patched Restic build inputs", async () => {
  const dockerfile = await readFile(
    new URL("../../ops/images/Dockerfile.database", import.meta.url),
    "utf8"
  );

  assert.match(dockerfile,
    /^FROM docker\.io\/library\/golang@sha256:[a-f0-9]{64} AS restic-builder$/mu);
  assert.match(dockerfile,
    /^FROM docker\.io\/library\/postgres@sha256:[a-f0-9]{64}$/mu);
  assert.match(dockerfile, /RESTIC_SOURCE_COMMIT=[a-f0-9]{40}/u);
  assert.match(dockerfile,
    /ADD --checksum=sha256:[a-f0-9]{64}[\s\S]+restic\/archive\/[a-f0-9]{40}\.tar\.gz/u);
  assert.match(dockerfile, /RESTIC_X_CRYPTO_VERSION=v0\.55\.0/u);
  assert.match(dockerfile, /RESTIC_X_NET_VERSION=v0\.57\.0/u);
  assert.match(dockerfile, /RESTIC_X_TEXT_VERSION=v0\.41\.0/u);
  assert.match(dockerfile, /RESTIC_GRPC_VERSION=v1\.83\.1/u);
  assert.match(dockerfile, /GOSU_SOURCE_COMMIT=[a-f0-9]{40}/u);
  assert.match(dockerfile,
    /ADD --checksum=sha256:[a-f0-9]{64}[\s\S]+gosu\/archive\/[a-f0-9]{40}\.tar\.gz/u);
  assert.match(dockerfile, /GOTOOLCHAIN=local/u);
  assert.match(dockerfile, /go mod verify/u);
  assert.match(dockerfile, /-buildvcs=false -trimpath -tags disable_grpc_modules/u);
  assert.match(dockerfile, /GOSU_VERSION \(go1\.27\.1 on linux\/amd64; gc\)/u);
  assert.match(dockerfile, /POSTGIS_VERSION=3\.6\.4\+dfsg-2\.pgdg12\+1/u);
  assert.match(dockerfile, /apt-get dist-upgrade -y/u);
  assert.doesNotMatch(dockerfile, /postgis\/postgis@/u);
  assert.doesNotMatch(dockerfile, /restic_\$\{?RESTIC_VERSION/u);
});

test("API runtime does not retain unused Node package managers", async () => {
  const dockerfile = await readFile(
    new URL("../../apps/api/Dockerfile", import.meta.url),
    "utf8"
  );
  const runtimeStage = dockerfile.slice(dockerfile.indexOf(" AS runtime"));

  assert.match(runtimeStage, /npm ci --omit=dev/u);
  assert.match(runtimeStage, /rm -rf[\s\S]+\/usr\/local\/lib\/node_modules\/npm/u);
  assert.match(runtimeStage, /\/usr\/local\/lib\/node_modules\/corepack/u);
  assert.match(runtimeStage, /\/opt\/yarn-v1\.22\.22/u);
  for (const executable of ["corepack", "npm", "npx", "pnpm", "pnpx", "yarn", "yarnpkg"]) {
    assert.match(runtimeStage, new RegExp(`/usr/local/bin/${executable}`, "u"));
  }
  assert.doesNotMatch(runtimeStage, /CMD \["npm"/u);
});

test("public Caddy runtimes rebuild the pinned release with patched Go inputs", async () => {
  const dockerfiles = await Promise.all([
    "../../apps/web/Dockerfile",
    "../../ops/images/Dockerfile.gateway"
  ].map((path) => readFile(new URL(path, import.meta.url), "utf8")));

  for (const dockerfile of dockerfiles) {
    assert.match(dockerfile,
      /^FROM docker\.io\/library\/golang@sha256:[a-f0-9]{64} AS caddy-builder$/mu);
    assert.match(dockerfile, /CADDY_VERSION=v2\.11\.4/u);
    assert.match(dockerfile, /CADDY_SOURCE_COMMIT=[a-f0-9]{40}/u);
    assert.match(dockerfile,
      /ADD --checksum=sha256:[a-f0-9]{64}[\s\S]+caddy\/archive\/[a-f0-9]{40}\.tar\.gz/u);
    assert.match(dockerfile, /CADDY_X_CRYPTO_VERSION=v0\.55\.0/u);
    assert.match(dockerfile, /CADDY_X_NET_VERSION=v0\.57\.0/u);
    assert.match(dockerfile, /CADDY_X_TEXT_VERSION=v0\.41\.0/u);
    assert.match(dockerfile, /CADDY_GRPC_VERSION=v1\.83\.1/u);
    assert.match(dockerfile, /go mod verify/u);
    assert.match(dockerfile, /-buildvcs=false -trimpath/u);
    assert.match(dockerfile,
      /-X github\.com\/caddyserver\/caddy\/v2\.CustomVersion=\$CADDY_VERSION/u);
    assert.match(dockerfile,
      /^FROM caddy@sha256:98eb57d882ccd5213d1688764db10c1ca2c58a1ca3a6717a3411ad798f7a423a$/mu);
    assert.match(dockerfile,
      /COPY --from=caddy-builder[\s\S]+\/usr\/local\/bin\/caddy \/usr\/bin\/caddy/u);
    assert.match(dockerfile, /apk upgrade --no-cache/u);
    assert.match(dockerfile, /test -z "\$\(getcap \/usr\/bin\/caddy\)"/u);
  }
});

test("worker runtimes refresh vulnerable OS and package-manager inputs", async () => {
  const [ingestion, capture, automation] = await Promise.all([
    "../../workers/ingestion/Dockerfile",
    "../../workers/web_capture/Dockerfile",
    "../../workers/auto_patch/Dockerfile"
  ].map((path) => readFile(new URL(path, import.meta.url), "utf8")));

  for (const dockerfile of [ingestion, capture, automation]) {
    assert.match(dockerfile, /apt-get dist-upgrade -y/u);
  }
  for (const dockerfile of [ingestion, capture]) {
    assert.match(dockerfile,
      /^FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79$/mu);
    assert.match(dockerfile, /setuptools==84\.0\.0/u);
    assert.match(dockerfile, /wheel==0\.48\.0/u);
  }
  for (const dockerfile of [ingestion, capture, automation]) {
    assert.match(dockerfile, /pip uninstall --yes pip setuptools wheel/u);
  }
  for (const dockerfile of [ingestion, capture]) {
    assert.match(dockerfile, /rm -rf \/usr\/local\/lib\/python3\.12\/ensurepip/u);
  }
  assert.match(automation,
    /^FROM node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef$/mu);
  assert.match(automation, /NPM_VERSION=12\.0\.2/u);
  for (const version of ["5.0.9", "10.3.1", "7.5.21"]) {
    assert.match(automation, new RegExp(`=${version.replaceAll(".", "\\.")}`, "u"));
  }
  assert.equal((automation.match(/ADD --checksum=sha256:[a-f0-9]{64}/gu) ?? []).length, 4);
  assert.match(automation, /registry\.npmjs\.org\/npm\/-\/npm-12\.0\.2\.tgz/u);
  assert.match(automation, /tar --extract --gzip --file \/tmp\/npm\.tgz/u);
  assert.match(automation, /pacote:"22\.0\.0"/u);
  assert.match(automation, /sigstore:"5\.0\.0"/u);
  assert.match(automation, /"tinyglobby\/node_modules\/picomatch":"4\.0\.5"/u);
  assert.match(automation, /PYTHON_SETUPTOOLS_VERSION=84\.0\.0/u);
  assert.match(automation, /PYTHON_WHEEL_VERSION=0\.48\.0/u);
  assert.doesNotMatch(automation, /^\s+python3-pip \\/mu);
  assert.match(automation, /apt-get purge -y --auto-remove python3-venv/u);
  assert.match(automation, /! command -v pip3/u);
  assert.match(automation, /test "\$\(npm --version\)" = "\$NPM_VERSION"/u);
});

test("automation image copies only source roots present in the release tree", async () => {
  const dockerfile = await readFile(
    new URL("../../workers/auto_patch/Dockerfile", import.meta.url),
    "utf8"
  );
  const copyLines = dockerfile.match(/^COPY\s+[^\n]+$/gmu) ?? [];
  assert.ok(copyLines.length > 0);
  for (const line of copyLines) {
    const fields = line.trim().split(/\s+/u);
    const sources = fields.slice(1, -1);
    assert.ok(sources.length > 0);
    for (const source of sources) {
      await assert.doesNotReject(() => access(
        new URL(`../../${source}`, import.meta.url)
      ), `missing automation image COPY source: ${source}`);
    }
  }
  assert.doesNotMatch(dockerfile, /ops\/auto-patch/u);
});

test("release vulnerability policy scans every image before publication", async () => {
  const [workflow, builder] = await Promise.all([
    readFile(new URL("../../.github/workflows/release-deploy.yml", import.meta.url), "utf8"),
    readFile(new URL("../build-production-release.mjs", import.meta.url), "utf8")
  ]);
  const actionUses = workflow.match(/uses: aquasecurity\/trivy-action@[a-f0-9]{40}/gu) ?? [];
  const scanPolicies = [...workflow.matchAll(
    /uses: aquasecurity\/trivy-action@[a-f0-9]{40}[^\n]*\n\s+with: \{ input: ([^,]+), severity: "HIGH,CRITICAL", exit-code: "1", ignore-unfixed: true, cache-dir: \/home\/runner\/work\/_temp\/trivy-cache \}/gu
  )].map((match) => match[1]);
  const expectedLayouts = releaseTargets.map((target) =>
    `/home/runner/work/_temp/rockingest-release/${target.role}.oci`);
  const expectedScanIds = [
    "scan_database", "scan_api", "scan_web", "scan_gateway", "scan_ingestion",
    "scan_capture", "scan_automation"
  ];

  assert.equal(actionUses.length, releaseTargets.length);
  assert.deepEqual(scanPolicies, expectedLayouts);
  assert.equal((workflow.match(/cache-dir: \/home\/runner\/work\/_temp\/trivy-cache/gu) ?? []).length,
    releaseTargets.length);
  for (const scanId of expectedScanIds) {
    assert.match(workflow, new RegExp(
      `id: ${scanId}\\n\\s+continue-on-error: true\\n\\s+uses: aquasecurity/trivy-action@`,
      "u"
    ));
    assert.match(workflow, new RegExp(
      `\\$\\{\\{ steps\\.${scanId}\\.outcome \\}\\}`,
      "u"
    ));
  }
  assert.match(workflow, /Release BuildKit cache before vulnerability scanning/u);
  assert.match(workflow, /docker buildx prune --all --force/u);
  assert.match(workflow, /docker image prune --all --force/u);
  const rehearsalCleanup = workflow.indexOf(
    "Release database rehearsal image before inventory build"
  );
  assert.ok(workflow.indexOf("Verify isolated database roles") < rehearsalCleanup);
  assert.ok(rehearsalCleanup < workflow.indexOf("Build the seven-image Inventory V2 release"));
  assert.match(builder,
    /for \(const target of releaseTargets\)[\s\S]+artifacts\.push\(await buildTarget\(target, outputPath\)\);[\s\S]+run\("docker", \["buildx", "prune", "--all", "--force"\]\);/u);
  for (const [index, target] of releaseTargets.entries()) {
    const preparation = `Prepare ${target.role === "api" ? "API" : target.role} OCI layout for vulnerability scanning`;
    const invocation = `scripts/prepare-oci-scan-layout.sh "$RUNNER_TEMP/rockingest-release" ${target.role}`;
    assert.match(workflow, new RegExp(preparation, "u"));
    assert.match(workflow, new RegExp(invocation.replace(/[.*+?^${}()|[\]\\]/gu, "\\$&"), "u"));
    assert.ok(workflow.indexOf(preparation) < workflow.indexOf(scanPolicies[index]));
    if (index > 0) {
      assert.ok(workflow.indexOf(scanPolicies[index - 1]) < workflow.indexOf(preparation));
    }
  }
  assert.ok(workflow.indexOf(scanPolicies.at(-1)) <
    workflow.indexOf("Enforce vulnerability scan gate"));
  assert.ok(workflow.indexOf("Enforce vulnerability scan gate") <
    workflow.indexOf("Publish all seven immutable digests"));
  assert.match(workflow, /for outcome in[\s\S]+\[\[ "\$outcome" == success \]\]/u);
});

test("release proves root-only database secret handoff using the built image", async () => {
  const workflow = await readFile(
    new URL("../../.github/workflows/release-deploy.yml", import.meta.url),
    "utf8"
  );
  const smoke = workflow.indexOf("Verify root-only database secret handoff before publication");
  assert.ok(smoke > workflow.indexOf("Install Skopeo and Cosign"));
  assert.ok(smoke < workflow.indexOf("Publish all seven immutable digests"));
  assert.match(workflow,
    /\.artifacts\[\] \| select\(\.role == "database"\) \| \.archive[\s\S]+\[\[ "\$database_archive" == database\.oci\.tar \]\]/u);
  assert.match(workflow,
    /skopeo copy --override-os linux --override-arch amd64[\s\S]+"oci-archive:\$RUNNER_TEMP\/rockingest-release\/\$database_archive"[\s\S]+"docker-daemon:\$smoke_reference"/u);
  assert.match(workflow,
    /sudo --preserve-env=CLIMBING_INGEST_PRODUCTION_DATABASE_IMAGE[\s\S]+bash scripts\/tests\/production-database-secrets-smoke\.sh/u);
});

test("release boundary suite restores the pruned pinned rehearsal database image", async () => {
  const workflow = await readFile(
    new URL("../../.github/workflows/release-deploy.yml", import.meta.url),
    "utf8"
  );
  const pinnedDatabase =
    "postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5";
  const cleanup = workflow.indexOf("Release BuildKit cache before vulnerability scanning");
  const boundary = workflow.indexOf(
    "Exercise image, browser, child, backup, and restore boundaries"
  );
  const pull = workflow.indexOf(
    'docker pull "$CLIMBING_INGEST_BACKUP_TEST_DATABASE_IMAGE"',
    boundary
  );
  const rehearsal = workflow.indexOf("npm run test:backup-restore-rehearsal", pull);

  assert.match(workflow, new RegExp(
    `CLIMBING_INGEST_BACKUP_TEST_DATABASE_IMAGE: ${pinnedDatabase.replaceAll(".", "\\.")}`,
    "u"
  ));
  assert.ok(cleanup > 0 && cleanup < boundary && boundary < pull && pull < rehearsal);
});

test("release evidence survives an Actions artifact quota failure", async () => {
  const workflow = await readFile(
    new URL("../../.github/workflows/release-deploy.yml", import.meta.url),
    "utf8"
  );
  assert.match(workflow, /contents: write/u);
  assert.match(workflow,
    /id: retain_evidence\n\s+continue-on-error: true\n\s+uses: actions\/upload-artifact@[a-f0-9]{40}/u);
  assert.match(workflow, /if: steps\.retain_evidence\.outcome == 'failure'/u);
  assert.match(workflow,
    /evidence_tag="rockingest-evidence-\$\{GITHUB_SHA\}-\$\{GITHUB_RUN_ID\}-\$\{GITHUB_RUN_ATTEMPT\}"/u);
  assert.match(workflow, /--target "\$GITHUB_SHA"/u);
  assert.match(workflow, /--draft --prerelease/u);
  assert.match(workflow, /rockingest-deployment-envelope\.tar\.gz/u);
  assert.match(workflow, /inventory\.json/u);
  assert.match(workflow,
    /sigstore\/cosign-installer@[a-f0-9]{40}[^\n]*\n\s+with:\n\s+cosign-release: v3\.1\.3/u);
  assert.equal(workflow.match(/cosign sign-blob --yes/gu)?.length, 2);
  assert.equal(workflow.match(/--bundle "\$RUNNER_TEMP\/(?:inventory|release)\.bundle"/gu)?.length, 2);
  assert.doesNotMatch(workflow, /--output-(?:signature|certificate)/u);
  assert.match(workflow,
    /inventory\.bundle release\.bundle release\.tar\.gz/u);
  assert.match(workflow, /--draft=false --prerelease/u);
  assert.doesNotMatch(workflow, /gh release upload[^\n]*--clobber/u);
});

test("provider contract checkouts cannot enter source identity or image build contexts", async () => {
  const [gitIgnore, dockerIgnore] = await Promise.all([
    readFile(new URL("../../.gitignore", import.meta.url), "utf8"),
    readFile(new URL("../../.dockerignore", import.meta.url), "utf8")
  ]);
  assert.match(gitIgnore, /^\.providers\/$/mu);
  assert.match(dockerIgnore, /^\.providers$/mu);
});

test("CI and release run Python suites only in pinned worker images", async () => {
  const [ci, release] = await Promise.all([
    readFile(new URL("../../.github/workflows/ci.yml", import.meta.url), "utf8"),
    readFile(new URL("../../.github/workflows/release-deploy.yml", import.meta.url), "utf8")
  ]);
  for (const workflow of [ci, release]) {
    assert.match(workflow,
      /npm run typecheck\n\s+npm run lint\n\s+npm run build\n\s+npm test/u);
    assert.doesNotMatch(workflow, /actions\/setup-python/u);
    assert.match(workflow, /docker run --rm --network none/u);
    assert.match(workflow, /--volume "\$GITHUB_WORKSPACE:\/workspace:ro"/u);
    assert.match(workflow, /--entrypoint \/app\/\.venv\/bin\/python/u);
    assert.match(workflow, /--entrypoint python/u);
    assert.match(workflow, /-m unittest discover -s workers\/ingestion\/tests/u);
    assert.match(workflow, /-m unittest discover -s workers\/web_capture\/tests/u);
  }
  assert.match(ci, /rockingest-automation-boundary:\$\{\{ github\.sha \}\}/u);
  assert.match(ci, /rockingest-web-capture-boundary:\$\{\{ github\.sha \}\}/u);
  assert.match(release, /"\$automation_reference"/u);
  assert.match(release, /"\$capture_reference"/u);
});

test("release preflight rejects malformed, future, and stale price catalogs", () => {
  assert.doesNotThrow(() => validateReleasePriceCatalog(
    releaseCatalog,
    new Date("2026-09-10T00:00:00.000Z")
  ));
  assert.throws(() => validateReleasePriceCatalog(
    releaseCatalog,
    new Date("2026-09-03T14:59:59.999Z")
  ), /price_catalog_not_effective/u);
  assert.throws(() => validateReleasePriceCatalog(
    releaseCatalog,
    new Date("2026-10-03T00:00:00.000Z")
  ), /price_catalog_stale/u);
  assert.throws(() => validateReleasePriceCatalog({
    ...releaseCatalog,
    unexpected: true
  }, new Date("2026-09-10T00:00:00.000Z")), /price_catalog_shape_invalid/u);
  assert.throws(() => validateReleasePriceCatalog({
    ...releaseCatalog,
    models: {
      ...releaseCatalog.models,
      "gpt-5.6-sol": {
        ...releaseCatalog.models["gpt-5.6-sol"],
        outputUsdPerMillionTokens: 19
      }
    }
  }, new Date("2026-09-10T00:00:00.000Z")), /price_catalog_rates_invalid:gpt-5\.6-sol/u);
});

test("release inventory is exact and digest-bound", () => {
  const artifacts = releaseTargets.map((target, index) => {
    const digest = `sha256:${String(index + 1).repeat(64).slice(0, 64)}`;
    return {
    role: target.role,
    runtimeKey: target.runtimeKey,
    reference: `${target.repository}@${digest}`,
    digest,
    archive: `${target.role}.oci.tar`,
    archiveBytes: 1,
    archiveSha256: "a".repeat(64),
    metadata: `${target.role}.metadata.json`,
    metadataBytes: 2,
    metadataSha256: "b".repeat(64),
    attestations: {
      sbom: {
        reference: `${target.repository}@sha256:${"a".repeat(64)}`,
        digest: `sha256:${"a".repeat(64)}`,
        predicateType: "https://spdx.dev/Document",
        subjectDigest: digest
      },
      provenance: {
        reference: `${target.repository}@sha256:${"b".repeat(64)}`,
        digest: `sha256:${"b".repeat(64)}`,
        predicateType: "https://slsa.dev/provenance/v0.2",
        subjectDigest: digest
      }
    }
  }});
  const inventory = {
    schemaVersion: "rockingest.oci-release-inventory.v2",
    createdAt: "2026-09-03T20:00:00.000Z",
    source: { commit: "c".repeat(40), tree: "d".repeat(40) },
    composeSha256: "e".repeat(64),
    priceCatalog: { version: "2026-09-03.1", sha256: "f".repeat(64) },
    codexCliVersion: "0.152.1",
    providerContracts: {
      browserBoundaryVersion: 2,
      catalogProposalVersion: 1,
      platformCommit: "1".repeat(40),
      rockdbCommit: "2".repeat(40)
    },
    artifacts,
  };
  assert.doesNotThrow(() => validateInventoryShape(inventory));
  assert.throws(() => validateInventoryShape({ ...inventory, artifacts: artifacts.slice(0, -1) }),
    /inventory_artifacts_invalid/u);
  const changed = structuredClone(inventory);
  changed.artifacts[4].reference = `${releaseTargets[4].repository}@sha256:${"f".repeat(64)}`;
  assert.throws(() => validateInventoryShape(changed), /inventory_artifact_invalid:ingestion/u);
  const wrongSubject = structuredClone(inventory);
  wrongSubject.artifacts[0].attestations.provenance.subjectDigest = `sha256:${"f".repeat(64)}`;
  assert.throws(() => validateInventoryShape(wrongSubject), /inventory_artifact_invalid:database/u);
  assert.throws(() => validateInventoryShape({ ...inventory, unexpected: true }),
    /inventory_schema_invalid/u);
  const extraAttestationField = structuredClone(inventory);
  extraAttestationField.artifacts[0].attestations.sbom.embeddedSecret = "must-not-enter-inventory";
  assert.throws(() => validateInventoryShape(extraAttestationField),
    /inventory_artifact_invalid:database/u);
});

test("publication evidence is exact, source-bound, and cannot carry extra material", () => {
  const source = { commit: "c".repeat(40), tree: "d".repeat(40) };
  const artifacts = releaseTargets.map((target, index) => {
    const digest = `sha256:${String(index + 1).repeat(64).slice(0, 64)}`;
    return {
      role: target.role,
      runtimeKey: target.runtimeKey,
      reference: `${target.repository}@${digest}`,
      digest,
      attestations: {
        sbom: { digest: `sha256:${"a".repeat(64)}` },
        provenance: { digest: `sha256:${"b".repeat(64)}` }
      }
    };
  });
  const inventory = { source, artifacts };
  const index = {
    schemaVersion: "rockingest.oci-publication-index.v1",
    source,
    receipts: releaseTargets.map((target) => `${target.role}.publication.json`)
  };
  assert.doesNotThrow(() => validatePublicationIndex(index, inventory));
  assert.throws(() => validatePublicationIndex({ ...index, extra: true }, inventory),
    /publication_index_invalid/u);

  const target = releaseTargets[0];
  const artifact = artifacts[0];
  const receipt = {
    schemaVersion: "rockingest.oci-publication-receipt.v1",
    publishedAt: "2026-09-03T20:00:00.000Z",
    source,
    role: target.role,
    immutableTag: `${target.repository}:rockingest-${source.tree}`,
    immutableReference: artifact.reference,
    digest: artifact.digest,
    attestations: artifact.attestations,
    attestationsVerified: true
  };
  assert.doesNotThrow(() => validatePublicationReceipt(receipt, target, artifact, source));
  assert.throws(() => validatePublicationReceipt({ ...receipt, secret: "forbidden" }, target,
    artifact, source), /publication_receipt_invalid:database/u);
  assert.throws(() => validatePublicationReceipt({ ...receipt, immutableTag: `${target.repository}:latest` },
    target, artifact, source), /publication_receipt_invalid:database/u);
});
