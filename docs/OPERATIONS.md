# Rockingest production operations

This runbook covers the current Platform V3 workspace and Codex ChatGPT
subscription runtime. Historical source trees are provenance inputs only and
are never active runtime paths.

## Authority and invariants

Rockingest owns immutable capture, extraction evidence, candidates, reviews,
parser improvement, sealed proposals, and submission receipts. Platform owns
IAM, sessions, users, roles, and grants. RockDB alone owns canonical Catalog
data. Production must therefore preserve these boundaries:

- expose only static assets, Platform auth and four authorization projections,
  and `/api/workspace/v1` at the browser gateway;
- preserve the exact browser credential and require the session UUID to match
  the applicable Platform projection UUID;
- submit only strict V1 proposals to `POST /v1/catalog/proposals`;
- require a human Final Stamp before sealing or submission;
- treat parser and Codex output as candidate evidence, never truth;
- never add direct Catalog SQL, dual writes, service-delegated human identity,
  an API-key control plane, or a publication fallback.

[`ops/production/compose.yaml`](../ops/production/compose.yaml) is the sole
state-host production Compose input. Never combine it with the development
Compose file. Production uses only digest-qualified release images and never
builds or mounts source, exposes the Docker socket, or runs application code as
a host Node/Python service.

## External prerequisites

Before a delivery is enabled, Platform and RockDB owners must deploy and lock
the contracts named by the signed release:

1. Platform browser boundary V3 at `https://rockingest.topomare.de`, retaining
   `climbing-ingest`, `CLIMBING_INGEST`, and `climbing_ingest.submit` and
   supplying the `review`, `operate`, `submit`, and `configure` projections.
2. RockDB strict V1 proposal intake at `POST /v1/catalog/proposals`.
3. The reviewed route, monitoring, storage, alert, and restricted-egress
   declarations in [`ops/integration`](../ops/integration).
4. The shared `topomare-providers-v1` network and the exact Rockingest egress
   networks for capture, Codex subscription traffic, GitHub, and the
   profile-selected recovery executor.
5. An encrypted `/srv/topomare-data` mount with at least 15 percent free.

Record the two deployed provider commits as one lowercase 40-character commit
plus a newline in root-owned, non-group/other-writable regular files:

```text
/etc/topomare/rockingest/platform-contract.commit
/etc/topomare/rockingest/rockdb-contract.commit
```

The release verifier compares them with Inventory V3. A locally edited
provider checkout is not acceptance evidence.

## Reviewed host boundary

The state host requires Docker Engine with Compose V2, `jq`, `curl`, OpenSSH,
GNU coreutils/tar, ACL tools, Restic support supplied by the database image,
and the exact cloudflared and Cosign versions/hashes checked by the deployer.
Install the reviewed files as root:

```bash
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0755 ops/production/restricted-deploy-launcher \
  /usr/local/libexec/topomare-rockingest-restricted-deploy
install -o root -g root -m 0755 ops/production/host-deploy-release.sh \
  /usr/local/libexec/topomare-rockingest-deploy-release
install -o root -g root -m 0755 ops/production/rockingest-container-launcher \
  /usr/local/libexec/topomare-rockingest-container-launcher
install -o root -g root -m 0755 ops/production/provision-deploy-transport.sh \
  /usr/local/libexec/topomare-rockingest-provision-deploy-transport
install -o root -g root -m 0755 ops/production/provision-storage.sh \
  /usr/local/libexec/topomare-rockingest-provision-storage
install -o root -g root -m 0555 ops/production/provision-recovery-egress.sh \
  /usr/local/libexec/topomare-rockingest-recovery-egress
install -o root -g root -m 0755 ops/production/restricted-egress-firewall \
  /usr/local/libexec/topomare-rockingest-restricted-egress
install -o root -g root -m 0755 ops/production/cleanup-rockingest.sh \
  /usr/local/libexec/topomare-rockingest-cleanup
install -o root -g root -m 0555 ops/production/codex-auth-import \
  /usr/local/libexec/topomare-rockingest-codex-auth-import
install -o root -g root -m 0555 \
  ops/production/record-subscription-cutover-acceptance \
  /usr/local/libexec/topomare-rockingest-record-subscription-cutover-acceptance
install -d -o root -g root -m 0700 /etc/topomare/rockingest/deploy-ssh
install -o root -g root -m 0600 ops/production/deploy-sshd_config \
  /etc/topomare/rockingest/deploy-ssh/sshd_config
install -o root -g root -m 0644 ops/production/systemd/topomare-rockingest* \
  /etc/systemd/system/
install -d -o root -g root -m 0755 /etc/systemd/system/docker.service.d
install -o root -g root -m 0644 \
  ops/production/systemd/docker.service.d/50-topomare-rockingest-egress-firewall.conf \
  /etc/systemd/system/docker.service.d/
systemctl daemon-reload
systemctl enable topomare-rockingest-egress-firewall.service
systemctl reload-or-restart topomare-rockingest-egress-firewall.service
```

Do not install a generic host job runner. The only scheduled host entry points
are the application Compose unit and the reviewed backup/restore container
launcher. Docker requires the enabled Rockingest firewall unit and is ordered
after it, so failure to resolve or load the reviewed egress sets blocks future
daemon starts.

## Dedicated GitHub delivery transport

GitHub delivery uses a separate sshd bound only to `127.0.0.1:2222`. Its sshd
configuration and sole `authorized_keys` entry both force
`topomare-rockingest-restricted-deploy`; passwords, TTYs, forwarding,
interactive shells, and the host's ordinary SSH listener are forbidden.
The centrally managed Cloudflare Tunnel exposes `deploy.topomare.de` through a
Service Auth policy and routes it only to that loopback listener.

After the central tunnel configuration is installed, provision and validate
the boundary:

```bash
/usr/local/libexec/topomare-rockingest-provision-deploy-transport
```

The provisioner creates a dedicated client key and host key, validates the
loopback listener and exact tunnel route, and performs a local negative-envelope
probe. The workflow must additionally pass a real GitHub-to-target probe using
Cloudflare Access Service Auth before delivery is accepted.

The only GitHub secret inputs are read from these root-owned files and must be
sent on stdin without printing, putting the private key in argv, or exporting
it in an environment variable:

```text
/etc/topomare/rockingest/deploy-ssh/github-actions-ed25519
/etc/topomare/rockingest/deploy-ssh/github-actions-known-hosts
```

The three non-secret endpoint values come from
`github-actions-endpoint.env`. The expected workflow values are user `root`,
port `22`, and `deploy.topomare.de`.

## Static configuration and secrets

Create the fixed roots without symlinks:

```bash
install -d -o root -g root -m 0700 \
  /etc/topomare/rockingest \
  /etc/topomare/rockingest/secrets \
  /etc/topomare/rockingest/environments \
  /etc/topomare/rockingest/incident-holds
install -d -o root -g root -m 0755 \
  /opt/topomare/rockingest \
  /opt/topomare/rockingest/releases
```

Create `/etc/topomare/rockingest/runtime.env` from
[`ops/production/.env.example`](../ops/production/.env.example). Remove all
seven image entries and the five release-derived entries
`ROCKINGEST_RELEASE_COMMIT`, `ROCKINGEST_RELEASE_TREE`, and
`ROCKINGEST_AUTOMATION_GIT_VOLUME`, `ROCKINGEST_CUTOVER_PHASE`, and
`ROCKINGEST_MIGRATION_CEILING`; the verified delivery supplies them.
Set phase and ceiling only through the signed inventory. Keep `runtime.env`
root-owned mode `0600`; it contains paths and resource identifiers, never
plaintext secret values.

Provision five pairwise-distinct URL-safe database passwords of at least 32
characters:

| Role | Purpose |
| --- | --- |
| `climbing` | PostgreSQL bootstrap owner |
| `climbing_migrator` | append-only migrations and ACL reconciliation |
| `climbing_runtime` | workers, queues, review workflow, and automation |
| `climbing_api` | browser/API workflow, sealing, audit, and receipts |
| `climbing_backup` | read-only recovery-set capture and recovery receipts |

The four URL files must be exactly
`postgresql://ROLE:PASSWORD@database:5432/climbing_guide_ingest`, using the
matching password. There is no current model-proxy database role.

All secret paths are distinct direct children of
`/etc/topomare/rockingest/secrets`. Only the migrator/runtime/API URL files and
internal mutation token and the two Catalog provider tokens are `root:62005` mode `0440`. Database password files,
the backup URL, GitHub automation PAT, Restic password, recovery-executor SSH key,
pinned known-hosts, and GHCR-only registry configuration are `root:root` mode
`0400`. The host deployer rejects extra permissions, links, malformed values,
duplicate passwords, or a non-GHCR registry entry.

New signed Inventory V4 releases use `evidence_review` with
`039_codex_account_login.sql` and Catalog proposal contract version 2.
Historical `local_parser_releases` inventories retain ceiling 030 and contract
version 1. Their signed identity and sealed V1 payloads remain readable.

The production API mounts `ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE` and
`ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE` as separate files. Their values match the
RockDB API evidence client and bounded source-copy worker, respectively. Both
must be commissioned together and differ from the internal mutation token.
They authorize machine evidence reads and byte copying; human review and
submission continue to use the exact browser session and Platform UUID.

The API also mounts `ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE` and
`ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE` as separate `root:62005` mode `0440`
files. Its private listener exposes only the two machine provider routes at
`https://rockingest-provider:4103` on the provider network; port 4103 is never
published on the host. The private CA certificate at
`/etc/topomare/rockingest/secrets/catalog-provider-ca` is `root:root` mode `0444`,
mirrored byte-for-byte to RockDB's `rockingest-provider-ca` file. The CA signing
key `catalog-provider-ca-key` is `root:root` mode `0400` and enters no container.
The recovery closure binds all four producer TLS files and the public CA mirror.

Inventories selecting `169.254.74.1:5055/topomare` also bind the registry startup
boundary in `registryAuthority`. Recovery includes the exact reviewed
`topomare-rockingest-registry-loopback.service` unit, its Docker `requires`
symlink, and `/etc/docker/certs.d/169.254.74.1:5055` with mode `0700`. The client
CA, certificate and private key retain modes `0444`, `0600` and `0400` respectively.
The closure also binds `local-release.json`, the registry server configuration,
server certificate and key, and the CA certificate and signing key. Restore
checks their exact bytes, owners, modes, complete file set and CA mirror before
cold recovery succeeds. Historical `127.0.0.1` inventories retain their existing
closure and original registry files.

An `evidence_review` recovery closure also binds both mirrored credential pairs,
their exact owner/group/mode and hashes, and the installed RockDB source overlay,
security inputs and unit drop-in. The encrypted restore must reproduce those
files before it can report verified recovery. Stage the selected RockDB release
and its private provider configuration before capturing that closure.

For isolated validator regression tests, seed the subject-publication integration
database, then run `scripts/tests/fixtures/verify-source-evidence-restore.mjs` in
the bounded Node test container with `SOURCE_EVIDENCE_RESTORE_ADMIN_URL` and
`SOURCE_EVIDENCE_RESTORE_SOURCE_DATABASE`. It creates a disposable clone and
checks successful restoration plus altered-evidence, unsafe-grant, and QR trigger cases;
all temporary role changes roll back. Full release qualification still runs the
normal database and immutable-file restore rehearsal.

## Codex ChatGPT authentication

Codex CLI is fixed at `0.153.4`. It uses ChatGPT subscription authentication,
not an OpenAI API key. Place a root-owned mode `0400` ChatGPT auth document
with a stable account ID in the system credential store as `source-auth`, then
invoke the argument-free credential consumer through its systemd unit:

```bash
sudo systemctl start topomare-rockingest-codex-auth-import.service
```

The bootstrap and recovery consumer validates the credential boundary and atomically installs only
`/etc/topomare/rockingest/secrets/codex-subscription/auth.json` in a root-owned
`0700` directory, with the file mode `0400`. A later import may refresh the
same account. An administrator with the configure permission can use
**Operations → Codex runtime → Change ChatGPT account** for an intentional
account replacement. The UI exposes only the fixed verification URL, temporary
device code, state, and an account fingerprint; the controller installs the
new cache server side. Never print or relocate the cache, place it in
argv/environment, or add an API key.

Each of the three controllers stages its own private tmpfs copy, runs one
unprivileged Codex child, and may synchronize a valid same-account refresh.
Restricted egress allows only the reviewed ChatGPT auth/product hosts. Auth or
rate-limit failure degrades Codex work while capture and human review remain
available.

## Storage, networks, and recovery execution

The encrypted HDD contains exactly these persistent Rockingest classes:

| Host path | Ownership/mode | Purpose |
| --- | --- | --- |
| `/srv/topomare-data/apps/rockingest/evidence` | `62005:62005` `0750` plus reviewed ACL | immutable originals and derived evidence |
| `/var/lib/topomare/rockingest/backup-scratch` | `root:root` `0700` | bounded recovery staging |
| `/var/lib/topomare/rockingest/restic-repository` | `root:root` `0700` | encrypted local Restic repository |

After the restricted capture, Codex, combined automation, and rollback GitHub
egress networks and the provider network exist, run:

```bash
sudo /usr/local/libexec/topomare-rockingest-provision-storage
```

It repairs exact ACLs, creates only the allowlisted named volumes/private
networks, installs the recovery-egress firewall before its bridge exists, and
checks every label and path. A Docker network label is not itself an egress
filter; the Platform/host enforcement must be active.

The signed host profile renders
`/etc/topomare/rockingest/recovery-executor.json`, implementing
`topomare.recovery-executor.v1`. The runtime environment must match its mode,
endpoint, port, user, and known-hosts path exactly. Remote mode uses the
dedicated `topomare-recovery-executor` identity (UID/GID 62013), not the
`topomare-recovery` append-only repository identity (UID/GID 62007).

Bootstrap the recovery node first, including its profile-pinned Cosign 3.1.3.
Generate a distinct Ed25519 client key for this interface. Keep its private key
only at
`/etc/topomare/rockingest/secrets/rockingest-recovery-executor-ssh-private-key`
on the application host, mode `0400`; install only its one-line public key at
`/etc/topomare/recovery-node/rockingest-executor-client.pub` on the recovery
node, root-owned mode `0400`. Copy the rendered executor contract byte-for-byte
to
`/etc/topomare/recovery-node/rockingest-recovery-executor.json`, root-owned and
not group/other writable. From the exact signed Rockingest release on the
recovery node, run:

```bash
sudo ./ops/production/provision-recovery-executor.sh apply \
  --recovery-profile /etc/topomare/recovery-node/profile.json \
  --executor-contract /etc/topomare/recovery-node/rockingest-recovery-executor.json
```

The provisioner installs a dedicated sshd on the profile-selected endpoint
(port 2223 in the production profile), permits that port only from the
recovery-node profile's client IPv4, and makes the reviewed wrapper the
account's login shell as well as both SSH forced-command boundaries. Password,
keyboard-interactive, PTY, forwarding, user environment, and user RC access are
disabled. The account receives an unretained high-entropy password hash solely
to avoid cross-distribution locked-account semantics; no password
authentication is enabled.

Copy the generated one-line
`/etc/topomare/recovery-node/rockingest-executor-known-hosts` back to the
application host at the contract's known-hosts path, root-owned mode `0400`.
Retain the immutable provisioning receipt. Verify the installed boundary with:

```bash
sudo /usr/local/libexec/topomare-rockingest-provision-recovery-executor check \
  --recovery-profile /etc/topomare/recovery-node/profile.json \
  --executor-contract /etc/topomare/recovery-node/rockingest-recovery-executor.json
```

Only UID 62013 joins the rootful Docker group; the provisioner fails if UID
62007 has Docker control. The forced command accepts only
`boundary-status`, `stage-image`, and `restore-rehearsal` for the exact
signed database image digest. Registry auth is received on stdin into
`/run/topomare/recovery-executor`, and every exit destroys it. The restore job
has no network, uses tmpfs, and is resource/time bounded.

## Signed release delivery

The release workflow builds, tests, scans, publishes, and signs seven images
and an Inventory V3 bundle. The inventory binds source commit/tree, provider
commits, image digests, Codex version, cutover phase, and migration ceiling.
Delivery accepts only the bounded signed archive over the forced SSH command;
it does not accept configuration or credentials from CI.

When GitHub cannot allocate any runner, the repository owner may explicitly
authorize the pinned one-time operator recovery manifest. That path may reuse
only images from the named workflow run after their build, vulnerability,
publication, and image-signing gates succeeded. The operator assembler requires
a clean `main` synchronized with `origin/main`, permits only the manifest's
explicit configuration and test changes while refusing application, database,
package, and worker code drift, re-verifies every image signature and immutable
source-tree tag, and records the outer-bundle-signature waiver in the retained
release. The normal host deployer still performs provider, backup, recovery-
executor, migration, rollback, browser-boundary, receipt, and ten-minute core
health gates.

There are exactly two rollout phases:

| Phase | Ceiling | Purpose |
| --- | --- | --- |
| `subscription_additive` | `027_workspace_and_codex_subscription.sql` | deploy V3 workspace and subscription controllers while retaining inaccessible rollback-only legacy objects |
| `api_control_retirement` | `029_immutable_source_artifacts.sql` | remove legacy API-control objects and role, then install final evidence immutability guards |

The deployer rejects any other phase/ceiling pair. The migration runner verifies
the entire append-only ledger but applies only through the signed ceiling.

### Phase 1: additive release

1. Dispatch `release-deploy.yml` with `cutover_phase=subscription_additive`, or
   let an enabled `main` push use the default phase.
2. Confirm the signed release is current and the private `/ready` and `/metrics`
   endpoints are healthy through the Platform monitoring boundary.
3. Sign in through Platform and complete one real file workflow: upload,
   immutable evidence, deterministic and candidate review, human Final Stamp,
   strict RockDB submission, and visible receipt.
4. Complete the equivalent monitored-URL workflow, including an immutable web
   snapshot and receipt. Both flows must occur after the additive deployment's
   health-gate timestamp.
5. Confirm raw/internal and retired administration routes return 404 at the
   gateway, anonymous session/workspace requests return 401, and the session
   and all required projection UUIDs match for the operator.
6. Record the machine-verified acceptance as root:

```bash
sudo /usr/local/libexec/topomare-rockingest-record-subscription-cutover-acceptance
```

The command accepts no arguments. It queries the active database and writes one
immutable `root:root` mode-`0400` receipt at
`/opt/topomare/rockingest/cutover-acceptance/<additive-commit>.json`. It fails if
either complete post-baseline flow is absent.

### Phase 2: retirement

Dispatch the same workflow manually with
`cutover_phase=api_control_retirement`. The host revalidates the signed
additive baseline receipt and its referenced file/URL evidence immediately
before migration. It then applies migrations 028 and 029, drops the exact
historical role/tables, removes only recognized legacy secret files, removes
only empty Rockingest-owned legacy networks, and starts the current stack with
orphan removal inside the deploy boundary.

Retirement fails closed if the baseline, receipt, resources, ownership, or
database evidence differs. Do not hand-edit the receipt or manually delete
legacy resources to bypass the validator.

## Health gate, rollback, and migrations

Every upgrade captures a recovery set before migration, reconciles database
roles, verifies the old API against the migrated schema, advances release and
environment links atomically, and records a digest-bound deployment receipt.
The gateway checks include current public behavior and negative raw-route
behavior.

If startup or the health gate fails, the deployer restores the previous code
and environment links. It never reverses an applied migration. The ceiling
design lets the additive release restart even when later ledger entries are
already recorded. Never rewrite an applied migration or run an ad hoc down
migration.

Place a root-owned marker at
`/etc/topomare/rockingest/incident-holds/<commit>` before cleanup when a release
must be retained for investigation. Cleanup is exact-scope and protects active,
previous, accepted-baseline, and incident-held state; never use global Docker,
volume, filesystem, Git, or home-directory pruning.

## Backup and recovery

The container launcher accepts only `backup`, `restore-rehearsal`, or
`restic-init`. Initialize the scoped repository once through that launcher,
then enable the timers only after a release is current:

```bash
sudo /usr/local/libexec/topomare-rockingest-container-launcher restic-init
sudo systemctl enable --now topomare-rockingest.service
sudo systemctl enable --now topomare-rockingest-backup.timer
sudo systemctl enable --now topomare-rockingest-restore-rehearsal.timer
```

Backup runs daily at 02:15 Europe/Lisbon with exact 30-day retention. Restore
rehearsal runs monthly on day 1 at 03:30 and uses the forced remote executor
boundary. A recovery epoch couples the repeatable-read database dump and exact
evidence hash manifest; restore must validate both together.

The local Restic repository shares the evidence disk's fault domain. Maintain
separate encrypted off-host recovery coverage and test its retrieval according
to the infrastructure owner's policy. Never restore into the production
database as a rehearsal.

## Monitoring and incident response

Platform scrapes loopback `127.0.0.1:3351`. Watch core readiness, Codex auth,
backlog age, current workload, rate-limit delay, pressure pauses, automation,
backup/restore age and failure, and evidence capacity. Metrics and logs must not
contain credentials, mutable user names, request bodies, model pricing, or token
usage.

On a Codex-only incident, leave deterministic capture and human review online;
inspect the sanitized Operations view and start a fresh account login there if
needed. On pressure, lease, or rate-limit signals,
allow the sequential queues to back off rather than starting parallel jobs. On
evidence or database integrity failure, stop mutation, preserve the active
release and recovery evidence, and follow the isolated restore procedure.

Use targeted repository tests for changes. Database, Docker-network,
browser-runtime, backup/restore, and image-boundary drills require isolated CI
infrastructure; do not run them casually on the state host.
