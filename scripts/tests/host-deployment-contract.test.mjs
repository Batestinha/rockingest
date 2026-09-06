import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const [deploy, restrictedLauncher, containerLauncher, commissioningWorkflow, routeGate,
  provisionStorage, releaseWorkflow, egressPolicy, startupUnit, computeEgress,
  computeSsh, computeLauncher, apiServer, credentialImporter, deployTransport,
  deploySshdConfig, deploySshdUnit, repositoryRules] = await Promise.all([
  readFile(new URL("../../ops/production/host-deploy-release.sh", import.meta.url), "utf8"),
  readFile(new URL("../../ops/production/restricted-deploy-launcher", import.meta.url), "utf8"),
  readFile(new URL("../../ops/production/rockingest-container-launcher", import.meta.url), "utf8"),
  readFile(new URL("../../.github/workflows/complete-production-commissioning.yml", import.meta.url), "utf8"),
  readFile(new URL("../../ops/integration/platform-route-gate.rockingest.json", import.meta.url), "utf8"),
  readFile(new URL("../../ops/production/provision-storage.sh", import.meta.url), "utf8"),
  readFile(new URL("../../.github/workflows/release-deploy.yml", import.meta.url), "utf8"),
  readFile(new URL("../../ops/integration/platform-egress-policy.rockingest.json", import.meta.url), "utf8"),
  readFile(new URL(
    "../../ops/production/systemd/topomare-rockingest.service",
    import.meta.url
  ), "utf8"),
  readFile(new URL("../../ops/production/provision-compute-egress.sh", import.meta.url), "utf8"),
  readFile(new URL("../../ops/production/strongsidecar-compute-ssh", import.meta.url), "utf8"),
  readFile(new URL("../../ops/production/strongsidecar-compute-launcher", import.meta.url), "utf8"),
  readFile(new URL("../../apps/api/src/server.ts", import.meta.url), "utf8"),
  readFile(new URL("../../apps/api/src/importModelCredential.ts", import.meta.url), "utf8"),
  readFile(new URL(
    "../../ops/production/provision-deploy-transport.sh",
    import.meta.url
  ), "utf8"),
  readFile(new URL("../../ops/production/deploy-sshd_config", import.meta.url), "utf8"),
  readFile(new URL(
    "../../ops/production/systemd/topomare-rockingest-deploy-ssh.service",
    import.meta.url
  ), "utf8"),
  readFile(new URL("../../AGENTS.md", import.meta.url), "utf8")
]);

test("deployment reconciles roles, migrates, and proves previous compatibility in order", () => {
  const backup = deploy.lastIndexOf("run_predeployment_backup");
  const priorStop = deploy.indexOf('--profile codex-review --profile auto-patch stop', backup);
  const roleBootstrap = deploy.indexOf("010-rockingest-roles.sh");
  const migration = deploy.indexOf("--profile migration run --rm migration");
  const runtimeAccess = deploy.indexOf("--profile runtime-access run --rm runtime-access");
  const compatibility = deploy.indexOf("compatibility_container=$(", runtimeAccess);
  assert.ok(backup > 0 && backup < priorStop && priorStop < roleBootstrap);
  assert.ok(roleBootstrap < migration);
  assert.ok(migration < runtimeAccess && runtimeAccess < compatibility);
  assert.match(deploy,
    /readonly predeployment_backup_attempts=21[\s\S]+readonly predeployment_backup_retry_seconds=15/u);
  assert.match(deploy,
    /if \/usr\/local\/libexec\/topomare-rockingest-container-launcher backup; then[\s\S]+status=\$\?[\s\S]+\[\[ \$status == 75 \]\] \|\| return "\$status"/u);
  assert.match(deploy,
    /attempt == predeployment_backup_attempts[\s\S]+return 75[\s\S]+sleep "\$predeployment_backup_retry_seconds"/u);
  assert.equal(deploy.match(/\/usr\/local\/libexec\/topomare-rockingest-container-launcher backup/gu)?.length, 1);
  assert.equal(deploy.match(/run_predeployment_backup/gu)?.length, 2);
  assert.equal(deploy.match(/--profile runtime-access run --rm runtime-access/gu)?.length, 1);
  assert.match(deploy, /fetch\('http:\/\/127\.0\.0\.1:4100\/api\/runtime-settings'\)/u);
  assert.match(deploy, /Array\.isArray\(b\.settings\)/u);
  assert.match(deploy, /TRAINING_CAMPAIGN_AUTONOMY_DISABLED=true/u);
  assert.match(deploy, /ROCKINGEST_AUTOMATION_GIT_VOLUME=rockingest-automation-git-%s/u);
  assert.match(deploy, /ROCKINGEST_RELEASE_COMMIT=%s/u);
  assert.match(deploy, /ROCKINGEST_RELEASE_TREE=%s/u);
  assert.match(deploy, /release environment does not bind the signed source identity/u);
  assert.match(deploy, /topomare\.release=\$commit/u);
  assert.match(deploy, /release environment does not bind automation Git metadata to its commit/u);
  assert.match(deploy, /release resource identity drifted/u);
  assert.match(deploy, /Rockingest bind-backed volume is missing or drifted/u);
  assert.match(deploy, /Rockingest private network is absent or drifted/u);
  assert.match(deploy, /runtime_image_lines/u);
  assert.match(deploy, /current release and environment links must exist as one pair/u);
  assert.match(deploy, /prior_environment == "\$environment_root\/\$prior_commit\.env"/u);
  assert.match(deploy, /sha256sum --check --strict SHA256SUMS/u);
  assert.match(deploy, /retained release shape differs from the reverified signed bundle/u);
  assert.match(deploy, /retained release bytes differ from the reverified signed bundle/u);
  assert.match(deploy, /retained release environment differs from its immutable inputs/u);
  assert.match(deploy, /release environment image differs from the signed inventory/u);
  assert.match(deploy, /catalog_version.*\.priceCatalog\.version/su);
  assert.match(deploy, /signed model price catalog is not currently effective/u);
  assert.match(deploy, /chown 0:10001 -- "\$release_catalog_path"/u);
  assert.match(deploy, /chmod 0440 -- "\$release_catalog_path"/u);
  assert.match(deploy, /stat -c %g -- "\$catalog_file"\) == 10001/u);
  assert.match(deploy, /stat -c %a -- "\$catalog_file"\) == 440/u);
  for (const role of ["database", "api", "web", "gateway", "ingestion", "web-capture", "automation"]) {
    assert.match(deploy, new RegExp(`ghcr\\.io/batestinha/rockingest-${role}`, "u"));
  }
});

test("the root launcher imports the provider key on stdin without exposing a public route", () => {
  assert.match(containerLauncher, /model-credential-import/u);
  assert.match(containerLauncher,
    /exec -T api node apps\/api\/dist\/importModelCredential\.js <"\$credential_file"/u);
  assert.match(containerLauncher, /0:0:400:1/u);
  assert.doesNotMatch(containerLauncher, /OPENAI_API_KEY=/u);
  assert.match(deploy, /ROCKINGEST_OPENAI_API_KEY_FILE/u);
  assert.doesNotMatch(routeGate, /api\/internal\/model-credentials/u);
  assert.match(apiServer,
    /registerModelCredentialCommissioningRoute\(modelCommissioningApp/u);
  assert.match(apiServer,
    /modelCommissioningApp\?\.listen\(\{ host: "127\.0\.0\.1", port: 4103 \}\)/u);
  assert.match(credentialImporter,
    /http:\/\/127\.0\.0\.1:4103\/api\/internal\/model-credentials\/openai/u);
});

test("deployment proves the live browser and provider boundary before automation", () => {
  const probeStart = deploy.indexOf("gateway_status() {");
  const automationStart = deploy.indexOf(
    '"${compose[@]}" --profile codex-review --profile auto-patch up -d --no-build --pull never',
    probeStart
  );
  assert.ok(probeStart > 0 && automationStart > probeStart);
  assert.match(deploy, /climbing-ingest\.topomare\.de[\s\S]*climbing-guide-ingest\.topomare\.de/u);
  assert.match(deploy, /rockingest\.tailnet[\s\S]*127\.0\.0\.1:3350/u);
  assert.match(deploy, /require_gateway_status 421 \/ --header/u);
  assert.match(deploy, /require_gateway_status 400 \/api\/v1\/auth\/session/u);
  assert.match(deploy, /Authorization: Bearer forbidden-browser-probe/u);
  assert.match(deploy,
    /require_gateway_status 403 \/api\/admin\/model-credentials\/openai\/revoke/u);
  assert.match(deploy,
    /require_gateway_status 401 \/api\/v1\/integrations\/climbing-ingest\/configuration-authorization/u);
  assert.match(deploy, /require_gateway_status 200 \/api\/v1\/catalog\/tree/u);
  assert.match(deploy, /require_gateway_status 404 \/api\/not-part-of-browser-boundary/u);
});

test("failed and first deployments fail closed without reversing migrations", () => {
  assert.match(deploy, /ln -sfn -- "\$prior_release" "\$current_link"/u);
  assert.match(deploy, /ln -sfn -- "\$prior_environment" "\$current_environment_link"/u);
  assert.match(deploy, /deployment failed; applied migrations were not reversed/u);
  assert.match(deploy, /touch \/run\/topomare\/rockingest-ingress-disabled/u);
  assert.match(deploy, /prior_gateway_ready=true/u);
  assert.match(deploy, /--header 'Host: rockingest\.topomare\.de'/u);
  assert.match(deploy, /rm -f -- \/run\/topomare\/rockingest-ingress-disabled/u);
  assert.match(deploy, /commissioning-pending/u);
  assert.match(deploy, /exit 78/u);
  assert.match(deploy, /for _gate_iteration in \$\(seq 1 60\)/u);
  assert.match(deploy, /sleep 10/u);
  assert.match(deploy, /INSERT INTO deployment_receipts/u);
  assert.match(deploy, /deploymentRequestRecoveredByReceipt/u);
  assert.match(deploy, /deployment_status = 'not_requested' AND commit_sha = :'commit'/u);
});

test("ingress activation follows one atomic deployment receipt and parser promotion", () => {
  const previous = deploy.lastIndexOf('ln -sfn -- "$prior_release" "$previous_link"');
  const current = deploy.lastIndexOf('ln -sfn -- "$release_path" "$current_link"');
  const ingress = deploy.lastIndexOf("rm -f -- /run/topomare/rockingest-ingress-disabled");
  const transaction = deploy.lastIndexOf("BEGIN;");
  const receipt = deploy.lastIndexOf("INSERT INTO deployment_receipts");
  const promotion = deploy.lastIndexOf("UPDATE auto_patch_runs");
  const commit = deploy.lastIndexOf("COMMIT;");
  const disableRollback = deploy.indexOf("trap - ERR", commit);

  assert.ok(previous > 0 && previous < current && current < transaction);
  assert.ok(transaction < receipt && receipt < promotion && promotion < commit);
  assert.ok(commit < disableRollback && disableRollback < ingress);
  assert.match(deploy, /WITH inserted_receipt AS \(/u);
  assert.match(deploy, /deployment_receipt_id = \(SELECT id FROM inserted_receipt\)/u);
  assert.match(deploy, /prior_previous_release/u);
  assert.match(deploy, /prior_previous_retirement_present/u);
  assert.match(deploy, /commissioning_was_pending/u);
});

test("same-commit redelivery preserves previous host and registry rollback identities", () => {
  assert.match(deploy,
    /if \[\[ -n \$prior_release && \$prior_release != "\$release_path" \]\]; then/u);
  assert.match(releaseWorkflow, /current=\$\(gh variable get ROCKINGEST_ACTIVE_IMAGE_DIGESTS/u);
  assert.match(releaseWorkflow, /select\(type == "array" and all\(\.\[\]; test/u);
  assert.match(commissioningWorkflow,
    /select\(type == "array" and length == 7 and all\(\.\[\]; test/u);
  assert.match(releaseWorkflow, /if \[\[ "\$current" != "\$active" \]\]; then/u);
  const comparison = releaseWorkflow.indexOf('if [[ "$current" != "$active" ]]');
  const previousWrite = releaseWorkflow.indexOf("ROCKINGEST_PREVIOUS_IMAGE_DIGESTS", comparison);
  const activeWrite = releaseWorkflow.indexOf("ROCKINGEST_ACTIVE_IMAGE_DIGESTS", previousWrite);
  const comparisonEnd = releaseWorkflow.indexOf("          fi", activeWrite);
  assert.ok(comparison > 0 && comparison < previousWrite
    && previousWrite < activeWrite && activeWrite < comparisonEnd);
});

test("the reviewed application service can be enabled for host startup", () => {
  assert.match(startupUnit, /\n\[Install\]\nWantedBy=multi-user\.target\n$/u);
  assert.match(startupUnit,
    /ExecStart=\/usr\/bin\/docker compose .* --no-build --pull never/u);
  assert.doesNotMatch(startupUnit, /docker (?:build|pull)|compose\.development/u);
});

test("delivery and scheduled operations expose no arbitrary host command", () => {
  assert.match(restrictedLauncher, /SSH_ORIGINAL_COMMAND:-.*rockingest-deploy/u);
  assert.match(restrictedLauncher, /only the fixed rockingest-deploy operation is accepted/u);
  assert.match(restrictedLauncher, /dd .*count=17 iflag=fullblock/u);
  assert.match(restrictedLauncher, /max_envelope_expanded_bytes=20971520/u);
  assert.match(restrictedLauncher, /max_release_archive_bytes=41943040/u);
  assert.match(restrictedLauncher, /validation_home="\$validation_dir\/home"/u);
  assert.match(restrictedLauncher, /export HOME=\$validation_home/u);
  assert.match(restrictedLauncher, /export XDG_CACHE_HOME=\$validation_home\/\.cache/u);
  assert.match(restrictedLauncher,
    /trap cleanup EXIT[\s\S]+install -d -o 0 -g 0 -m 0700 -- "\$validation_home"/u);
  assert.match(restrictedLauncher, /envelope_entry_types/u);
  assert.match(restrictedLauncher, /release archive contains a link or special member/u);
  assert.match(restrictedLauncher, /release archive contains a duplicate path/u);
  assert.match(restrictedLauncher, /release archive has an invalid member count/u);
  assert.match(restrictedLauncher, /expected_release_files=\(/u);
  assert.match(restrictedLauncher, /release files differ from the fixed minimal deployment contract/u);
  for (const path of [
    "inventory.json",
    "ops/production/compose.yaml",
    "ops/production/model-price-catalog.v1.json",
    "ops/production/provision-compute-egress.sh",
    "ops/production/strongsidecar-compute-launcher",
    "ops/production/strongsidecar-compute-ssh",
    "publication/automation.publication.json",
    "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
  ]) {
    assert.match(restrictedLauncher, new RegExp(path.replaceAll("/", "\\/"), "u"));
  }
  assert.match(restrictedLauncher, /\.source == \$inventory\.source/u);
  assert.match(restrictedLauncher, /readonly cosign=\/usr\/local\/bin\/cosign/u);
  assert.match(restrictedLauncher, /readonly cosign_version=v3\.1\.3/u);
  assert.match(restrictedLauncher, /version --json/u);
  assert.match(restrictedLauncher,
    /application\/vnd\.dev\.sigstore\.bundle\.v0\.3\+json/u);
  assert.equal(restrictedLauncher.match(/messageSignature/gu)?.length, 1);
  assert.doesNotMatch(restrictedLauncher, /\.pem|\.sig(?:\s|"|')/u);
  assert.match(restrictedLauncher, /reviewed cosign binary is unavailable/u);
  assert.equal(restrictedLauncher.match(/"\$cosign" verify-blob/gu)?.length, 2);
  assert.doesNotMatch(restrictedLauncher, /(?:^|\n)cosign verify-blob/u);
  assert.match(commissioningWorkflow,
    /expected_entries=\(\n\s+inventory\.bundle release\.bundle release\.tar\.gz\n\s+\)/u);
  assert.doesNotMatch(commissioningWorkflow, /inventory\.(?:pem|sig)|release\.(?:pem|sig)/u);
  assert.match(containerLauncher, /backup\) mode=backup/u);
  assert.match(containerLauncher, /restore-rehearsal\) mode=restore-rehearsal/u);
  assert.match(containerLauncher, /restic-init\) mode=init/u);
  assert.match(containerLauncher, /arbitrary launcher arguments are forbidden/u);
});

test("unattended GitHub delivery terminates at one pinned forced-command transport", () => {
  for (const workflow of [releaseWorkflow, commissioningWorkflow]) {
    assert.match(workflow, /DEPLOY_PORT: \$\{\{ vars\.ROCKINGEST_DEPLOY_PORT \}\}/u);
    assert.match(workflow,
      /\[\[ "\$DEPLOY_USER" == root && "\$DEPLOY_PORT" == 10000 \]\]/u);
    assert.match(workflow,
      /"\$known_host_endpoint" == "\[\$DEPLOY_HOST\]:\$DEPLOY_PORT"/u);
    assert.match(workflow, /"\$known_host_type" == ssh-ed25519/u);
    assert.match(workflow, /ssh-keygen -y -f "\$RUNNER_TEMP\/ssh\/key" >\/dev\/null/u);
    assert.match(workflow, /ssh -T -p "\$DEPLOY_PORT" -i "\$RUNNER_TEMP\/ssh\/key"/u);
    assert.match(workflow, /StrictHostKeyChecking=yes/u);
    assert.match(workflow,
      /openssl s_client -quiet -verify_return_error[\s\S]+-verify_hostname \$DEPLOY_HOST/u);
    assert.match(workflow, /-o "ProxyCommand=\$proxy_command"/u);
    assert.match(workflow, /ServerAliveInterval=15 -o ServerAliveCountMax=4/u);
    assert.match(workflow, /UserKnownHostsFile="\$RUNNER_TEMP\/ssh\/known_hosts"/u);
  }

  assert.match(deploySshdConfig, /^Port 2222$/mu);
  assert.match(deploySshdConfig, /^ListenAddress 127\.0\.0\.1$/mu);
  assert.match(deploySshdConfig,
    /^AuthorizedKeysFile \/etc\/topomare\/rockingest\/deploy-ssh\/authorized_keys$/mu);
  assert.match(deploySshdConfig,
    /^ForceCommand \/usr\/local\/libexec\/topomare-rockingest-restricted-deploy$/mu);
  assert.match(deploySshdConfig, /^UsePAM yes$/mu);
  assert.doesNotMatch(deploySshdConfig, /^UsePAM no$/mu);
  for (const disabled of [
    "PasswordAuthentication no",
    "KbdInteractiveAuthentication no",
    "PermitUserEnvironment no",
    "AllowAgentForwarding no",
    "AllowTcpForwarding no",
    "PermitTunnel no",
    "PermitTTY no",
    "DisableForwarding yes"
  ]) {
    assert.match(deploySshdConfig, new RegExp(`^${disabled}$`, "mu"));
  }

  assert.match(deploySshdUnit,
    /ExecStartPre=\/usr\/sbin\/sshd -t -f \/etc\/topomare\/rockingest\/deploy-ssh\/sshd_config/u);
  assert.match(deploySshdUnit,
    /ExecStart=\/usr\/sbin\/sshd -D -e -f \/etc\/topomare\/rockingest\/deploy-ssh\/sshd_config/u);
  assert.match(deploySshdUnit,
    /ConditionFileIsExecutable=\/usr\/local\/libexec\/topomare-rockingest-restricted-deploy/u);
  assert.doesNotMatch(deploySshdUnit, /ConditionPathIsExecutable/u);
  assert.doesNotMatch(deploySshdUnit, /RestrictSUIDSGID/u);
  assert.match(deploySshdUnit, /\n\[Install\]\nWantedBy=multi-user\.target\n$/u);

  assert.match(deployTransport, /\[\[ \$# == 0 \]\]/u);
  assert.match(deployTransport, /readonly selinux_port_type=ssh_port_t/u);
  assert.match(deployTransport,
    /semanage port -a -t "\$selinux_port_type" -p tcp "\$local_port"/u);
  assert.match(deployTransport, /delivery port already has a conflicting SELinux type/u);
  assert.match(deployTransport,
    /\[\[ \$\(selinux_specific_types_for_port\) == "\$selinux_port_type" \]\]/u);
  assert.match(deployTransport,
    /\$1 != "unreserved_port_t"/u);
  assert.match(deployTransport, /for _listener_attempt in \$\(seq 1 10\)/u);
  assert.match(deployTransport, /\[\[ \$listener_ready == true \]\]/u);
  assert.match(deployTransport, /github-actions-ed25519/u);
  assert.match(deployTransport, /github-actions-known-hosts/u);
  assert.match(deployTransport, /ssh-host-ed25519/u);
  assert.match(deployTransport, /0:0:400:1/u);
  assert.equal(deployTransport.match(
    /sed -n -E 's\/\^\(ssh-ed25519 \[A-Za-z0-9\+\\\/\]/gu
  )?.length, 4);
  assert.match(deployTransport,
    /restrict,command="%s" %s rockingest-production-delivery/u);
  assert.match(deployTransport,
    /tailscale funnel --bg --yes --tls-terminated-tcp="\$public_port"[\s\S]+tcp:\/\/127\.0\.0\.1:\$local_port/u);
  assert.doesNotMatch(deployTransport,
    /tailscale funnel --bg --yes --tcp="\$public_port"/u);
  assert.match(deployTransport, /\(\.AllowFunnel \| keys\) == \[\$endpoint\]/u);
  assert.match(deployTransport, /\(\.TCP \| keys\) == \[\$port\]/u);
  assert.match(deployTransport, /\.TCP\[\$port\]\.TerminateTLS == \$tls_name/u);
  assert.match(deployTransport, /dig \+time=2 \+tries=1 \+short "@\$public_resolver"/u);
  assert.match(deployTransport,
    /openssl s_client -quiet -verify_return_error[\s\S]+-verify_hostname \$funnel_dns_name/u);
  assert.match(deployTransport, /-o "ProxyCommand=\$proxy_command"/u);
  assert.match(deployTransport, /printf 'invalid-envelope' \| ssh -T -p "\$public_port"/u);
  assert.match(deployTransport, /\[\[ \$probe_status == 65 \]\]/u);
  assert.doesNotMatch(deployTransport, /(?:cat|base64).*\$client_key/u);
  assert.doesNotMatch(deployTransport, /export .*client_key|DEPLOY_KEY=/u);
});

test("container launcher resolves reviewed aliases to one paired immutable release", () => {
  assert.match(containerLauncher,
    /-L \/opt\/topomare\/rockingest\/current && -L \/etc\/topomare\/rockingest\/production\.env/u);
  assert.match(containerLauncher,
    /-L \/opt\/topomare\/rockingest\/commissioning && -L \/etc\/topomare\/rockingest\/commissioning\.env/u);
  assert.match(containerLauncher,
    /release_root=\$\(\/usr\/bin\/readlink -e -- "\$release_link"\)/u);
  assert.match(containerLauncher,
    /environment_file=\$\(\/usr\/bin\/readlink -e -- "\$environment_link"\)/u);
  assert.match(containerLauncher, /release_commit=\$\{release_root##\*\/\}/u);
  assert.match(containerLauncher,
    /release_root == \/opt\/topomare\/rockingest\/releases\/\$release_commit/u);
  assert.match(containerLauncher,
    /environment_file == \/etc\/topomare\/rockingest\/environments\/\$release_commit\.env/u);
  assert.match(containerLauncher, /-f \$environment_file && ! -L \$environment_file/u);
  assert.doesNotMatch(containerLauncher,
    /readonly environment_file=\/etc\/topomare\/rockingest\/(?:production|commissioning)\.env/u);
});

test("pre-provisioned networks and volumes are rejected when ownership or isolation drifts", () => {
  assert.match(provisionStorage, /setfacl --modify user:0:r-x,default:user:0:r-x/u);
  assert.match(provisionStorage, /default:user:0:r-x/u);
  assert.match(provisionStorage, /setfacl --remove-all --remove-default/u);
  assert.match(provisionStorage, /expected_evidence_acl=/u);
  assert.match(provisionStorage, /expected_restore_acl=\$'user::rwx\\ngroup::---\\nother::---'/u);
  assert.match(provisionStorage, /expected_repository_acl=/u);
  assert.match(provisionStorage, /stat -c %a.*restore_path.*== 700/su);
  assert.match(provisionStorage, /stat -c %a.*repository_path.*== 700/su);
  assert.match(deploy, /mountpoint -q -- \/srv\/topomare-data/u);
  assert.match(deploy, /Rockingest evidence, restore-scratch, or repository host boundary drifted/u);
  assert.match(deploy, /expected_evidence_acl=/u);
  assert.match(deploy, /expected_restore_acl=\$'user::rwx\\ngroup::---\\nother::---'/u);
  assert.match(deploy, /expected_repository_acl=/u);
  assert.doesNotMatch(deploy, /restore_postgres_uid=999/u);
  assert.match(deploy, /stat -c %a.*restore_host_path.*== 700/su);
  assert.match(deploy, /stat -c %a.*repository_host_path.*== 700/su);
  assert.match(provisionStorage, /topomare\.owner.*rockingest/su);
  assert.match(provisionStorage, /existing named volume is not an owned local Rockingest volume/u);
  assert.match(provisionStorage, /existing network does not match the reviewed Rockingest boundary/u);
  assert.match(provisionStorage, /\.Internal.*== "\$internal"/su);
  assert.match(provisionStorage, /\.Attachable.*== false/su);
});

test("strongsidecar permits reviewed storage while its compute class stays stateless", () => {
  assert.match(repositoryRules, /approved Rockingest compute and durable-storage node/u);
  assert.doesNotMatch(repositoryRules, /not a storage target|never retain Rockingest/u);
  assert.match(computeSsh,
    /\^\(boundary-status\|stage-image\|restore-rehearsal\).*rockingest-database@sha256/u);
  assert.match(computeSsh, /SSH_ORIGINAL_COMMAND/u);
  assert.match(computeSsh, /readonly instance=rockingest-compute/u);
  assert.match(computeLauncher, /--network none/u);
  assert.match(computeLauncher, /--read-only/u);
  assert.match(computeLauncher, /--pull never/u);
  assert.match(computeLauncher, /--tmpfs \/work:/u);
  assert.doesNotMatch(computeLauncher, /--volume|RESTIC|backup_repository|evidence_volume/u);
  assert.match(computeLauncher, /mktemp -d \/run\/rockingest-compute-auth/u);
  assert.match(computeLauncher, /cleanup_auth/u);
  assert.match(deploy, /strongsidecar compute launchers differ from the signed release/u);
  assert.match(deploy, /stage-image \$database_reference/u);
  assert.match(deploy, /compute_registry_config/u);
});

test("compute egress permits only pinned SSH and drops every other flow", () => {
  assert.match(computeEgress, /readonly target=192\.168\.8\.163/u);
  assert.match(computeEgress, /readonly bridge=rockingest-cmp0/u);
  assert.match(computeEgress, /ip daddr \$\{target\} tcp dport 22[\s\S]+counter accept/u);
  assert.match(computeEgress, /iifname "\$\{bridge\}" counter drop/u);
  assert.match(computeEgress, /oifname "\$\{bridge\}" counter drop/u);
  assert.match(computeEgress, /type filter hook forward priority -4/u);
  assert.match(computeEgress, /type filter hook input priority -4/u);
  assert.match(computeEgress, /topomare_rockingest_compute_egress/u);
  assert.match(computeEgress, /apply_firewall/u);
  assert.match(computeEgress,
    /if \[\[ \$source_path != "\$installed_path" \]\]; then[\s\S]+?install -o 0 -g 0 -m 0555/u);
  const prepare = computeEgress.indexOf("prepare() {");
  const installBoundary = computeEgress.indexOf("install_boot_boundary", prepare);
  const applyFirewall = computeEgress.indexOf("apply_firewall", installBoundary);
  const ensureNetwork = computeEgress.indexOf("ensure_network", applyFirewall);
  assert.ok(prepare >= 0 && installBoundary > prepare && applyFirewall > installBoundary &&
    ensureNetwork > applyFirewall);
  assert.match(deploy, /provision-compute-egress\.sh" --check/u);
  assert.match(provisionStorage,
    /readonly installed_path=\/usr\/local\/libexec\/topomare-rockingest-provision-storage/u);
  assert.match(provisionStorage,
    /compute_egress=\/usr\/local\/libexec\/topomare-rockingest-compute-egress/u);
  assert.match(provisionStorage, /\*\/ops\/production\/provision-storage\.sh\)/u);
  assert.match(provisionStorage, /"\$compute_egress" --prepare/u);
});

test("host deployment validates local secrets without accepting CI secret values", () => {
  assert.match(deploy, /secret_path_keys=\(/u);
  assert.match(deploy, /service_readable_secret_keys=\(/u);
  assert.match(deploy, /Rockingest secret directory must be root:root mode 0700/u);
  assert.match(deploy, /stat -c %u.*== 0/su);
  assert.match(deploy, /stat -c %g.*expected_secret_gid/su);
  assert.match(deploy, /stat -c %a.*expected_secret_mode/su);
  assert.match(deploy, /expected_secret_gid=10001/u);
  assert.match(deploy, /expected_secret_mode=440/u);
  assert.match(deploy, /must be a direct child of %s/u);
  assert.match(deploy, /database passwords must be valid and pairwise distinct/u);
  assert.match(deploy, /postgresql:\/\/\$role:\$password@database:5432\/climbing_guide_ingest/u);
  assert.match(deploy, /302a300506032b656e032100\[a-f0-9\]\{64\}/u);
  assert.match(deploy, /model credential files are not one matching X25519 key pair/u);
  assert.doesNotMatch(commissioningWorkflow,
    /ROCKINGEST_(?:BOOTSTRAP|MIGRATOR|RUNTIME|API|MODEL_PROXY|BACKUP)_PASSWORD/u);
  assert.match(deploy,
    /registry_auth_dir=\$\(mktemp -d \/run\/topomare-rockingest-deploy-registry\.XXXXXXXX\)/u);
  assert.match(deploy,
    /stat -c '%u:%g:%a:%h' -- "\$registry_auth_dir"\) == 0:0:700:2/u);
  assert.match(deploy,
    /install -o 0 -g 0 -m 0400 -- "\$compute_registry_config" "\$registry_auth_dir\/config\.json"/u);
  assert.match(deploy, /export DOCKER_CONFIG=\$registry_auth_dir/u);
  assert.match(deploy,
    /\/run\/topomare-rockingest-deploy-registry\.\*\)[\s\S]+unlink -- "\$registry_auth_dir\/config\.json"[\s\S]+rmdir -- "\$registry_auth_dir"/u);
  assert.doesNotMatch(commissioningWorkflow, /DOCKER_CONFIG|REGISTRY_AUTH/u);
});

test("host deployment binds Restic to one root-only local repository without cloud credentials", () => {
  assert.match(deploy, /Restic repository must be the exact reviewed local volume path/u);
  assert.match(deploy, /\/var\/lib\/rockingest\/restic-repository/u);
  assert.match(deploy,
    /ROCKINGEST_BACKUP_REPOSITORY_VOLUME:rockingest-backup-repository-v1/u);
  assert.match(deploy,
    /ROCKINGEST_BACKUP_REPOSITORY_VOLUME:\$repository_host_path/u);
  assert.doesNotMatch(deploy, /AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|BACKUP_EGRESS/u);
  assert.doesNotMatch(provisionStorage, /rockingest-backup-egress-v1/u);
});

test("Platform egress policy has only capture, model, and GitHub boundaries", () => {
  const manifest = JSON.parse(egressPolicy);
  assert.deepEqual(manifest.networks.map((network) => network.class),
    ["capture", "model", "github"]);
  assert.equal(JSON.stringify(manifest).includes("backup-egress"), false);
  assert.equal(JSON.stringify(manifest).includes("RESTIC_REPOSITORY"), false);
});

test("commissioning redelivers only the original successful signed artifact", () => {
  const artifactLookup = commissioningWorkflow.indexOf(
    'actions/runs/$SOURCE_RUN_ID/artifacts?per_page=100'
  );
  const artifactDownload = commissioningWorkflow.indexOf("gh run download", artifactLookup);
  const fallbackTag = commissioningWorkflow.indexOf(
    'evidence_tag="rockingest-evidence-${SOURCE_COMMIT}-${SOURCE_RUN_ID}-${run_attempt}"'
  );
  const fallbackDownload = commissioningWorkflow.indexOf("gh release download", fallbackTag);
  const inventoryMatch = commissioningWorkflow.indexOf("cmp --silent");
  const delivery = commissioningWorkflow.indexOf("ssh -T");
  const commissioned = commissioningWorkflow.indexOf("ROCKINGEST_COMMISSIONED");
  assert.ok(artifactLookup > 0 && artifactLookup < artifactDownload);
  assert.ok(artifactDownload < fallbackTag && fallbackTag < fallbackDownload);
  assert.ok(fallbackDownload < inventoryMatch);
  assert.ok(inventoryMatch < delivery && delivery < commissioned);
  assert.match(commissioningWorkflow, /\.path == "\.github\/workflows\/release-deploy\.yml"/u);
  assert.match(commissioningWorkflow, /\.head_sha == \$commit/u);
  assert.match(commissioningWorkflow, /\.target_commitish == \$commit/u);
  assert.match(commissioningWorkflow,
    /\(\.assets \| length\) == 2[\s\S]+all\(\.assets\[\]; \.state == "uploaded" and \.size > 0\)/u);
  assert.match(commissioningWorkflow,
    /\(\[\.assets\[\]\.name\] \| sort\)[\s\S]+"inventory\.json", "rockingest-deployment-envelope\.tar\.gz"/u);
  assert.match(commissioningWorkflow,
    /\.total_count <= 100 and \(\.artifacts \| length\) == \.total_count/u);
  assert.match(commissioningWorkflow, /elif \[\[ \$\{#artifact_ids\[@\]\} == 0 \]\]/u);
  assert.match(commissioningWorkflow, /multiple retained artifacts with the exact release name/u);
  assert.match(commissioningWorkflow, /if \[\[ \$status == 78 \]\]/u);
  assert.match(commissioningWorkflow,
    /Record active and previous registry protections[\s\S]+GH_TOKEN: \$\{\{ secrets\.ROCKINGEST_RELEASE_STATE_TOKEN \}\}/u);
  assert.doesNotMatch(commissioningWorkflow,
    /Record active and previous registry protections[\s\S]+GH_TOKEN: \$\{\{ secrets\.GITHUB_TOKEN \}\}/u);
  assert.match(releaseWorkflow,
    /Record active and previous registry protections[\s\S]+GH_TOKEN: \$\{\{ secrets\.ROCKINGEST_RELEASE_STATE_TOKEN \}\}/u);
  assert.doesNotMatch(commissioningWorkflow, /build-production-release|docker build|actions\/checkout/u);
});

test("Platform route gate has a narrow commissioning exception while general ingress stays closed", () => {
  const manifest = JSON.parse(routeGate);
  assert.ok(Array.isArray(manifest.generalRouteEnableConditions));
  assert.match(manifest.generalRouteEnableConditions.join("\n"), /current.*successful signed release/u);
  assert.match(manifest.generalRouteEnableConditions.join("\n"), /ingress-disabled is absent/u);
  assert.equal(manifest.commissioningGate.audience,
    "the single Platform owner holding climbing_ingest.configure");
  assert.equal(manifest.commissioningGate.generalReviewAndCatalogRoutes, "denied");
  assert.match(manifest.commissioningGate.enableConditions.join("\n"),
    /ingress-disabled is present.*deny the general route/u);
});
