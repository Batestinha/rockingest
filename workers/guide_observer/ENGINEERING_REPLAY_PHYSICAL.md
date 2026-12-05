# Ordinary pre-reader physical custody

This trusted operator lives **outside** the reader candidate surface. It is a
host operation, not a provider task, importer feature, or checker result. It
cannot create a genuine original intake, change rules, score an output, or
promote a branch. Source and independent reference authorities are separate.
Use the ordinary HTTP admission and collector described in
[ENGINEERING_FULL_REPLAY.md](ENGINEERING_FULL_REPLAY.md).

## Fresh parent per original

The existing private cold-stack recipe (15 exact roles, private internal
Docker bridge, isolated PostgreSQL 17, stock archive, navigation, geography,
owner, Catalog, Platform, media, Drawpile and native clients; separately
started engine) is a useful starting point, but **old W/G2/Baía post-reader
states and the prior Baía upload do not qualify**. Provision a new named
private cold stack using the independently approved image/config/seed inputs.
The stock Baía cold recipe's `setup/seed` initially sets `paused=false`; set
the normal private settings to paused **before admission**, and do not start
any foreground worker, verifier, observer, model dispatcher, or native
publication job. The engine HTTP intake must run normally. Do not mount
checker artifacts or references on any role.

Use the exact enrolled originals, not a subset archive:
- Baía PDF e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c
- Full Espinhaço capture 9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b
- Ravina capture 8a5c6413f746854923b38e0b9b876032680c7711c1fda2729f2a692a3abc81ca

Use the actual normal typed private upload actor and private owner read
capability in `engineering_replay_admission.py capture-upload`; persist the
returned descriptor and zero census. The snapshot operator does not infer
a user or re-upload. For stock cold QA the DBs are named `engine` and
`climbing` in one isolated PG cluster; both are physically restored together
to preserve their common pre-reader epoch. The producer/receiver wrappers
name that same actual physical generation; they are not two independent
mutable copies taken while a running PG changes between them.

Review and pin a new own roster JSON:
- `stage`: root-owned 0700 direct child of
  `/srv/topomare-hot/staging/rk-engineering-replay-*`.
- `roles`: role-name map `{id: full container ID, image: sha256: local image
  ID}` for exact 15 role names in `ROLES`.
- `networkId`: full private Docker network ID, internal bridge and exact
  stage task label, no extra peers/other networks.
- `roots`: disjoint relative names covering **every** private mount source,
  grouped `database` (single PG backing root), `storage` (engine evidence,
  archive/media and all remaining state), `configuration` (private service
  settings and immutable launch helpers). External read-only mounts only if
  previously independently pinned and explicitly declared in
  `externalReadonly` (absolute literal file path -> `{sha256,bytes}`).
  Unversioned directories (including the legacy live geography volume) are
  refused. Independently materialize the necessary exact frozen released
  graph files in the private stage; do not recursively copy a live data root.
- `pgData`: relative actual PGDATA (e.g. `pgdata/pgdata` for the PG17
  nested layout), inside database root. `pgControlUtility`:
  `private-stock-pg-image` (same pinned PG image, one bounded no-network
  read-only pg_controldata diagnostic) or the installed
  `/usr/lib/postgresql/17/bin/pg_controldata` plus its exact
  `pgControlUtilitySha256`.
- `candidateCodeRoot`: relative exact trusted runtime materialization bound read-only at
  engine `/candidate`, never copied with checkpoint or exposed with
  references.
- `originalBlob`: relative engine evidence original file under storage,
  matching the exact uploaded original digest.
- `pressureGuardSha256`: exact parent-reviewed installed private guard at
  `/srv/topomare-hot/staging/esp-stations.W4mW9x3W/native/guard.py`.

An example is intentionally not populated with invented IDs. The actual
parent must derive roster fields from its exact cold launcher/actual
inspections. All roles must be running but the reader disabled and
settled (paused application setting); do not use Docker-pause as a substitute
for clean PG shutdown. Immutable external navigation/archive input bytes must
also be independently pinned by the stock private preflight; this helper
does not read large external datasets.

Under the sole active heavy lane and exact process/pressure guard:

    python -B engineering_replay_physical.py checkpoint --root "$A" \
       --roster "$R" --roster-sha "$R_SHA" --zero-census "$ZERO"

It rechecks exact container image/config, mount sources/options, complete
private network and global cold DB state. A source already read (even one
derived fact, page, section, assembly, inventory, or receipt), another source
or non-ready intake is refused. It stops only the exact enrolled peers, in
reverse dependency role order, verifies a fresh read-only census after all
non-PG roles stopped, and stops PG last. A PG clean shutdown and system
identifier are independently read from its actual control file before
snapshot. It seals exact tree paths, ownership, mode, sizes and SHA-256
including actual original, then performs a regular physical sparse/reflink
copy and verifies both trees. No shared mutable mount, hardlinks, symlinks,
files crossing private filesystem, or database tablespace are supported.
Maximum 24,000 entries and 3 GiB logical files in the owned state; use the
ordinary pressure/host capacity watchers (no repeat on guard failure).
No work is admitted after a failed pressure gate. An interrupted snapshot
keeps the durable intent and per-role stop receipts; it is **not** an
admission and requires manual independent closure.

The returned producer, receiver, and storage wrapper paths are passed as
the corresponding manifest arguments to `engineering_replay_admission.py
checkpoint`, along with the original zero census. All raw material is
retained only in root-owned, private independent artifact root `$A`.
Physical tree storage remains outside candidate mounts. This is an
actual pre-reader admission only if the operator generates all three
wrappers successfully and independent collector validates them.

## One fork at a time

Use the collector's six-case prepare plan. Materialize only one case:

    python -B engineering_replay_physical.py restore --root "$A" \
       --plan "$PLAN" --plan-sha "$PLAN_SHA" --case-id "$CASE_ID" \
       --stage "$NEW" --zero-census "$ZERO" \
       --parent-roster "$R" --parent-roster-sha "$R_SHA"

The actual parent snapshot manifest and three wrappers are revalidated
against the exact case, before bytes are copied into a new vacant stage.
The saved `physical-active.json` intent is single-use; a failed copy cannot
be replaced by another case. No code or reference is copied. Materialize
the pinned reader tree using the independent runtime archive (see below);
launch the ordinary stock app roles against the restored mounts and a new
strictly private network, using the captured private stock create config:

    python -B engineering_replay_physical.py launch-fork --root "$A" \
      --parent-roster "$R" --parent-roster-sha "$R_SHA" --active-sha "$ACTIVE_SHA"

This creates an internal bridge and the 15 actual exact image roles by normal
local Docker create/start. No remote daemon/pulls/build, no unknown mount,
no published port, no changed cgroup, no unscoped privileges. Only stage bind
source, network and exact task label are remapped; original environment,
commands and options are retained in a root-only private config descriptor,
never passed to the reader model. It records every resource ID before next
start; ambiguous launch remains held. Own stock auxiliary API processes
(for example existing archive TLS and engine HTTP readback launchers) still
need ordinary setup/health checks, not DB seed. **Do not call seed, databases, migrate, bootstrap,
or intake again on this restored PG**. Never reuse the old live network or mutable roots. Fresh source-free
parent provisioning, auxiliary readiness and full ordinary all-section
source-worker readback remain integration seams. There is no preinstalled six-fork stack to
pretend they work against yet.

Before releasing the ordinary worker, use:

    python -B engineering_replay_physical.py verify-fork --root "$A" \
       --roster "$NEW_ROSTER" --roster-sha "$NEW_ROSTER_SHA" \
       --parent-roster "$R" --parent-roster-sha "$R_SHA"

It requires 15 actual distinct processes (no parent CIDs), exact images,
runtime shape, internal network, normalized per-role bind mapping, same
PG system identifier, actual paused zero source/owner census and original,
and exact verified candidate runtime archive from the pinned commit and tree at its read-only mount. It returns
the gate's actual pre-reader fork descriptor. It does **not** assert any
later source processing or qualification. Then the separately scoped
ordinary runner may unpause its own source, process all enrolled sections
and use the normal authenticated owner/evidence HTTP, full source ledger,
receipts and independently owned checks. No captured output may stand in
for this run. If ordinary run/settlement fails, retain exact reason, do not
forge a gate result.

After independent result retention (or an independently sealed held-run
case), `retire --root "$A" --roster "$NEW_ROSTER" --roster-sha ... --active-sha
... --result "$CASE_RESULT" --result-sha ...` stops only exact verified
fork processes, records closure, and frees the serial active slot. Retain
the stage until independent custody/score has accepted all required
descriptors. Parent may then remove that exact owned stage and network
and any exited non-auto-removed role IDs from the closure by the usual
resource policy. It is never safe to drop the parent checkpoint while
either planned run is missing.

Local test:
```
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=workers/guide_observer:workers/guide_observer/tests \
python -m unittest test_engineering_replay_physical test_engineering_full_replay
```
These use real small file copies, content mutation, hashes, locking and
mocked Docker/SQL responders with actual query generation. They prove no
real host processes or three-source replay; real cold provisioning,
checkpoint, independent fresh restore, ordinary complete read, and
independent source scoring must be run under separate parent authority.

## Executable cold parent and stock ordinary run (new integration)

The prior sections' manual cold/auxiliary seams are now implemented by
`engineering_replay_cold.py` and `engineering_replay_run.py`; initial
host qualification is still outstanding. All host operator entrypoints
take the installed heavy-work lock themselves (do not wrap a second
non-reentrant flock). Use the board and exact lane, priority guard,
`ionice -c3 nice -n14`, and no competing host work. Cold tasks are
single-use; each source parent must be fully checkpointed and retired
before the next starts. An active case persists across commands.
No production source or owner data is used.

### Prepare immutable parent input JSON (per original)

An independent operator transfers/pins a new private source-only spec
with these keys (no credentials in JSON):
- `stage`: fresh direct root-owned private namespace described above;
  `originalSha256`, `original` file descriptor `{path,bytes,sha256}`
  for the actual full exact original; `actor` is the real existing
  approved isolated fixture actor (the stock private setup's actor,
  not a claimed historic production uploader).
- `repo`, `commit`, `tree`: independent bare/real repo read location
  and exact qualified baseline Git object. `assembler` plus
  `compilerReceipt` file descriptors, with an independently generated
  compiler receipt identifying that exact commit/tree/assembler SHA.
  Actual SDK/lock/source equality must be proved by the same normal
  compiled runtime release procedure; do not merely write a JSON
  receipt around arbitrary bundle bytes. Each fork gets its own
  actual compiled baseline/candidate input (reuse only after exact
  input-tree proof, as in prior stock compiled release).
- `releasePin`: independently verified stock private role/image/SDK
  and schema pin JSON, including producer commit/tree, owner and
  engine image IDs/schema, app roles, exact baseSpecsSha256 and
  seedHashesSha256. The old R5 recipe is allowed to consume these
  new independently verified component pins; it never consumes
  earlier source records. The legacy private seed files contain
  schemas and selected platform/navigation config only; source and
  owner zero census is independently enforced. If using the newly
  deployed 2.15.3 app version, independently supply stock migration
  421-compatible **empty** private schema seeds or run the normal
  migration on the new isolated empty private DB; do not use a live
  producer/owner/application database dump.
- `stockTemplate`: exact retained
  `baia-current-cold-native-r5/stack-fresh-corrected.py` (corrected
  canonical private HTTPS Platform origin), SHA
  printed by the code constant STOCK_TEMPLATE_SHA. `credentialTemplate`:
  exact `baia-current-cold-v2/private_credentials.py` SHA
  CREDENTIAL_TEMPLATE_SHA. Both are stock actual private fixture
  recipes; patch points are exact and checked once. The trusted
  fixture's old `KIT` directory is
  `/srv/topomare-hot/staging/rk-baia-l8rxta9w-kit`; retain its exact
  known specs, approved private service config and schema-only seeds.
- `diagFiles`: explicit relative `diag/... -> descriptor` emitted from
  the sealed stock private tooling (archive-tls.mjs,
  credential-recovery-r2/private-catalog-launch.mjs,
  private-platform-launch.mjs, private-public-viewer.mjs,
  render-bootstrap.mjs, check-service.mjs, app-projection.mjs
  and their actual local imported helper files). No reference or
  source-answer directory. Copy only these reviewed bounded files.
- `frozenStockFiles`: explicit relative
  `frozen-stock/platform/... -> descriptor`, and
  `frozen-stock/cabo-authoring.mjs` replacing the original two
  old stock read-only mount roots. `legacyFiles`: exact named
  stock source descriptors for consumed legacy read-only launchers,
  platform-server.js, system-handler.js, cabo-provision-drawing.mjs,
  old geometry modules and other actual private fixture inputs;
  validate their pins explicitly, never scan unrelated data roots.
- `pressureGuardSha256`: existing independently pinned private stock
  guard. `geography`: `{releaseId,manifestSha256,manifest,sourceBounds,shards}`.
  The manifest descriptor must be **canonical manifest-only bytes**
  whose SHA is the actual published CDN/owner manifest SHA from the
  normal authenticated geography endpoint. `sourceBounds` are the
  independent source-only enclosure(s) of all authored location/
  approach material (not reference answers); `shards` map every
  intersecting manifest shard ID to its exact byte descriptor. The
  stock Geography contract verifies the same release ID, shard
  ID/unique paths, byte sizes and SHA. The operator matches the
  private seed current release and copies all intersecting shard
  files into the new private root (512 MiB cap). Missing scope,
  missing shard or mismatched release is held. No live geography
  mount or full mutable store copy. Other real geography endpoint
  needs that cannot be served by the frozen input are reported as
  missing, not treated as verified source absence.

First host action is a bounded **nonmutating plan** with exact transfer,
read access, local images, source SHA, seed/blueprint SHA and geography
selection checks:

    python -B engineering_replay_cold.py plan-parent --root "$A" \
        --spec "$SPEC" --spec-sha "$SPEC_SHA"

The result includes `planSha256` (canonical plan excluding that field).
After independent approval, same inputs:

    python -B engineering_replay_cold.py provision --root "$A" \
        --spec "$SPEC" --spec-sha "$SPEC_SHA" --approve-plan "$PLAN_SHA"

It executes the stock R5 cold schema/credential/start recipe: audited
private seeds, true PG17 and owner/Catalog/Platform/RockDev/native
roles, normal fixture TLS/API listeners; source-free census; exact
published geography binding; source settings paused, engine API only
(no reader thread, no provider authority, no copied source mounted).
Runtime tree is materialized with trusted Git archive of selected
normal code and separately compiled bundle. No .git, gold, baselines,
or independent reference material in candidate container. The image
fallback gold directory is masked read-only. The ordinary source is
mounted only inside the separate trusted transient controller during
intake:

    python -B engineering_replay_cold.py admission --root "$A" \
        --spec "$SPEC" --spec-sha "$SPEC_SHA" \
        --roster "$ROSTER" --roster-sha "$ROSTER_SHA"

This calls the existing ordinary upload/chunk/complete through the
actual private HTTP worker API, checks source-bound owner HTTP snapshot
using explicit TLS CA + scoped private read credential and PostgreSQL
zero census while the deterministic worker is stopped. It records
real envelope bytes and IDs. The controller has no candidate source
mount and is retired before snapshot. No retries after an ambiguous
upload. Use its zeroCensus descriptor, actual `checkpoint` step and
ordinary admission collector above. Then retire original exact peers
and network, retaining the independently verified snapshot:

    python -B engineering_replay_cold.py retire-parent --root "$A" \
      --roster "$ROSTER" --roster-sha "$ROSTER_SHA" --active-sha "$PARENT_ACT_SHA" \
      --state-manifest "$PHYSICAL_STATE" --state-sha "$STATE_SHA" \
      --checkpoint "$CHECKPOINT" --checkpoint-sha "$CHECKPOINT_SHA" --remove-stage

The external stage can be deleted only after the copied bytes and
three actual checkpoint wrappers verify. Repeat for the three exact
originals sequentially. A partial failed start is retained under its
single-use intent; independent exact cleanup is necessary, no blind
retry.

### Real fork and pure observer

After stock collector prepare, each planned baseline/candidate case
restores the exact common source ID, edition ID and original and
distinct private physical runtime. After `restore`, materialize runtime
from independently compiled exact case spec `{repo,commit,tree,assembler,
compilerReceipt}`:

    python -B engineering_replay_cold.py materialize-fork --root "$A" \
       --runtime-spec "$RUNTIME" --runtime-spec-sha "$RUNTIME_SHA" --active-sha "$ACTIVE_SHA"

Use `launch-fork` and `verify-fork` above. The latter now verifies
every runtime file against the trusted case manifest, **not** a
mounted Git repo. A new owner/process id belongs to each fork.

    python -B engineering_replay_run.py --root "$A" --plan "$PLAN" \
      --plan-sha "$PLAN_SHA" --trust "$TRUST" --trust-sha "$TRUST_SHA" \
      --roster "$FORK_ROSTER" --roster-sha "$ROSTER_SHA" \
      --active-sha "$ACTIVE_SHA" --fork-sha "$FORK_SHA" --actor "$FIXTURE_ACTOR" \
      --timeout-seconds 3600

This restores the normal ephemeral archive/native reader listeners,
starts stock engine main and verifies actual deterministic scheduler
health while source remains paused. The one qualification-only pause
transition opens the exact restored unique source, without per-climb
selectors, facts/owner writes by the operator, or reader shortcut.
The source worker runs normal discovery/reader/assembly/delivery.

Pure observer runs separately on an internal engine-only network
with dedicated original-bound read token, unchanged stock service
main, read-only operator pause/control and independently retained
SQLite; it gets no database/owner/provider credentials or candidate
code. A complete scan must cover every current section and inventory
ID after source settlement. The output includes hold keys/codes and
first-seen/progress ages only, not evidence capability handles.
An error/pressure stop or deadline parks future technical work;
active in-flight jobs must reach a safe boundary before retirement.
No source or owner receives another upload for the fork.

Once frozen, a separate trusted HTTP readback controller pages every
enrolled section, rejects shifted/missing/duplicate roster, retrieves
actual owner snapshot, and looks up every acknowledged exact sealed
receipt by idempotency key and payload hash (must match local receipt
bytes). It separately accounts non-delivered seals and records raw
HTTP digests. The output `cold-run-unscored-<runId>.json` is real
data but intentionally **not** a passing qualification. An independent
checker (not candidate/observer) must still read the captured source
photos and current owner/media/app data and produce actual field,
trace, topology and independent reference proof for each enrolled
scope; current source evidence bodies must be verified through the
normal read-only owner/media/observer contracts, as specified by the
existing gate. Never infer those proofs from ledger declarations
or the result count. To bind independent checker descriptors:

    python -B engineering_replay_seal_run.py --root "$A" \
      --plan "$PLAN" --trust "$TRUST" --case-id "$CASE_ID" \
      --unscored "$UNSCORED" --checks "$CHECKER_DESCRIPTOR_MAP"

It verifies exact independent source/section/commit/reference/owner/
ledger/receipts binding and produces the standard case result for
unchanged collector seal. Six distinct actual results required. No
promotion is done here. After the independent evidence is retained,
retire exact fork peers/network/stage with `retire ... --remove-stage`.
Do not retire an in-flight ordinary source job.

Local controls run 26 tests (one optional real earlier admission skip):
```
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=workers/guide_observer:workers/guide_observer/tests \
python -m unittest test_engineering_replay_cold test_engineering_replay_physical test_engineering_full_replay
```
Includes actual retained stock template compilation, real Git archive
with protected-file exclusions, local physical copies and mutation
controls, exact synthetic frozen shard bounds/hash, pure SQLite state
(no capability export), and full pagination negative controls. It is
not a real host replay or model study. First host plan should need
roughly 1–3 minutes if the actual pinned source and graph bytes are
ready; allow 10–15 minutes uninterrupted for first parent provisioning,
upload and physical checkpoint, depending on guard/storage. Each
actual baseline/candidate ordinary run needs its own bounded source
processing window (default one hour), only one active at a time.
