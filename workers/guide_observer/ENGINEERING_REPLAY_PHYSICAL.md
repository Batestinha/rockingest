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
- `candidateCodeRoot`: relative exact Git worktree bound read-only at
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
the pinned reader tree using a real independent clean Git checkout;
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
and exact clean candidate commit and tree at its read-only mount. It returns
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
