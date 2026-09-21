import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import test from "node:test";

const files = await Promise.all([
  "../../ops/production/host-deploy-release.sh",
  "../../ops/production/restricted-deploy-launcher",
  "../../ops/production/rockingest-container-launcher",
  "../../ops/production/codex-auth-import",
  "../../ops/production/systemd/topomare-rockingest-codex-auth-import.service",
  "../../ops/production/record-subscription-cutover-acceptance",
  "../../ops/production/provision-storage.sh",
  "../../ops/production/provision-recovery-egress.sh",
  "../../ops/production/provision-recovery-executor.sh",
  "../../ops/production/systemd/topomare-rockingest-recovery-executor-firewall.service",
  "../../ops/production/systemd/topomare-rockingest-recovery-executor-ssh.service",
  "../../ops/production/systemd/topomare-rockingest-egress-firewall.service",
  "../../ops/production/systemd/docker.service.d/50-topomare-rockingest-egress-firewall.conf",
  "../../ops/production/recovery-executor-ssh",
  "../../ops/production/recovery-executor-launcher",
  "../../ops/production/compose.yaml",
  "../../ops/integration/platform-route-gate.rockingest.json",
  "../../ops/integration/platform-egress-policy.rockingest.json",
  "../../docs/retired-github/release-deploy.yml",
  "../../ops/production/provision-deploy-transport.sh",
  "../../ops/production/deploy-sshd_config",
  "../../ops/production/systemd/topomare-rockingest-deploy-ssh.service",
  "../../ops/production/systemd/topomare-rockingest.service",
  "../../ops/integration/platform-storage-readiness.rockingest.json",
  "../../scripts/verify-provider-contracts.ts"
].map(async (path) => (await readFile(new URL(path, import.meta.url), "utf8"))
  .replaceAll("\r\n", "\n")));

const [deploy, restrictedLauncher, containerLauncher, authImporter, authImporterUnit,
  acceptanceRecorder, provisionStorage, recoveryEgress, recoveryExecutorProvision,
  recoveryExecutorFirewallUnit, recoveryExecutorSshUnit, egressFirewallUnit,
  dockerEgressDropin, recoverySsh,
  recoveryLauncher, compose, routeGateText, egressPolicyText, releaseWorkflow,
  deployTransport, deploySshdConfig, deploySshdUnit, startupUnit,
  storageReadinessText, providerVerifier] = files;
const routeGate = JSON.parse(routeGateText);
const egressPolicy = JSON.parse(egressPolicyText);
const storageReadiness = JSON.parse(storageReadinessText);
const bundleAssembler = (await readFile(new URL("../assemble-production-bundle.mjs",
  import.meta.url), "utf8")).replaceAll("\r\n", "\n");
const sha256 = (value) => createHash("sha256").update(value).digest("hex");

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
test("evidence review keeps its new migration and provider credentials scoped to the signed phase", async () => {
  assert.match(deploy, /evidence_review:039_codex_account_login\.sql\) \[\[ \$inventory_schema == rockingest\.oci-release-inventory\.v4 \]\]/u);
  assert.match(deploy, /if \[\[ \$cutover_phase == evidence_review \]\]; then expected_catalog_proposal_version=2/u);
  assert.match(deploy, /expected_catalog_proposal_version=1/u);
  assert.match(deploy, /secret_path_keys\+=\(ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE\s+ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE\)/u);
  assert.match(deploy, /Catalog provider credentials must be valid, paired, and separate from internal mutation/u);
  for (const file of ["../../ops/database/postgres-init.sh", "../../ops/database/adopt-existing-roles.sh", "../../apps/api/src/reconcileRuntimeAccess.ts"]) {
    assert.match(await readFile(new URL(file, import.meta.url), "utf8"), /evidence_review/u);
  }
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

test("the live gateway proves the V3 browser boundary while heavy jobs stay queue-only", () => {
  const probes = deploy.indexOf("gateway_status() {");
  assert.ok(probes > 0);
  assert.doesNotMatch(deploy, /up -d[^\n]+(?:ingestion-worker|web-capture|auto-patch|codex-runtime-review|codex-candidate-review)/u);
  assert.match(deploy, /ps -q database api web gateway/u);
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
    assert.match(block, /CODEX_CHILD_UID: "62010"/u);
    assert.match(block, /CODEX_CHILD_GID: "62010"/u);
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
  assert.match(authImporter, /readonly credentials_directory=\$\{CREDENTIALS_DIRECTORY:-\}/u);
  assert.match(authImporter, /requires the systemd LoadCredential boundary/u);
  assert.match(authImporter, /readonly source_auth=\$credentials_directory\/source-auth/u);
  assert.match(authImporterUnit, /^LoadCredential=source-auth$/mu);
  assert.doesNotMatch(authImporter, /\/home\//u);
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

test("parser automation has only the ChatGPT subscription route", () => {
  const automationNetwork = egressPolicy.networks.find(
    (network) => network.class === "automation"
  );
  assert.deepEqual(automationNetwork.exclusiveServices, ["auto-patch"]);
  assert.deepEqual(automationNetwork.allowedTlsDestinations, [
    "auth.openai.com:443", "chatgpt.com:443"
  ]);
  assert.deepEqual(automationNetwork.deniedTlsDestinations, ["api.openai.com:443"]);
  assert.equal(automationNetwork.arbitraryInternet, "deny");
  for (const policy of [provisionStorage, deploy]) {
    assert.match(policy, /auth\.openai\.com,chatgpt\.com/u);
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
  assert.match(restrictedLauncher, /SSH_ORIGINAL_COMMAND:-[\s\S]*rockingest-deploy/u);
  assert.match(restrictedLauncher, /only fixed signed deployment operations are accepted/u);
  assert.match(restrictedLauncher, /dd .*count=17 iflag=fullblock/u);
  assert.match(restrictedLauncher, /release archive contains a link or special member/u);
  assert.match(restrictedLauncher, /release files differ from the fixed minimal deployment contract/u);
  assert.match(restrictedLauncher, /inventory\.json/u);
  assert.match(restrictedLauncher, /\.topomare-source\.json/u);
  assert.match(restrictedLauncher, /ops\/production\/compose\.heavy\.yaml/u);
  assert.match(restrictedLauncher,
    /ops\/production\/provision-recovery-executor\.sh/u);
  assert.match(restrictedLauncher,
    /ops\/production\/systemd\/topomare-rockingest-recovery-executor-ssh\.service/u);
  assert.match(restrictedLauncher, /ops\/portability\/runtime-configuration\.v1\.json/u);
  assert.match(restrictedLauncher, /ops\/portability\/volume-bindings\.v1\.json/u);
  assert.match(bundleAssembler, /topomare\.staged-source\.v1/u);
  assert.match(bundleAssembler, /"compose\.heavy\.yaml"/u);
  assert.match(bundleAssembler, /"provision-recovery-executor\.sh"/u);
  assert.doesNotMatch(restrictedLauncher, /model-price-catalog|commissioning|exit 78/u);
  assert.match(restrictedLauncher, /exec "\$deployer" "\$release_dir"/u);

  assert.match(releaseWorkflow, /\[\[ "\$DEPLOY_HOST" == deploy\.topomare\.de \]\]/u);
  assert.match(releaseWorkflow, /\[\[ "\$DEPLOY_USER" == root && "\$DEPLOY_PORT" == 22 \]\]/u);
  assert.match(releaseWorkflow, /cloudflared-linux-amd64/u);
  assert.match(releaseWorkflow, /f29324fe934d1e100617484c78deef803c4dc2cd351d645bbde42e96b4fccc5e/u);
  assert.match(releaseWorkflow, /CF_ACCESS_CLIENT_ID/u);
  assert.match(releaseWorkflow, /CF_ACCESS_CLIENT_SECRET/u);
  assert.match(releaseWorkflow,
    /export TUNNEL_SERVICE_TOKEN_ID="\$CF_ACCESS_CLIENT_ID"/u);
  assert.match(releaseWorkflow,
    /export TUNNEL_SERVICE_TOKEN_SECRET="\$CF_ACCESS_CLIENT_SECRET"/u);
  assert.match(releaseWorkflow,
    /unset CF_ACCESS_CLIENT_ID CF_ACCESS_CLIENT_SECRET/u);
  assert.match(releaseWorkflow, /StrictHostKeyChecking=yes/u);
  assert.match(releaseWorkflow, /-o "ProxyCommand=\$proxy_command"/u);
  assert.match(releaseWorkflow, /github-delivery-probe\.json/u);
  assert.match(releaseWorkflow, /forcedCommandRejectedInvalidEnvelope:true/u);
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
  assert.match(deployTransport, /readonly public_hostname=deploy\.topomare\.de/u);
  assert.match(deployTransport, /cloudflared_version=2026\.8\.3/u);
  assert.match(deployTransport, /service="ssh:\/\/127\.0\.0\.1:\$local_port"/u);
  assert.doesNotMatch(deployTransport, /tailscale|funnel/iu);
  assert.match(deployTransport, /github-actions-ed25519/u);
  assert.match(deployTransport, /github-actions-known-hosts/u);
  assert.doesNotMatch(deployTransport, /(?:cat|base64).*\$client_key/u);
});

test("reviewed launchers expose no arbitrary operation or state-host fallback", () => {
  assert.match(egressFirewallUnit, /^Before=docker\.service$/mu);
  assert.match(egressFirewallUnit,
    /^ExecStart=\/usr\/local\/libexec\/topomare-rockingest-restricted-egress apply$/mu);
  assert.match(egressFirewallUnit,
    /^ExecReload=\/usr\/local\/libexec\/topomare-rockingest-restricted-egress apply$/mu);
  assert.match(dockerEgressDropin,
    /^Requires=topomare-rockingest-egress-firewall\.service$/mu);
  assert.match(dockerEgressDropin,
    /^After=topomare-rockingest-egress-firewall\.service$/mu);
  assert.doesNotMatch(recoveryEgress,
    /ExecStop=.*nft delete table/u);
  assert.doesNotMatch(egressFirewallUnit, /^ExecStop=/mu);
  assert.match(containerLauncher, /backup\) mode=backup/u);
  assert.match(containerLauncher, /restore-rehearsal\) mode=restore-rehearsal/u);
  assert.match(containerLauncher, /restic-init\) mode=init/u);
  assert.match(containerLauncher, /arbitrary launcher arguments are forbidden/u);
  assert.doesNotMatch(containerLauncher, /model-credential|commissioning|api-control/u);
  assert.match(recoverySsh,
    /\^\(boundary-status\|stage-local-image\|restore-rehearsal\).*rockingest-database@sha256/u);
  assert.match(recoverySsh,
    /operation == boundary-status[\s\S]*outer_sha256=%s/u);
  assert.match(recoverySsh,
    /\$# == 2 && \$1 == -c && \$2 == "\$installed_path"/u);
  assert.match(recoverySsh, /id -u\) == 62013/u);
  assert.match(recoverySsh, /exec \/usr\/bin\/setpriv --no-new-privs \/usr\/bin\/env -i/u);
  assert.match(deploy,
    /expected_status_prefix=\$'outer_sha256='.*\$'\\nlauncher_sha256='/u);
  assert.match(deploy,
    /\$'\\nimage_helper_sha256='.*\$'\\nstaged_image='/u);
  assert.match(deploy,
    /compute_status == "\$\{expected_status_prefix\}\$\{database_reference\}"/u);
  assert.doesNotMatch(deploy, /compute_ssh "stage-image/u);
  assert.match(deploy, /topomare\.recovery-executor\.v1/u);
  assert.match(deploy,
    /compute_user == topomare-recovery-executor/u);
  assert.match(deploy,
    /compute_known_hosts == "\$\(jq -er \.hostKeyFile "\$recovery_executor_contract"\)"/u);
  assert.match(recoveryLauncher, /--network none/u);
  assert.match(recoveryLauncher, /--read-only/u);
  assert.match(recoveryLauncher, /--pull never/u);
  assert.doesNotMatch(recoveryLauncher, /--volume|RESTIC|evidence_volume/u);
  assert.match(recoveryEgress, /ROCKINGEST_RECOVERY_EXECUTOR_ADDRESS/u);
  assert.match(recoveryEgress, /ROCKINGEST_RECOVERY_EXECUTOR_PORT/u);
  assert.match(recoveryEgress,
    /add table \$\{firewall_family\} \$\{firewall_table\}[\s\S]*delete table \$\{firewall_family\} \$\{firewall_table\}[\s\S]*table \$\{firewall_family\} \$\{firewall_table\}/u);
  assert.doesNotMatch(recoveryEgress, /destroy table/u);
  assert.match(recoveryEgress, /topomare\.egress-class=recovery/u);
  assert.match(recoveryEgress, /ip daddr \$\{target\} tcp dport \$\{target_port\}/u);
  assert.match(recoveryEgress, /ip saddr \$\{target\} tcp sport \$\{target_port\}/u);
  assert.match(recoveryEgress, /iifname "\$\{bridge\}" counter drop/u);
  assert.match(recoveryEgress, /oifname "\$\{bridge\}" counter drop/u);

  assert.match(recoveryExecutorProvision,
    /readonly identity=topomare-recovery-executor[\s\S]*readonly identity_uid=62013/u);
  assert.match(recoveryExecutorProvision,
    /append-only repository identity must have no supplementary groups/u);
  assert.match(recoveryExecutorProvision,
    /restrict,from="%s",command="%s"/u);
  assert.match(recoveryExecutorProvision,
    /executor account must have only its primary and Docker control groups/u);
  assert.match(recoveryExecutorProvision,
    /d \/run\/sshd 0755 root root/u);
  assert.match(recoveryExecutorProvision, /UsePAM no/u);
  assert.match(recoveryExecutorProvision, /DisableForwarding yes/u);
  assert.match(recoveryExecutorProvision,
    /add table inet topomare_rockingest_recovery_executor[\s\S]*delete table inet topomare_rockingest_recovery_executor/u);
  assert.match(recoveryExecutorProvision,
    /ip saddr \$allowed_client tcp dport \$port accept/u);
  assert.match(recoveryExecutorProvision,
    /installed cosign differs from the recovery-node profile/u);
  assert.match(recoveryExecutorProvision,
    /topomare\.rockingest\.recovery-executor-receipt\.v1/u);
  assert.match(recoveryExecutorProvision,
    /installed recovery-executor firewall unit drifted from the signed contract/u);
  assert.match(recoveryExecutorProvision,
    /installed recovery-executor SSH unit drifted from the signed contract/u);
  assert.equal(
    recoveryExecutorProvision.match(/readonly firewall_unit_sha256=([a-f0-9]{64})/u)?.[1],
    sha256(recoveryExecutorFirewallUnit)
  );
  assert.equal(
    recoveryExecutorProvision.match(/readonly ssh_unit_sha256=([a-f0-9]{64})/u)?.[1],
    sha256(recoveryExecutorSshUnit)
  );
  assert.match(recoveryExecutorFirewallUnit,
    /^Before=topomare-rockingest-recovery-executor-ssh\.service$/mu);
  assert.match(recoveryExecutorFirewallUnit,
    /^ExecReload=\/usr\/sbin\/nft -f \/etc\/topomare\/recovery-node\/rockingest-executor-firewall\.nft$/mu);
  assert.doesNotMatch(recoveryExecutorFirewallUnit, /^ExecStop=/mu);
  assert.match(recoveryExecutorSshUnit,
    /^Requires=topomare-rockingest-recovery-docker\.service topomare-rockingest-recovery-executor-firewall\.service$/mu);
  assert.match(recoveryExecutorSshUnit,
    /provision-recovery-executor check --recovery-profile/u);
  assert.match(recoveryExecutorSshUnit,
    /^RestrictAddressFamilies=AF_INET AF_UNIX AF_NETLINK$/mu);
});

test("persistent paths and named resources remain tightly owned and bounded", () => {
  assert.match(provisionStorage, /mountpoint -q -- "\$data_mount"/u);
  assert.match(provisionStorage, /available_percent -ge 15/u);
  assert.match(provisionStorage,
    /ROCKINGEST_RECOVERY_EXECUTOR_PORT=\$recovery_executor_port/u);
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
      uid: 62005,
      gid: 62005,
      mode: "0750"
    },
    {
      path: "/var/lib/topomare/rockingest/backup-scratch",
      uid: 0,
      gid: 0,
      mode: "0700"
    },
    {
      path: "/var/lib/topomare/rockingest/restic-repository",
      uid: 0,
      gid: 0,
      mode: "0700"
    }
  ]);
  assert.match(deploy, /repository_host_path=\/var\/lib\/topomare\/rockingest\/restic-repository/u);
  assert.match(startupUnit, /verify-service --service rockingest/u);
  assert.match(startupUnit, /verify-volumes --service rockingest/u);
  assert.match(startupUnit, /Requires=docker\.service topomare-storage-guard\.service/u);
  assert.match(startupUnit, /ConditionPathIsMountPoint=\/srv\/topomare-data/u);
  assert.match(startupUnit, /BindsTo=srv-topomare\\x2ddata\.mount/u);
  assert.doesNotMatch(startupUnit, /topomare-storage\.target/u);
  assert.doesNotMatch(startupUnit, /--profile heavy/u);
  assert.match(deploy, /\$\(stat -c %a -- "\$repository_host_path"\) == 700/u);
});
