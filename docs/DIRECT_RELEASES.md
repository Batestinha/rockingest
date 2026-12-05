# Direct Rockingest releases

The old local release authority is retired. Release an exact, clean `main`
commit from a source checkout on `strongsidecar`:

```sh
sudo python3 ops/direct-release/deploy.py plan --source "$PWD" --role api
sudo python3 ops/direct-release/deploy.py deploy --source "$PWD" --role api
```

Specify only the roles changed by the work: `database`, `api`, `web`,
`gateway`, `ingestion`, `web-capture`, or `automation`. On a commissioned engine
host, use `--reuse engine=IMAGE` for a qualified engine code image built from the
exact main commit with `ops/engine/Dockerfile.code` and unchanged dependency inputs.
The engine Compose overlay remains active for validation and health checks. A migration or database
access change usually needs `--role api --migrate`; the API image contains the
SQL and migration runner. `--migrate` saves a verified PostgreSQL dump on the
encrypted data volume, runs pending migrations, and reconciles runtime access.
Those steps have per-commit markers
so a retry does not redo a completed step.

Native engine schema upgrades use a separate database, `rockingest_engine_v1`.
Pass `--engine-schema-receipt PATH` for such a release. The root-owned receipt
must bind the exact commit/image, schema versions, retained private backup,
and successful isolated restore/migration with preserved ledger counts
(`rockingest.engine-schema-qualification.v1`). A backup of only the tables
changed by a migration is appropriate when every other change is additive.
An upgrade records a barrier before starting the engine; an activation failure
keeps the candidate configuration so the same release can resume. Restoring
older code requires preserving subsequent history and restoring the affected
native schema from its backup. The legacy `--migrate` flag does not substitute
for this receipt.

For additive maintenance SQL that is compatible with the running application,
`sudo python3 ops/direct-release/deploy.py migrate --source "$PWD"` stages the
exact clean `main` checkpoint and saves the same verified database backup. It
runs the installed bounded migration service with that checkpoint's migration
directory mounted read only. It does not change the active release, images or
environment, restart application services, or reconcile general runtime grants.
Maintenance migrations must therefore grant their own narrowly scoped access.
They share the release lease with running heavy jobs; the migration ledger
independently serializes SQL. Image builds and activation still take the
exclusive release lock.
Use a normal `deploy --migrate` when application behavior or runtime access must
change together with the schema.

Each role is tagged `rockingest-direct/ROLE:COMMIT`. The command checks for an
existing image before building and keeps completed images after any later
failure. `--builder NAME` selects a disposable task builder and loads its completed
images into the local store; the default remains Docker's built-in builder. Run
host builds through `topomare-guarded-build` with expected storage growth and
remove only the task builder after retaining its completed images. Other roles retain their current image references. Use
`--reuse ROLE=IMAGE` to select an already built image without rebuilding it.
The source bundle and release directory are also stored by commit. A failed
activation restores the previous environment and running images. The command
never discards the completed build.

On the commissioned engine graph, a long inference drain can leave the unchanged
API container unhealthy until its next scheduled health check, even after the
engine has recovered. If reload fails, the deployer first verifies all eight
services are running the intended images and Compose configuration. It observes
those same containers for at most 180 seconds, checking metadata every 30 seconds,
then retries reload once after health recovers. It does not restart containers
to refresh health or shorten paid-call drains. Missing, stopped, replaced or
mismatched containers and persistent health failures retain the existing
rollback behavior. Rollback uses the same bounded recovery check.

The direct release environment is
`/etc/topomare/rockingest/direct-releases/current.env`. The production service
uses `/opt/topomare/rockingest/direct-current` and that environment, so other
applications' coordinated release sets cannot move its source or image links.
The persistent database, evidence, secrets, and backup repository stay in
their existing locations. The script uses one host lock and deploys only after
the selected builds are available. The former seven-image verification,
publication, and signed release-set steps are not part of this path.

After a release, check the API and web container status and the relevant app
workflow. If a feature fails, fix the code in a new commit and invoke the
command again with only the affected roles. Existing role builds are reused.

## Unattended workspace release

Promote the approved-delivery contracts together: Platform migration 075 and
its browser/private verification routes, RockDB migrations 025–026 and approved-source
intake/curation, then Rockingest migrations 054–057 with restricted role grants and
the new API, web, ingestion, capture and automation roles. Migration profiles for
earlier Hub/Gallery releases remain unchanged. Reuse every completed image.

Before live promotion, complete a fresh backup and isolated restore using the
shared `ops/backup/evidence-reference-paths.sql` consumer. It is compatible with
the pre-054 database and excludes deleted bytes only with native purge evidence.
Missing unreceipted files must fail qualification. Retain original human approvals
while qualifying the Baía do Mexilhoeiro and Cabo da Roca sources.

The recovery verifier accepts exact supported migration prefixes through 091.
Migrations 073–074 retain PDF processing checkpoints and immutable review units.
Deploy their backup reference/restore checks in the database recovery image
together with the API, web, ingestion and automation changes. Apply the host's
1536 MiB PDF/preparation and 768 MiB evidence reservations only after the
phased worker is active and the retained preparation/assembly corpus passes.
Migration 062 adds versioned task policies and immutable, independently attributed
task assessments. Releases containing it update the database recovery image as
well as the API, web, ingestion and automation roles.
For databases at 045 or later it requires the receipt-bound purge triggers that
replaced the earlier artifact triggers. At 047 it checks retained topo approvals;
at 053 it checks native review receipts; at 054 it checks immutable human fact
decisions, worker authority, original citations and sealed delivery bindings.
Migration 055 removes the legacy single-model constraint from new topo passes
without changing any existing model assignment or retained receipt.
Migration 056 preserves historical deployment receipts while allowing the
privileged host consumer to acknowledge a verified native parser release and
its exact rollback. Application roles cannot manufacture that acknowledgement;
the original deployment and promotion evidence remain immutable after rollback.
Migration 057 lets two agreeing native passes retain visible labels from an
exact captured web asset when those labels cannot be linked to the page's route
rows. The observation creates no route fact and carries no approval authority.

### Durable workflow cutover

Subsequent repairs preserve the original workflow and its acceptance clock.
Migrations 090–091 prevent duplicate native inserts from registering orphan
tasks and retain measured admission intervals across rolling host snapshots.
Historical duplicates finish only through a fenced claim bound to matching
committed native evidence. Attempts retain the host request ID when supplied;
an interruption can then be traced to its executor and pressure receipts.
Deploy the matching Platform scheduler fix before this app repair, preserving
resource limits. No new cutover or human approval is needed for technical recovery.

Deploy the schema, restricted access policy and changed worker/API/UI images
together after the full native qualification suite passes. Include the database
recovery image because its supported migration and restore checks changed.
Before attempting the runtime-coupled migration, the deployer records a durable
recovery barrier. A partial migration or activation failure retains the new
release configuration. Resume that exact release with `--migrate`; reverting to
older workers requires restoring the retained pre-migration database backup.
The first workflow migration requires `deploy --migrate`; migration-only
maintenance and activation without migration are rejected for that transition.
Keep the configured memory reservations, host reserve and other applications'
scheduler participation throughout qualification.

Retained sources are reprocessed with `apps/api/dist/run-workflow-cutover.js`
inside the API container. Supply a private manifest containing `cutoverId` (a
stable UUID), `captureIds` (original root PDF capture UUIDs) and `webSourceIds`
(original website UUIDs). `plan /path/to/manifest.json` verifies exact retained
bytes and reports the proposed fresh runs. `execute /path/to/manifest.json`
requires global automation to be paused. Use the same manifest to recover an
uncertain acknowledgement; identifiers are deterministic and replay does not
create duplicate work.

Execution supersedes previous active workflows, fences their workers and starts
fresh runs from the same immutable originals and website settings. It preserves
credentials, evidence, approvals, original acceptance timestamps and historical
metrics. Do not wipe source data for this cutover. Record deployment/outage
intervals, resume automation, and collect the fresh run's real/active durations,
durable processing rates and classified interruptions separately from the
retained historical measurements. Only actual pauses and downtime are excluded
from active duration.

Commission one distinct approved-delivery transport secret privately into the
Rockingest API and RockDB API secret files. Rockingest consumes its root:62005
0440 file; RockDB consumes its UID 62006 0400 file. It carries only sealed
payloads and cannot issue human approval or IAM grants. Keep the private HTTPS
source-proof provider and source-copy credentials distinct. RockDB also uses its
existing service OIDC identity to verify each exact Platform authorization.

Provision the root-only encrypted `agent-connections` credential directory and
the private broker socket volume, and reconcile the provider egress policy before
starting provider-neutral workers. Existing model assignments and commissioned
OpenAI subscription remain the migration defaults. Other connections require
their own account/API credential and native canary; installation of a CLI alone
does not commission an account. Optional `compose.local-model.yaml` connects only
an independently commissioned `rockingest-local-model:8000` service on its
restricted internal network; it does not install a model server.

Install the parser-promotion service/timer only after isolated promotion and
rollback drills. Its fixed installed consumer checks protected evidence and
fresh backup/restore receipts before invoking the direct deployer. Application
containers never receive the Docker socket or a host source checkout.
Each promotion receipt records the exact prior source tree and native image
identities. The same consumer prioritizes durable technical rollback requests,
restores those completed images without rebuilding, and records a separate
rollback receipt. It refuses to undo a later source release and leaves original
promotion, source and human-approval evidence intact. Rollback remains available
when the backup freshness gate blocks a new promotion.

The promoter uses a private build directory and disposable builder, reuses the
installed ingestion/automation dependencies, and declares 24 GiB expected growth
to the host build guard. Its resource receipt records cleanup on failure too.
A candidate whose base has changed is retained and replaced by one durable
resynthesis job. A successful native receipt automatically starts a new extraction
for the affected source cycles; no legacy deployment receipt or manual retry is
required. Queued rollbacks prevent that restart.
Promotion and rollback also pass the expected current commit to the deployer,
which checks it under the exclusive release lock. Waiting for capacity cannot
allow a repair to overwrite an intervening release; resuming its own activation
remains idempotent.
An independent parser regression rejection preserves the failed candidate and
queues one fresh native repair with bounded verifier feedback, bound to the
same parser base and fixture digest. Infrastructure failures retry verification
without asking the model to change an otherwise unverified candidate.

Migration 089 follows superseded workflows through their recorded replacements.
An unfinished child still blocks its parent until its replacement completes;
superseded history is never rewritten as successful. Re-extraction retains
accepted child links before sealing discovery, and cancellation and progress
follow current children. Completed earlier monitoring observations remain bound
to their original evidence. Deploy the API, automation and database recovery
images with `--migrate`; ingestion dependencies and worker code are unchanged.

The 2026-10-01 isolated checks passed native fact decisions/version carry/removal,
correction queues, provider receipts and budget gates, Platform real-session/CSRF
and after-logout authority, RockDB immutable intake, fresh schemas, restricted
role adoption, evidence references, worker tests and desktop/mobile UI flows.
The changed Rockingest database, API, web, ingestion, capture and automation
images, Platform API/operator images, and RockDB API/web/operator images built
from their native Dockerfiles. The production Rockingest web image passed the
browser flows. PostgreSQL 16.15 applied all 55 migrations through the restricted
migrator; the rebuilt API reconciled its grants. Twelve native staged role
checks include migrations 054–055 and prohibit worker approval, sealed-delivery
creation and assignment changes. The recovery helper is included in the exact
routine allowlist. Platform's dedicated roles also passed native delivery
insertion/revocation and protected-mutation checks when created after 075.
RockDB's production operator applied and verified all 26 immutable migrations.
The automation image passed imports, bundled source identity, offline model
inputs and all three pinned official CLI version checks; ingestion and capture
passed their native import/model/render checks.

The fresh live recovery set `ee9edba3-bf9b-4b13-99c8-16f130a7b773` retained 974
evidence references with no missing or unsafe paths. Native pinned-SSH isolated
restore receipt `855b959a-67f0-4bbf-9dfd-cd65bc7efeba` completed successfully on
2026-10-01, verifying evidence hashes, ledger/ACL state and sealed receipts.
Platform 075 and RockDB 025–026 are live with their native guarded activation
probes passed. The distinct approved-delivery transport is commissioned.

Codex 0.159.3 passed the actual strongsidecar credential-isolation check and the
commissioned GPT-6 Luna vision/schema canary. GPT-6.1 Sol was rejected as
unsupported by this account and is not assigned. GPT-6 Luna source regressions,
the full independent parser promotion/rollback drill and Rockingest activation
remain release gates. These partial receipts do not establish full extraction
quality or completion of the live Rockingest release.

## Native routing migration 063

For this migration the release command first asks the running API/broker for the
v2 router's public selection previews. It retains a sanitized snapshot beside the
release receipt and mounts it read-only into the migration container. The SQL
checks settings revision and account scope before pinning the seven task entries.
The snapshot includes no credentials, emails or provider session documents.

Once 063 commits, v2 workers cannot read the new configuration. If a later
activation step fails, the deployer retains the new release environment and the
`native-migration.done` marker. Resume that exact release to finish activation;
completed images are reused. A rollback to v2 requires its retained database
backup, not merely restarting the previous image.

## Account admission and truthful heavy-work outcomes (066–067)

Deploy Platform's compatible workload reader and host tools first, then add the
reviewed `rockingest-connection-check` profile job. It runs one 180-second canary
in the background heavy lane with a 1536 MiB reservation. The private broker no
longer polls or executes tests by itself. Every native call, including overrides
and catalog refresh, shares the account lock. Terminal authentication failures
remain blocked until a credential revision or explicit connection retest;
transient failures wait 15, 30, then 60 minutes, honoring longer provider delays.

Deploy changed `api`, `automation`, and `database` roles with `--migrate` for 066
and 067. Database changes extend the retained recovery verifier. The fixture
preflight checks source-bound structured expectations before starting a repair.
It retains the oldest unstarted repair intent, records superseded duplicates,
and requests one fresh structured review per changed evidence set. Human
approvals, source files, successful model passes, and old attempt receipts stay
intact. Failed repairs require changed evidence or an explicit technical retry;
time alone cannot start the same repair again.

The v5 probe reports queued, active and blocked counts with oldest timestamps
and safe reason codes. Worker result v1 distinguishes completion, progress,
deferral, idleness and failure. Exit zero alone is only a legacy success signal;
a failed process always overrides its claimed result. After activation, observe
at least 30 minutes for repeated canaries, empty repair launches and misleading
completion entries. If credentials need human sign-in, leave source jobs intact
and report that blocker rather than resetting processing.

Migration 068 makes SQL admission recognize the same historical successful
canaries as the native router, without rewriting their evidence. This prevents
legacy checks from repeatedly advertising idle connection work. The deployer
mounts the exact staged migration directory, so a SQL-only correction can reuse
compatible API and automation images; update the database role when its recovery
verifier's supported migration ceiling changes.

Migrations 069–071 index latest-job and per-page evidence lookups and remove
redundant completeness checks from the readiness probe. Boolean prerequisites
check receipt presence before hashing and stop at the first incomplete page;
daily recovery checks evidence only for old failed jobs. Fully reviewed documents
still validate every current page hash. The full completion report and receipt
digest remain unchanged.
The probe shares each run's prerequisite result across candidate and targeted
repair jobs so the same source evidence is validated once per query.

Migration 072 records fair dispatch order for preparation and extraction.
Deploy the compatible Platform v6 workload reader and fairness module, then
Rockingest's API, database, ingestion, capture and automation roles with
`--migrate`. Apply Platform's reviewed `transition-rockingest-stages-profile`
transition to add preparation, web extraction and evidence jobs while preserving
the installed profile's unrelated values. Keep the soak paused until the
[full-stack qualification](STACK_QUALIFICATION.md) receipt passes. The new stage
jobs use 120-second quanta; file preparation/extraction reserve 2048 MiB and web
extraction 768 MiB. Whole-container peak receipts, including child processes,
must guide subsequent tuning. These are bounded starting budgets, not a claim
that every real source fits them.

The live queue excludes superseded capture-preparation attempts and missing-fixture
gaps whose bound evidence belongs entirely to ended cycles. Capture preparation
rechecks the current attempt and capture state when selecting and claiming work.
Historical attempts and evidence remain unchanged; active-cycle work and holds
remain visible.

Large-source byte verification uses input-bound SHA-256 block checkpoints before
parsing. It retains the 3 MiB/s evidence budget, saves at most every 32 MiB and
at the allocation boundary, and resumes only for the exact file identity and
ingestion run. Each offset is an atomic workflow progress receipt; partial
verification never admits pages. The final hash must match the immutable source.
The runtime images qualify the OpenSSL 3 block-state ABI against hashlib, including
resumption; the worker tests also cover bit-counter rollover beyond 512 MiB.

For application-only automation/database/ingestion changes, a retained runtime may be
supplied as `--runtime-base ROLE=IMAGE` alongside `--role ROLE`, `--builder NAME`
and a root-owned mode-0700 `--scratch-root`. The controller verifies the image's
source revision and unchanged original Dockerfile, locks and dependency
manifests (only npm scripts may differ). It exports the exact image ID into a
temporary OCI context and removes that export on success or failure. The code
layer builds offline, preserves all runtime dependencies, and updates the
Python wheel's code and RECORD without adding a package installer. A changed
dependency input requires the full build. Run the entire command through the
host storage guard with enough growth for the OCI export and builder layers.

### Native client updates

The engine and automation images take their official package versions and hashes
from `ops/native-clients/pins.json`. On 2026-12-05 the source pins moved to
Codex CLI 0.174.0, Claude Code 2.1.337, Gemini CLI 0.72.0 and, in the engine,
Grok 1.0.104. The build checks the official tarballs, installed Linux binaries
and declared commands. The final image runs the version checks as its
unprivileged user with networking disabled.

A release also needs an isolation check in each carrying role and a successful
image-reading and structured-output test for every assigned model. Keep the
previous immutable image and the release record available for rollback. The
October results above describe the client version used at that time.
