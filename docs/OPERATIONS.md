# Rockingest production operations

## Deployment state and authority

The repository implementation is ready for a fresh deployment, but production
must remain dormant until the Platform owner has published and deployed the
browser-boundary V2 contract. The required contract is described in
[`README.md`](../README.md) and [`architecture.md`](architecture.md). The
provider verifier must pass against locked, deployed Platform and RockDB
commits; a locally edited provider checkout is not acceptable evidence.

Rockingest owns immutable capture, extraction, candidate review, parser
improvement, sealed proposals, and submission receipts. Platform owns every
identity, session, role, and grant. RockDB alone owns canonical Catalog data.
Never add a publication fallback, direct Catalog SQL, copied IAM data, or a
service-delegated human identity.

Production is fresh-only:

- Do not inspect, mount, migrate, alter, clean, or reuse any
  `/home/sidecar/climbing-guide-ingest*` checkout or live volume.
- Provision new Rockingest database, evidence, automation, and restore-scratch
  volumes with the exact names in the release environment.
- Render only [`ops/production/compose.yaml`](../ops/production/compose.yaml).
  Never combine it with `compose.development.yaml`.
- Run no host Node, Python, parser, or application service. Host scheduling may
  invoke only the reviewed container launcher.

## Prerequisites owned outside Rockingest

Before provisioning, the Platform/RockDB owners must complete all of the
following:

1. Deploy Platform browser boundary V2 at the sole canonical origin
   `https://rockingest.topomare.de`, retain `climbing-ingest`,
   `CLIMBING_INGEST`, and `climbing_ingest.submit`, add
   `climbing_ingest.configure`, and initially grant the administrator role only
   to the Platform owner.
2. Deploy the strict configuration-authorization projection and the complete
   provider-owned route map. Keep the existing RockDB V1 proposal intake at
   `POST /v1/catalog/proposals`.
3. Install the reviewed integration manifests from [`ops/integration`](../ops/integration):
   the commissioning/general route gate, three restricted-egress policies,
   storage readiness, monitoring target, and alert rules.
4. Retain the exact external `topomare-providers-v1` network. Create the three
   Rockingest-only egress networks with labels
   `topomare.owner=rockingest`,
   `topomare.network-policy=restricted-egress-v1`, and the matching
   `topomare.egress-class` (`capture`, `model`, or `github`).
5. Provide an encrypted `/srv/topomare-data` HDD mount with at least 15% free.
   Docker image layers and PostgreSQL remain on the NVMe-backed Docker root;
   evidence, restore scratch, and the root-only encrypted Restic repository are
   placed in separate Rockingest paths on the encrypted HDD.

Record the deployed provider commits as 40 lowercase hexadecimal characters:

```text
/etc/topomare/rockingest/platform-contract.commit
/etc/topomare/rockingest/rockdb-contract.commit
```

Both files must be root-owned regular files, non-writable by group or other,
and contain only the deployed commit plus a trailing newline. The signed
release inventory must name the same commits.

## Host installation

The production host needs Docker Engine with Compose V2, `jq`, `curl`, OpenSSL,
GNU coreutils/tar, the `acl` tools (`setfacl`/`getfacl`), OpenSSH, and the
reviewed Cosign `v3.1.3` Linux AMD64 binary installed exactly at
`/usr/local/bin/cosign`. Its SHA-256 must be
`4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71`.
Record and independently verify the release, checksum, and Sigstore release
bundle during provisioning. The deployment envelope uses only standardized
Sigstore v0.3 protobuf bundles; detached legacy certificate/signature files are
not accepted.

Install the reviewed host boundaries as root:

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
install -o root -g root -m 0755 ops/production/cleanup-rockingest.sh \
  /usr/local/libexec/topomare-rockingest-cleanup
install -o root -g root -m 0755 ops/production/provision-storage.sh \
  /usr/local/libexec/topomare-rockingest-provision-storage
install -d -o root -g root -m 0700 /etc/topomare/rockingest/deploy-ssh
install -o root -g root -m 0600 ops/production/deploy-sshd_config \
  /etc/topomare/rockingest/deploy-ssh/sshd_config
install -o root -g root -m 0644 ops/production/systemd/topomare-rockingest* \
  /etc/systemd/system/
systemctl daemon-reload
```

Do not enable the application service or timers until commissioning has made a
release current.

The delivery key must be a dedicated SSH key whose `authorized_keys` entry
forces only the restricted launcher. For a root-owned deployment boundary, use
the equivalent of:

```text
restrict,command="/usr/local/libexec/topomare-rockingest-restricted-deploy" ssh-ed25519 AAAA... rockingest-production-delivery
```

The launcher rejects every `SSH_ORIGINAL_COMMAND` except
`rockingest-deploy`, caps the envelope at 16 MiB, checks the exact archive
shape, verifies both GitHub OIDC signatures, and invokes the host deployer. It
does not accept CI-provided application configuration or secrets. Cosign trust
material is fetched into a private validation-local home beneath the bounded
incoming tree and is destroyed with that validation attempt; deployment never
needs a writable or persistent root home. Private-image verification and pulls
use a `0400` copy of the already validated local GHCR-only restore-staging
configuration in a fresh `/run` directory. Only its path is exported, and the
copy is destroyed on every deployment exit; CI never supplies registry auth.

GitHub delivery does not use the host's ordinary SSH listener. Install an
OpenSSH server and Tailscale, authenticate this state host to its tailnet once,
and invoke the reviewed, argument-free provisioner as root. On an SELinux host,
install the distribution's `semanage` provider as well; the provisioner claims
only TCP port `2222` as `ssh_port_t` and rejects any conflicting local label.

```bash
/usr/local/libexec/topomare-rockingest-provision-deploy-transport
```

It generates one dedicated client key and a distinct host key, starts a
separate sshd bound only to `127.0.0.1:2222`, and persists a TLS-terminated TCP
Tailscale Funnel from public port `10000` to that listener. GitHub wraps SSH in
an OpenSSL proxy that verifies the Funnel certificate hostname, then verifies
the separately pinned SSH host key. Both sshd and the sole `authorized_keys`
entry force the restricted launcher; passwords, interactive sessions, TTYs,
forwarding, and alternate public ports remain disabled. The provisioner
resolves the Funnel name through a public resolver and performs an end-to-end
negative-envelope probe through the public relay before it reports success.

The resulting GitHub inputs have fixed root-only filesystem paths. A
machine-authenticated `gh` session may commission the two secrets directly on
stdin without reading them into an argument, environment variable, terminal,
or chat:

```bash
dd if=/etc/topomare/rockingest/deploy-ssh/github-actions-ed25519 status=none | \
  gh secret set ROCKINGEST_DEPLOY_SSH_KEY --repo batestinha/rockingest
dd if=/etc/topomare/rockingest/deploy-ssh/github-actions-known-hosts status=none | \
  gh secret set ROCKINGEST_DEPLOY_KNOWN_HOSTS --repo batestinha/rockingest
```

Set the three non-secret values from
`/etc/topomare/rockingest/deploy-ssh/github-actions-endpoint.env`. Never print
or source the private key. Re-running the provisioner preserves both key pairs,
rebuilds the derived files atomically, and revalidates the whole boundary.

## Static configuration and secrets

Create these root-only directories:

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

Build `/etc/topomare/rockingest/static.env` from
[`ops/production/.env.example`](../ops/production/.env.example). Remove all
seven `ROCKINGEST_*_IMAGE` entries and both model-price-catalog path/digest
entries, plus `ROCKINGEST_RELEASE_COMMIT`, `ROCKINGEST_RELEASE_TREE`, and
`ROCKINGEST_AUTOMATION_GIT_VOLUME`: the verified host deployer supplies those
release-bound values. Replace every remaining
example value with the exact host resource, secret path, repository, origin,
and user-agent value. Keep the file root-owned mode `0600`. It contains paths,
not plaintext secret values.

Create `/etc/topomare/rockingest/secrets` as a root-owned, non-symlink directory
with mode `0700`. Every secret path in `static.env` must name a distinct direct
child of that directory. File-backed Compose secrets retain their host
ownership and permissions, so the production Compose file intentionally does
not declare `uid`, `gid`, or `mode` fields that Compose would ignore.

Use exactly two host permission classes:

- Files read by a UID/GID 10001 application process are owned by `root:10001`
  with mode `0440`: the migrator, runtime, API, and model-proxy database URL
  files, both X25519 key files, the model-proxy control/client tokens, and the
  internal mutation token.
- Root-controller-only files are owned by `root:root` with mode `0400`: all six
  raw database passwords, the backup database URL, the OpenAI credential-import
  source, GitHub automation PAT, and the Restic repository password.

The root-only parent directory prevents host users in GID 10001 from traversing
to these files. Containers receive only their explicitly declared secret bind
mounts. Generate six pairwise-distinct URL-safe database passwords of at least
32 characters for these roles:

| Secret | Database role | Consumer |
| --- | --- | --- |
| bootstrap password | `climbing` | PostgreSQL bootstrap only |
| migrator password/URL | `climbing_migrator` | append-only migration and ACL reconciliation |
| runtime password/URL | `climbing_runtime` | ingestion, capture, and automation controllers |
| API password/URL | `climbing_api` | browser API and monitoring |
| model-proxy password/URL | `climbing_model_proxy` | credentials, reservations, and usage ledger only |
| backup password/URL | `climbing_backup` | database read and recovery receipts |

The five URL files must have these exact credential-free-host shapes, with the
matching password substituted:

```text
postgresql://climbing_migrator:PASSWORD@database:5432/climbing_guide_ingest
postgresql://climbing_runtime:PASSWORD@database:5432/climbing_guide_ingest
postgresql://climbing_api:PASSWORD@database:5432/climbing_guide_ingest
postgresql://climbing_model_proxy:PASSWORD@database:5432/climbing_guide_ingest
postgresql://climbing_backup:PASSWORD@database:5432/climbing_guide_ingest
```

Hex output is accepted as URL-safe secret material. A provisioning session can
generate the random files with `umask 077` and `openssl rand -hex 32`. Finish
the six password files with `chown root:root` and `chmod 0400`; finish the
migrator, runtime, API, and model-proxy URL files with `chown root:10001` and
`chmod 0440`; keep the backup URL `root:root` mode `0400`. Never reuse a
password or place it directly in `static.env`.

Generate the credential-encryption pair as X25519, not RSA or Ed25519:

```bash
openssl genpkey -algorithm X25519 \
  -out /etc/topomare/rockingest/secrets/model-credential-x25519.pem
openssl pkey \
  -in /etc/topomare/rockingest/secrets/model-credential-x25519.pem \
  -pubout \
  -out /etc/topomare/rockingest/secrets/model-credential-x25519.pub.pem
chown root:10001 /etc/topomare/rockingest/secrets/model-credential-x25519*.pem
chmod 0440 /etc/topomare/rockingest/secrets/model-credential-x25519*.pem
```

Only `model-budget-proxy` receives the private key. The API receives only the
public key. Also create distinct random model-proxy control, model-proxy client,
and internal-mutation tokens as `root:10001` mode `0440`. Supply the
fine-grained GitHub bot PAT as `root:root` mode `0400` only to the auto-patch
secret file; it needs only the target repository permissions required to push
an automation branch and open/update a pull request. Local merge remains
disabled.

Set `ROCKINGEST_RESTIC_REPOSITORY` exactly to
`/var/lib/rockingest/restic-repository` and
`ROCKINGEST_BACKUP_REPOSITORY_VOLUME` exactly to
`rockingest-backup-repository-v1`. The provisioning script binds that volume to
the root-owned mode `0700` host path
`/srv/topomare-data/apps/rockingest/restic-repository`; the backup container
joins only the internal database network. Supply one `root:root` mode `0400`
Restic repository-password file.

Install the OpenAI key byte-for-byte at the exact
`ROCKINGEST_OPENAI_API_KEY_FILE` path. Keep that direct child of the secret
directory root-owned, mode `0400`, single-link, and one bounded non-whitespace
line. The path is configuration; the value must never enter argv, an
environment variable, logs, chat, or a release artifact. The reviewed launcher
streams it over stdin to a process already inside the API container, and only
the X25519 envelope is persisted.

This local encrypted repository protects against application-level corruption
and supports the required restore rehearsal, but it shares the host and HDD
fault domain with evidence. It does not protect against loss of that host or
storage device. Keep the repository password and, when available, an encrypted
repository copy or storage snapshot in root-controlled offline escrow in a
separate fault domain. That off-host copy is an explicit resilience follow-up,
not a production-start prerequisite.

The production validator checks service limits, networks, exact secret
consumers, image identities, and positive/negative policy fixtures in CI. Its
checked-in example-mode invocation is:

```bash
npm run production:validate -- release \
  --env /absolute/repository/ops/production/.env.example \
  --allow-example
```

`--allow-example` is only for that documentation fixture. The forced host
deployer independently validates every real secret path/owner/mode, all six
passwords, five exact database URLs, the matching X25519 pair, signed catalog,
commit-bound automation volume, restricted networks, and local image digests
before it starts PostgreSQL. No host Node/Python service or scheduled job is
introduced.

## Fresh storage and networks

After Platform has installed the restricted-egress networks and the encrypted
HDD is mounted, run:

```bash
/usr/local/libexec/topomare-rockingest-provision-storage
```

The provisioner creates fresh shared exact named resources. The verified host
deployer separately creates `rockingest-automation-git-<source-commit>` with
exact Rockingest/release labels, so a newer automation image can never inherit
an older release's mutable Git metadata. Evidence is a bind-backed
Docker volume at `/srv/topomare-data/apps/rockingest/evidence`, owned by
UID/GID 10001 with mode `0750`. A named/default `user:0:r-x` ACL lets the
capability-restricted review controller stage immutable evidence while the
Codex child UID remains excluded. Restore scratch is bind-backed at
`/srv/topomare-data/apps/rockingest/restore-scratch`, root-owned with mode
`0710` and one named `user:999:--x` ACL. The database image build pins its
`postgres` UID/GID to 999; the traverse-only ACL lets the isolated rehearsal
server reach only its own `0700` data and socket directories, without granting
read or directory-list access to the scratch root.
It refuses an absent mount, less than 15% free space, mismatched existing bind
targets, missing provider network, or incorrectly labelled egress network.

Do not substitute a legacy volume, bind a RockDB/Platform path, or run a global
Docker prune.

## GitHub production configuration

Configure the protected `production` environment and at least these repository
values:

- Variables: `TOPOMARE_PLATFORM_CONTRACT_COMMIT`, `ROCKDB_CONTRACT_COMMIT`,
  `ROCKINGEST_DEPLOY_HOST`, `ROCKINGEST_DEPLOY_USER`,
  `ROCKINGEST_DEPLOY_PORT=10000`, and initially
  `ROCKINGEST_COMMISSIONED=false`.
- Secrets: `PROVIDER_CONTRACTS_TOKEN`, `ROCKINGEST_DEPLOY_SSH_KEY`,
  `ROCKINGEST_DEPLOY_KNOWN_HOSTS`, and `ROCKINGEST_RELEASE_STATE_TOKEN`.
- Retention variables: initialize `ROCKINGEST_ACTIVE_IMAGE_DIGESTS`,
  `ROCKINGEST_PREVIOUS_IMAGE_DIGESTS`, and
  `ROCKINGEST_INCIDENT_HELD_IMAGE_DIGESTS` as JSON arrays.

Use environment protection so an owner approves the first delivery. CI and the
release workflow check out the locked provider commits, test the application,
exercise isolated database roles, build and scan seven images, publish exact
GHCR digests, verify SPDX/SLSA attestations, create Inventory V2, and keylessly
sign the minimal bundle. The retained artifact name is bound to the source
commit and is kept for 30 days.

`ROCKINGEST_RELEASE_STATE_TOKEN` is a separate machine-held GitHub credential
that can update this repository's Actions variables. It is used only after the
host has accepted a signed release, to rotate the active/previous digest
protections and mark initial commissioning complete. Commission it by piping
from an existing OS credential store or a root-only file directly into the
protected environment secret; never paste it into chat, a shell argument, or a
repository file. The application GitHub PAT remains separately least-privileged
and must not be broadened for release-state administration.

On every delivery, the host reconstructs the signed minimal bundle in a fresh
validation directory. If that commit already has a retained release, the
retained tree must be root-owned, contain only regular files/directories with
safe permissions, have exactly the same shape, and be byte-identical to the
freshly verified bundle. The derived root-only release environment is rebuilt
from those immutable inputs and must also match byte-for-byte. Any mismatch is
tamper evidence and aborts deployment; a retained release is never silently
reused or repaired.

## First deployment and owner commissioning

The first deployment is intentionally two-pass.

1. Confirm the provider verifier passes at the two deployed locked commits.
2. Run **Release and deploy production** with `deploy=true`. Record its workflow
   run ID and exact 40-character source commit.
3. The forced host deployer verifies the artifact and all seven image
   signatures, pulls only exact digests, starts the fresh database, reasserts
   role passwords/attributes, runs all append-only migrations, reconciles ACLs,
   and starts database/proxy/API/web/gateway. Because no credential/backup/
   rehearsal exists yet, readiness remains closed and the host exits `78`.
   The workflow records this as staged commissioning, not a deployment.
4. Platform exposes only the canonical-origin commissioning paths in
   [`platform-route-gate.rockingest.json`](../ops/integration/platform-route-gate.rockingest.json)
   to the one owner holding `climbing_ingest.configure`. General review and
   Catalog paths remain denied, and `/run/topomare/rockingest-ingress-disabled`
   remains present.
5. Import the OpenAI credential without a Keycloak login or plaintext exposure:

   ```bash
   /usr/local/libexec/topomare-rockingest-container-launcher model-credential-import
   ```

   The launcher accepts no path or secret argument. It resolves the protected
   path from the signed release environment, checks exact root-only metadata,
   and streams the value on stdin to the API container's private
   `127.0.0.1:4103` listener. That route is absent from the main listener and
   all gateways. The API records
   `rockingest-production-commissioner-v1`, encrypts the write-only value, and
   asks the proxy to validate it upstream before making it active. An invalid
   replacement cannot displace a working credential. The existing browser
   route remains separately protected by Platform's owner-only
   `climbing_ingest.configure` grant.
6. Initialize the empty Rockingest Restic repository once, then capture and
   rehearse the first recovery set:

   ```bash
   /usr/local/libexec/topomare-rockingest-container-launcher restic-init
   /usr/local/libexec/topomare-rockingest-container-launcher backup
   /usr/local/libexec/topomare-rockingest-container-launcher restore-rehearsal
   curl --fail --silent --show-error http://127.0.0.1:3351/ready
   ```

   Backup/rehearsal exit `75` when the shared heavy-work lease is busy or host
   pressure is too high; retry later. Do not bypass the load-below-6 or
   1.5-GiB-available-memory gates. Signed deployment handles that exact
   transient pre-deployment-backup result by idling for 15 seconds and retrying
   within a bounded five-minute window; it does not retry other failure codes.
7. Run **Complete production commissioning** with the original workflow run ID
   and commit. This workflow downloads that run's retained artifact, proves the
   standalone inventory equals the inventory inside the envelope, and
   redelivers the identical bytes. The host re-verifies the signature and
   signer, compares the release tree and derived environment byte-for-byte with
   the already retained commit, and rejects any drift. A new build is not
   permitted as a substitute.
8. After image staging, the host idles and retries a pressure- or lease-paused
   pre-deployment backup for at most five minutes. It never relaxes the backup
   safety gates, and every non-retryable backup failure still stops immediately.
   The host then starts all automation profiles, holds ten minutes of continuous
   readiness with no unexpected restart, inserts a digest-bound deployment
   receipt, makes the release current, removes the commissioning/ingress
   markers, and runs scoped cleanup. Only then does the workflow set the active
   and previous GHCR protection arrays and `ROCKINGEST_COMMISSIONED=true`.
9. Enable host startup and container-only schedules:

   ```bash
   systemctl enable --now topomare-rockingest.service
   systemctl enable --now \
     topomare-rockingest-backup.timer \
     topomare-rockingest-restore-rehearsal.timer
   ```

10. Run positive and negative canonical Host/Origin/cookie/CSRF, bearer
    rejection, configuration grant, submission grant, same-human Final Stamp,
    and strict RockDB proposal checks before allowing ordinary users onto the
    general route.

Never set `ROCKINGEST_COMMISSIONED=true` by hand to bypass the second pass.

## Normal releases

After commissioning, a successful `main` release deploys automatically. The
host always:

1. verifies bundle/inventory/image signatures and locked provider receipts;
2. takes a complete recovery set before any migration;
3. starts PostgreSQL and reasserts all dedicated roles, including upgrades from
   volumes created before the API/proxy roles existed;
4. applies only forward, append-only migrations and reconciles ACLs;
5. runs a previous-API compatibility container against the post-migration
   schema;
6. starts the new core and automation services;
7. requires ten uninterrupted minutes of readiness, healthy containers, and
   unchanged restart counts;
8. stages current/previous release pointers while general ingress remains
   closed, commits the deployment receipt and parser promotion together, then
   removes the ingress-disable marker as the final activation switch.

The signed price catalog is effective-dated and release-bound. Refresh and
review it before `validUntil`; a stale catalog blocks new model reservations and
there is no model fallback. The host verifies its digest before normalizing only
its metadata to `root:10001` mode `0440`, because the file-backed Compose config
retains host ownership and must remain readable by the non-root proxy.

Inspect a running release using only the reviewed host container boundary:

```bash
docker compose \
  --env-file /etc/topomare/rockingest/production.env \
  --file /opt/topomare/rockingest/current/ops/production/compose.yaml \
  --profile codex-review --profile auto-patch ps
curl --fail http://127.0.0.1:3351/live
curl --fail http://127.0.0.1:3351/ready
curl --fail http://127.0.0.1:3351/metrics
```

## Backup and recovery

The daily timer runs at 02:15 Europe/Lisbon. A recovery set holds one exported
repeatable-read PostgreSQL snapshot, a custom dump, the exact database-referenced
evidence files, and a path/hash manifest. Immutable additions may continue;
deletion is database-blocked while the set is capturing. Restic encrypts and
uploads directly to the scoped repository, retains sets for 30 days, and prunes
only that repository. Backup and rehearsal units retry a transient failure after
15 minutes, with at most four starts in six hours; investigate the recorded
heavy-job attempt instead of bypassing the pressure or lease gate.

The monthly isolated rehearsal runs on day 1 at 03:30 Europe/Lisbon. It restores
into the HDD scratch volume and a temporary PostgreSQL cluster, then validates
database invariants, dedicated ACLs, the exact 26-file migration ledger,
evidence hashes, sealed proposals, and submission receipts before inserting an
append-only rehearsal receipt. Scratch data is removed after the receipt.

For disaster recovery, stop ingress and all writers, preserve the failed
database/evidence volumes, select a completed recovery-set ID and Restic
snapshot from the append-only receipts, and restore into newly provisioned
isolated volumes. Verify the same SQL/hash/ledger checks before changing any
production pointer. Never restore over an active volume and never combine a
database epoch with evidence from another epoch.

## Monitoring and incident response

Only loopback endpoints are published: gateway `127.0.0.1:3350` and monitoring
`127.0.0.1:3351`. Platform scrapes `/metrics` and checks `/ready`.
Readiness fails closed for control-plane/database error, invalid credential or
proxy, budget exhaustion, backup older than 36 hours, any failed backup in 24
hours, restore rehearsal older than 35 days, model usage mismatch in 24 hours,
or evidence storage at 85%.

Alerts also cover restart loops, OOM events, stuck automation, pressure pauses,
and the 75% storage warning. Investigate the corresponding append-only audit,
heavy-attempt, budget, backup, restore, or deployment receipt. Do not disable a
gate to clear an alert.

The model proxy enforces €20 per Europe/Lisbon calendar day and €200 per
calendar month. Each request reserves conservative worst-case uncached input
plus maximum output under locked daily/monthly ledgers; returned usage settles
the reservation, while missing terminal usage consumes it all. Runtime and
candidate review are fixed to `gpt-5.6-luna` with 8,000 output tokens; patch
synthesis is fixed to `gpt-5.6-sol` with 16,000. Only the proxy has model egress
or the decrypting private key.

## Rollback and cleanup

On a failed upgrade gate, the deployer restores the prior release/environment
symlinks and restarts its exact images. It never reverses an applied migration.
On a failed first deployment it keeps ingress closed, stops the new services,
and preserves the fresh volumes for diagnosis.

Create `/etc/topomare/rockingest/incident-holds/COMMIT` before cleanup when a
specific release must remain local, and put its exact digests in
`ROCKINGEST_INCIDENT_HELD_IMAGE_DIGESTS` before GHCR retention runs. Preview
host cleanup with:

```bash
/usr/local/libexec/topomare-rockingest-cleanup
```

`--apply` removes only scoped abandoned incoming/staging data, eligible retired
release/environment trees, unreferenced exact Rockingest image digests, and
exited Rockingest migration/runtime-access/backup containers. Active and
commissioning releases are never candidates. The previous successful release
is retained until at least seven days after its explicit retirement marker.
The weekly GHCR workflow removes only exact seven-package release versions
older than 30 days while always protecting active, previous, incident-held, and
the newest two fallback versions.

For a workspace-only cleanup preview, use
[`scripts/cleanup-workspace-caches.sh`](../scripts/cleanup-workspace-caches.sh).
It is limited to generated `node_modules`, `dist`, `tsbuildinfo`, and Python
`__pycache__` paths. No Rockingest cleanup path performs a global Docker,
volume, Git, home-directory, or filesystem prune.
