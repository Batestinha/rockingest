import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const files = await Promise.all([
  "../../ops/production/host-deploy-release.sh",
  "../../ops/production/restricted-deploy-launcher",
  "../../ops/production/rockingest-container-launcher",
  "../../ops/production/codex-auth-import",
  "../../ops/production/record-subscription-cutover-acceptance",
  "../../ops/production/provision-storage.sh",
  "../../ops/production/provision-compute-egress.sh",
  "../../ops/production/strongsidecar-compute-ssh",
  "../../ops/production/strongsidecar-compute-launcher",
  "../../ops/production/compose.yaml",
  "../../ops/integration/platform-route-gate.rockingest.json",
  "../../ops/integration/platform-egress-policy.rockingest.json",
  "../../.github/workflows/release-deploy.yml",
  "../../ops/production/provision-deploy-transport.sh",
  "../../ops/production/deploy-sshd_config",
  "../../ops/production/systemd/topomare-rockingest-deploy-ssh.service",
  "../../ops/production/systemd/topomare-rockingest.service",
  "../../ops/integration/platform-storage-readiness.rockingest.json",
  "../../scripts/verify-provider-contracts.ts"
].map((path) => readFile(new URL(path, import.meta.url), "utf8")));

const [deploy, restrictedLauncher, containerLauncher, authImporter,
  acceptanceRecorder, provisionStorage, computeEgress, computeSsh,
  computeLauncher, compose, routeGateText, egressPolicyText, releaseWorkflow,
  deployTransport, deploySshdConfig, deploySshdUnit, startupUnit,
  storageReadinessText, providerVerifier] = files;
const routeGate = JSON.parse(routeGateText);
const egressPolicy = JSON.parse(egressPolicyText);
const storageReadiness = JSON.parse(storageReadinessText);

const serviceBlock = (name, nextName) => compose.slice(
  compose.indexOf(`  ${name}:`),
  nextName ? compose.indexOf(`\n  ${nextName}:`) : compose.indexOf("\nvolumes:")
);

test("the signed V3 release binds each cutover phase to one migration ceiling", () => {
  assert.match(deploy, /rockingest\.oci-release-inventory\.v3/u);
  assert.match(deploy, /\.codexCliVersion' "\$inventory"\) == 0\.153\.4/u);
  assert.match(deploy,
    /subscription_additive:027_workspace_and_codex_subscription\.sql/u);
  assert.match(deploy,
    /api_control_retirement:029_immutable_source_artifacts\.sql/u);
  assert.match(deploy, /ROCKINGEST_CUTOVER_PHASE=%s/u);
  assert.match(deploy, /ROCKINGEST_MIGRATION_CEILING=%s/u);
  assert.match(deploy,
    /static configuration must not override release image, source, or automation Git identities/u);
  assert.match(deploy,
    /RELEASE_COMMIT\|RELEASE_TREE\|AUTOMATION_GIT_VOLUME\|CUTOVER_PHASE\|MIGRATION_CEILING/u);
  assert.match(compose, /ROCKINGEST_MIGRATION_CEILING:.*signed release migration ceiling/u);
  assert.match(compose, /ROCKINGEST_CUTOVER_PHASE:.*signed release cutover phase/u);
  assert.match(releaseWorkflow, /Build the seven-image Inventory V3 release/u);
  assert.match(releaseWorkflow,
    /ROCKINGEST_CUTOVER_PHASE: \$\{\{ inputs\.cutover_phase \|\| 'subscription_additive' \}\}/u);
});

test("deployment backs up, reconciles roles, migrates, and checks prior compatibility in order", () => {
  const backup = deploy.lastIndexOf("run_predeployment_backup");
  const roles = deploy.indexOf("010-rockingest-roles.sh", backup);
  const migration = deploy.indexOf("--profile migration run --rm migration", roles);
  const runtimeAccess = deploy.indexOf("--profile runtime-access run --rm runtime-access", migration);
  const compatibility = deploy.indexOf("compatibility_container=$(", runtimeAccess);
  assert.ok(backup > 0 && backup < roles && roles < migration);
  assert.ok(migration < runtimeAccess && runtimeAccess < compatibility);
  assert.match(deploy, /readonly predeployment_backup_attempts=21/u);
  assert.match(deploy, /deployment failed; applied migrations were not reversed/u);
  assert.match(deploy, /fetch\('http:\/\/127\.0\.0\.1:4100\/health'\)/u);
  assert.doesNotMatch(deploy, /api\/runtime-settings/u);
  assert.match(deploy, /--remove-orphans[\s\S]+database api web gateway/u);
});

test("retirement requires a durable additive baseline and two complete accepted flows", () => {
  const receiptGate = deploy.indexOf("retirement requires a root-owned acceptance receipt");
  const databaseCrossCheck = deploy.indexOf("acceptance_valid=$(", receiptGate);
  const migration = deploy.indexOf("--profile migration run --rm migration", databaseCrossCheck);
  assert.ok(receiptGate > 0 && receiptGate < databaseCrossCheck && databaseCrossCheck < migration);
  assert.match(deploy, /API-control retirement requires the additive subscription release/u);
  assert.match(deploy, /rockingest\.subscription-cutover-acceptance\.v1/u);
  assert.match(deploy, /source_kind = 'file_upload'/u);
  assert.match(deploy, /source_kind = 'web_snapshot'/u);
  assert.match(deploy, /job\.workload = 'candidate_review'/u);
  assert.match(deploy, /job\.resource_type = 'ingestion_run'/u);
  assert.match(deploy, /job\.resource_id = candidate\.ingestion_run_id/u);
  assert.match(deploy, /proposal\.created_at BETWEEN job\.started_at AND job\.finished_at/u);
  assert.match(deploy, /catalog_proposal_submission_receipts/u);

  assert.match(acceptanceRecorder, /\[\[ \$# == 0 \]\]/u);
  assert.match(acceptanceRecorder, /recording cutover acceptance requires root/u);
  assert.match(acceptanceRecorder, /cutoverPhase == "subscription_additive"/u);
  assert.match(acceptanceRecorder, /migrationCeiling == "027_workspace_and_codex_subscription\.sql"/u);
  assert.match(acceptanceRecorder, /fileFlow/u);
  assert.match(acceptanceRecorder, /urlFlow/u);
  assert.match(acceptanceRecorder, /job\.resource_type = 'ingestion_run'/u);
  assert.match(acceptanceRecorder, /job\.resource_id = candidate\.ingestion_run_id/u);
  assert.match(acceptanceRecorder, /proposal\.created_at BETWEEN job\.started_at AND job\.finished_at/u);
  assert.doesNotMatch(acceptanceRecorder, /job\.resource_type = 'candidate'/u);
  assert.match(acceptanceRecorder, /chmod 0400 -- "\$temporary"/u);
  assert.match(acceptanceRecorder, /sync -- "\$temporary"/u);
  assert.match(acceptanceRecorder, /ln -- "\$temporary" "\$target"/u);
  assert.match(acceptanceRecorder, /recover_completed_publication/u);
  assert.match(acceptanceRecorder, /\.acceptance\.\?\?\?\?\?\?\?\?/u);
  assert.match(acceptanceRecorder, /0:0:400:2/u);
  assert.doesNotMatch(acceptanceRecorder, /mv -T -- "\$temporary" "\$target"/u);
  assert.match(acceptanceRecorder, /an immutable different acceptance receipt already exists/u);
});

test("retirement destroys only reviewed legacy secrets and empty owned networks", () => {
  const durableReceipt = deploy.lastIndexOf("COMMIT;");
  const disableRollback = deploy.indexOf("trap - ERR", durableReceipt);
  const shred = deploy.indexOf("/usr/bin/shred --force --iterations=3", disableRollback);
  const ingress = deploy.lastIndexOf("rm -f -- /run/topomare/rockingest-ingress-disabled");
  assert.ok(durableReceipt > 0 && durableReceipt < disableRollback);
  assert.ok(disableRollback < shred && shred < ingress);
  assert.match(deploy, /legacy secret cleanup target is outside the exact Rockingest secret directory/u);
  assert.match(deploy, /refused to remove an occupied or foreign retired network/u);
  assert.match(deploy, /rockingest-model-client-v1:internal/u);
  assert.match(deploy, /rockingest-model-egress-v1:restricted-egress-v1/u);
  assert.match(deploy, /SELECT NOT EXISTS \(SELECT 1 FROM pg_roles WHERE rolname = 'climbing_model_proxy'\)/u);
  assert.doesNotMatch(compose, /model-budget-proxy|MODEL_PROXY|OPENAI_API_KEY|PRICE_CATALOG/u);
});

test("the live gateway proves the V3 browser boundary before controllers start", () => {
  const probes = deploy.indexOf("gateway_status() {");
  const controllers = deploy.indexOf(
    "ingestion-worker web-capture auto-patch codex-runtime-review codex-candidate-review",
    probes
  );
  assert.ok(probes > 0 && controllers > probes);
  assert.match(deploy, /require_gateway_status 400 \/api\/v1\/auth\/session/u);
  assert.match(deploy, /Authorization: Bearer forbidden-browser-probe/u);
  assert.match(deploy, /require_gateway_status 404 \/api\/admin\/model-credentials\/openai\/revoke/u);
  assert.match(deploy, /require_gateway_status 401 \/api\/workspace\/v1\/summary/u);
  assert.match(deploy, /require_gateway_status 404 \/api\/v1\/catalog\/tree/u);
  assert.match(deploy, /for _gate_iteration in \$\(seq 1 60\)/u);
  assert.match(deploy, /sleep 10/u);
});

test("exactly three Codex controllers consume the one root-owned ChatGPT cache", () => {
  const blocks = [
    serviceBlock("auto-patch", "codex-runtime-review"),
    serviceBlock("codex-runtime-review", "codex-candidate-review"),
    serviceBlock("codex-candidate-review", "backup")
  ];
  for (const block of blocks) {
    assert.match(block, /user: "0:0"/u);
    assert.match(block, /CODEX_CHILD_UID: "10002"/u);
    assert.match(block, /CODEX_CHILD_GID: "10002"/u);
    assert.match(block,
      /CODEX_SUBSCRIPTION_AUTH_FILE: \/etc\/topomare\/rockingest\/secrets\/codex-subscription\/auth\.json/u);
    assert.match(block, /source:.*ROCKINGEST_CODEX_SUBSCRIPTION_AUTH_DIR/u);
    assert.doesNotMatch(block, /api\.openai\.com|OPENAI_API_KEY|MODEL_PROXY/u);
  }
  assert.match(blocks[0], /networks: \[database, automation-egress\]/u);
  assert.doesNotMatch(blocks[0], /networks:.*codex-subscription-egress|networks:.*github-egress/u);
  for (const block of blocks.slice(1)) {
    assert.match(block, /networks: \[database, codex-subscription-egress\]/u);
    assert.doesNotMatch(block, /networks:.*automation-egress/u);
  }
  assert.equal((compose.match(/^  codex-(?:runtime|candidate)-review:|^  auto-patch:/gmu) ?? []).length, 3);
  assert.match(authImporter, /readonly source_auth=\/home\/sidecar\/\.codex\/auth\.json/u);
  assert.match(authImporter, /\.auth_mode == "chatgpt"/u);
  assert.match(authImporter, /\(\.OPENAI_API_KEY \/\/ ""\) == ""/u);
  assert.match(authImporter, /cannot change the installed account identity/u);
  assert.match(authImporter,
    /\/usr\/bin\/install -d -o 0 -g 0 -m 0755 -- \/etc\/topomare\n/u);
  assert.doesNotMatch(authImporter,
    /\/usr\/bin\/install -d -o 0 -g 0 -m 0700 -- \/etc\/topomare\n/u);
  assert.match(authImporter,
    /\/usr\/bin\/install -d -o 0 -g 0 -m 0700 -- \/etc\/topomare\/rockingest\n/u);
  assert.match(authImporter, /\/usr\/bin\/install -o 0 -g 0 -m 0400/u);
  assert.match(authImporter, /temporary_account=.*\.tokens\.account_id/u);
  assert.match(authImporter, /temporary_account == "\$source_account"/u);
  assert.match(authImporter, /changed account identity during import/u);
});

test("Codex egress is fail-closed to ChatGPT auth and product hosts", () => {
  const codexNetwork = egressPolicy.networks.find(
    (network) => network.class === "codex-subscription"
  );
  assert.deepEqual(codexNetwork.exclusiveServices,
    ["codex-runtime-review", "codex-candidate-review"]);
  assert.deepEqual(codexNetwork.allowedTlsDestinations,
    ["auth.openai.com:443", "chatgpt.com:443"]);
  assert.deepEqual(codexNetwork.deniedTlsDestinations, ["api.openai.com:443"]);
  assert.equal(codexNetwork.telemetry, "deny");
  assert.equal(codexNetwork.updates, "deny");
  assert.equal(codexNetwork.arbitraryInternet, "deny");
  for (const policy of [provisionStorage, deploy]) {
    assert.match(policy, /auth\.openai\.com,chatgpt\.com/u);
    assert.match(policy, /api\.openai\.com/u);
    assert.match(policy, /topomare\.default-action/u);
    assert.match(policy, /topomare\.telemetry/u);
    assert.match(policy, /topomare\.updates/u);
  }
});

test("parser automation has one combined fail-closed GitHub and ChatGPT route", () => {
  const automationNetwork = egressPolicy.networks.find(
    (network) => network.class === "automation"
  );
  assert.deepEqual(automationNetwork.exclusiveServices, ["auto-patch"]);
  assert.deepEqual(automationNetwork.allowedTlsDestinations, [
    "api.github.com:443", "auth.openai.com:443", "chatgpt.com:443", "github.com:443"
  ]);
  assert.deepEqual(automationNetwork.deniedTlsDestinations, ["api.openai.com:443"]);
  assert.equal(automationNetwork.arbitraryInternet, "deny");
  for (const policy of [provisionStorage, deploy]) {
    assert.match(policy, /api\.github\.com,auth\.openai\.com,chatgpt\.com,github\.com/u);
    assert.match(policy, /automation egress hostname policy is absent or drifted/iu);
  }
});

test("the Platform route manifest exposes only the application facade and exact projections", () => {
  assert.equal(routeGate.schemaVersion, 3);
  assert.equal(routeGate.browserBoundary.version, 3);
  assert.deepEqual(routeGate.browserBoundary.applicationPaths,
    ["/", "/assets/*", "/api/workspace/v1/*"]);
  assert.deepEqual(routeGate.browserBoundary.platformPaths, [
    "/api/v1/auth/login",
    "/api/v1/auth/callback",
    "/api/v1/auth/session",
    "/api/v1/auth/logout",
    "/api/v1/integrations/climbing-ingest/review-authorization",
    "/api/v1/integrations/climbing-ingest/operation-authorization",
    "/api/v1/integrations/climbing-ingest/submission-authorization",
    "/api/v1/integrations/climbing-ingest/configuration-authorization"
  ]);
  assert.equal(routeGate.browserBoundary.browserAuthorizationHeader, "deny");
  assert.equal(routeGate.browserBoundary.rawInternalRoutes, "404");
  assert.equal(routeGate.browserBoundary.modelAdministrationRoutes, "404");
  assert.equal(Object.hasOwn(routeGate, "commissioningGate"), false);
});

test("the executable provider gate requires Platform browser-boundary V3", () => {
  assert.match(providerVerifier, /CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V3/u);
  assert.match(providerVerifier, /ClimbingIngestReviewAuthorizationV1Schema/u);
  assert.match(providerVerifier, /ClimbingIngestOperationAuthorizationV1Schema/u);
  assert.match(providerVerifier, /assert\.equal\(boundary\.schemaVersion, 3\)/u);
  assert.doesNotMatch(providerVerifier, /BROWSER_SESSION_BOUNDARY_V2/u);
});

test("delivery accepts one signed minimal bundle over the pinned forced command", () => {
  assert.match(restrictedLauncher, /SSH_ORIGINAL_COMMAND:-.*rockingest-deploy/u);
  assert.match(restrictedLauncher, /only the fixed rockingest-deploy operation is accepted/u);
  assert.match(restrictedLauncher, /dd .*count=17 iflag=fullblock/u);
  assert.match(restrictedLauncher, /release archive contains a link or special member/u);
  assert.match(restrictedLauncher, /release files differ from the fixed minimal deployment contract/u);
  assert.match(restrictedLauncher, /inventory\.json/u);
  assert.doesNotMatch(restrictedLauncher, /model-price-catalog|commissioning|exit 78/u);
  assert.match(restrictedLauncher, /exec "\$deployer" "\$release_dir"/u);

  assert.match(releaseWorkflow, /DEPLOY_PORT: \$\{\{ vars\.ROCKINGEST_DEPLOY_PORT \}\}/u);
  assert.match(releaseWorkflow, /\[\[ "\$DEPLOY_USER" == root && "\$DEPLOY_PORT" == 10000 \]\]/u);
  assert.match(releaseWorkflow, /StrictHostKeyChecking=yes/u);
  assert.match(releaseWorkflow, /openssl s_client -quiet -verify_return_error/u);
  assert.match(releaseWorkflow, /-verify_hostname \$DEPLOY_HOST/u);
  assert.match(releaseWorkflow, /-o "ProxyCommand=\$proxy_command"/u);
  assert.match(releaseWorkflow, /ROCKINGEST_PRODUCTION_ENABLED/u);
});

test("the dedicated SSH transport forbids interactive and alternate access", () => {
  assert.match(deploySshdConfig, /^Port 2222$/mu);
  assert.match(deploySshdConfig, /^ListenAddress 127\.0\.0\.1$/mu);
  assert.match(deploySshdConfig,
    /^ForceCommand \/usr\/local\/libexec\/topomare-rockingest-restricted-deploy$/mu);
  for (const disabled of [
    "PasswordAuthentication no", "KbdInteractiveAuthentication no",
    "AllowAgentForwarding no", "AllowTcpForwarding no", "PermitTunnel no",
    "PermitTTY no", "DisableForwarding yes"
  ]) assert.match(deploySshdConfig, new RegExp(`^${disabled}$`, "mu"));
  assert.match(deploySshdUnit, /ExecStartPre=\/usr\/sbin\/sshd -t/u);
  assert.match(deployTransport,
    /tailscale funnel --bg --yes --tls-terminated-tcp="\$public_port"/u);
  assert.match(deployTransport, /github-actions-ed25519/u);
  assert.match(deployTransport, /github-actions-known-hosts/u);
  assert.doesNotMatch(deployTransport, /(?:cat|base64).*\$client_key/u);
});

test("reviewed launchers expose no arbitrary operation or state-host fallback", () => {
  assert.match(containerLauncher, /backup\) mode=backup/u);
  assert.match(containerLauncher, /restore-rehearsal\) mode=restore-rehearsal/u);
  assert.match(containerLauncher, /restic-init\) mode=init/u);
  assert.match(containerLauncher, /arbitrary launcher arguments are forbidden/u);
  assert.doesNotMatch(containerLauncher, /model-credential|commissioning|api-control/u);
  assert.match(computeSsh,
    /\^\(boundary-status\|stage-image\|restore-rehearsal\).*rockingest-database@sha256/u);
  assert.match(computeLauncher, /--network none/u);
  assert.match(computeLauncher, /--read-only/u);
  assert.match(computeLauncher, /--pull never/u);
  assert.doesNotMatch(computeLauncher, /--volume|RESTIC|evidence_volume/u);
  assert.match(computeEgress, /ip daddr \$\{target\} tcp dport 22/u);
  assert.match(computeEgress, /iifname "\$\{bridge\}" counter drop/u);
  assert.match(computeEgress, /oifname "\$\{bridge\}" counter drop/u);
});

test("persistent paths and named resources remain tightly owned and bounded", () => {
  assert.match(provisionStorage, /mountpoint -q -- "\$data_mount"/u);
  assert.match(provisionStorage, /available_percent -ge 15/u);
  assert.match(provisionStorage, /setfacl --remove-all --remove-default/u);
  assert.match(provisionStorage, /expected_evidence_acl=/u);
  assert.match(provisionStorage, /expected_restore_acl=/u);
  assert.match(provisionStorage, /expected_repository_acl=/u);
  assert.match(provisionStorage, /existing named volume is not an owned local Rockingest volume/u);
  assert.match(provisionStorage, /existing network does not match the reviewed Rockingest boundary/u);
  assert.match(provisionStorage, /\.Attachable.*== false/su);
  assert.match(provisionStorage, /\.Ingress.*== false/su);
  assert.match(startupUnit, /--no-build --pull never/u);
  assert.doesNotMatch(startupUnit, /docker (?:build|pull)|compose\.development/u);

  assert.deepEqual(storageReadiness.requiredPaths, [
    {
      path: "/srv/topomare-data/apps/rockingest/evidence",
      uid: 10001,
      gid: 10001,
      mode: "0750"
    },
    {
      path: "/srv/topomare-data/apps/rockingest/restore-scratch",
      uid: 0,
      gid: 0,
      mode: "0700"
    },
    {
      path: "/srv/topomare-data/apps/rockingest/restic-repository",
      uid: 0,
      gid: 0,
      mode: "0700"
    }
  ]);
  assert.match(deploy, /repository_host_path=\/srv\/topomare-data\/apps\/rockingest\/restic-repository/u);
  assert.match(deploy, /\$\(stat -c %a -- "\$repository_host_path"\) == 700/u);
});
