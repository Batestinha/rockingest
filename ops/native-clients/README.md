# Native provider client pins

This file set belongs to the normal external-engineering/release path. All
carrying images use one immutable `pins.json`, with exact official stable npm
tarball URL, SHA-512 SRI, SHA-1, metadata digest and version. The applicable
Linux x64 platform package(s), including native aliased Codex, are separately
pinned. The automation role has the same three providers as before; the
engine additionally carries Grok. The Debian glibc profile explicitly does
not install the separately pinned Claude musl artifact. An unsupported
architecture fails instead of downloading an unpinned native executable.

Build with the existing guarded release tool, not an independent builder.
The same stock installer supports an empty private staging prefix:
`node ops/native-clients/install.mjs engine /absolute/staging/prefix ops/native-clients/pins.json`
(or `auto_patch`). It streams official HTTPS tarballs directly and checks SHA-512/SHA-1 before
extracting into the package prefix; no npm pack, repack, cache rewrite, or
unbounded install script. The default aggregate active I/O pacing is 4 MiB/s
(`ROCKINGEST_NATIVE_IO_MIB_PER_SECOND`, 1–16); an independently provisioned
read-only exact tarball directory can be supplied using
`ROCKINGEST_NATIVE_TARBALL_DIR` (files named <sha1>.tgz, always reverified).
One archive is downloaded and removed at a time. Streaming extraction avoids
a second full unpack/tree and does not fsync every small file.

Claude uses the official hard-link binary placement. Grok uses the official
portable sibling native executable link with streamed, verified Brotli
decompression; it does not duplicate the large binary into a transient HOME
or install user-specific config. Both claimed installed native binaries are
reopened by actual digest and version. Grok's exact regular @iarna/toml
dependency and Gemini's official optional @lydell/node-pty wrapper and Linux
artifact are separately pinned and checked. Gemini's other optional legacy
PTY and OS keychain packages are not part of this private isolated
tool-free native profile; no unpinned build scripts or system keychain
access are introduced. An upstream dependency/entrypoint change outside
these declared supported Linux shapes fails before an image can qualify.

## Guarded daily role package/release adapter

The daily maintenance coordinator consumes the trusted, root-owned
release-decision contract including the candidate clean isolated Git source,
the corresponding current direct-release Git source, exact candidate commit
and tree, stage path, current signed RockSuite release SHA, official metadata
receipt and native pin file SHA. The unattended candidate modifies only
ops/native-clients/pins.json; changes to the installer, Dockerfiles, schemas,
reader, verification or routing policy require their own ordinary release.
A clean locally prepared candidate is allowed before qualification. The
ordinary stock build expects its isolated local main ref to point to that
candidate; the remote main is not changed at this stage.

The stock adapter commands are:

    python3 -B ops/native-clients/release.py plan --plan <decision.json> --sha256 <decision-sha>
    python3 -B ops/native-clients/release.py build --plan <sealed-plan.json> --sha256 <plan-sha> --role engine
    python3 -B ops/native-clients/release.py build --plan <sealed-plan.json> --sha256 <plan-sha> --role automation
    python3 -B ops/native-clients/release.py qualify --plan <sealed-plan.json> --sha256 <plan-sha>
    python3 -B ops/native-clients/release.py promote --plan <sealed-plan.json> --sha256 <plan-sha> --qualification <qualification.json> --qualification-sha <sha> --approval <approval.json> --approval-sha <sha>
    python3 -B ops/native-clients/release.py verify --plan <sealed-plan.json> --sha256 <plan-sha> --qualification <qualification.json> --qualification-sha <sha>

The coordinator's actual route catalogue/canaries separately populate the
native-client release approval, binding exact immutable images, route, account,
model, reasoning settings and tasks. A preserved current assignment requires
successful current-route verification but no claim of an improved model.
Changing assignments requires a separately qualified independent paired result.
No task-supplied commands, model credentials or provider traffic enter role
packaging or offline image verification.

Each plan reads the actual current direct source and immutable engine and
automation identities. A source-only operations integration may retain an
earlier immutable engine image iff its exact ancestor changed only documented
operational (not package/installer or runtime) source paths. The package image
revision is kept distinct from the deployed source commit. A normal daily
candidate adds one verified fresh-prefix package layer over the exact active
engine base; all four canonical client command paths point to the newly
verified package bytes. The previous inherited package layers still exist
and are not represented as deleted. The automation image uses the stock
complete build for genuine dependency changes, with three applicable provider
clients (Grok currently engine-only). Both are independently probed in
networkless read-only containers as their actual unprivileged role UID,
including exact installed official artifact and CLI verification. No
automated compaction or base replacement occurs near the layer cap.

Deployment uses the stock direct-release command, after the coordinator
successfully publishes the checked fast-forward source commit to authenticated
remote main. The adapter re-reads remote main under the activation lease,
verifies the staged current release and private assignment/role evidence,
and uses --expected-current with exact immutable engine and automation refs.
The active native schema, settings, signed public app set, four retired
automatic units, six-role topology and other images stay unchanged.
Rollback uses the matching previous clean source and exact immutable prior
engine and automation refs through stock direct-release; an elapsed canary
cannot invalidate that existing rollback authority. If a prior automatic
role is not actually reconstructible/immutable, normal daily qualification
holds rather than pretending rollback readiness. The one-time disabled-role
migration from the historical missing tag is a separately evidenced operator
transition, not a daily default.

Use the same plan after a pressure deferral: exit 75 and the typed deferral
state give the next fresh nonstarving pressure witness trigger. Completed
role receipts are verified and reused; a known published exact manifest can
resume qualification after interruption without rebuilding. Unknown prior
publication, conflicting tag, nonidentical current source, cancelled build
without an authentic immutable result, altered role receipt, or no rollback
image remains an explicit hold. Never retry a cold build simply because
pressure refused it. Every heavy build uses the installed shared
topomare-guarded-build and a realistic independent expected growth. Watch
exact buildx child PID; at a protected pressure deferral or >8 kernel full
admit no next step. No direct owner or source writes and no source import
activation arise from the adapter.

## Actual workstation board relay

The canonical inter-agent board and installed host CLI/cache evidence are on
Fedora, not on Strongsidecar. The scheduler must call the stock
ops/native-clients/board-relay.py commands on Strongsidecar:

    acquire --attempt <64hex> --expected-end <ISO-8601 UTC>
    heartbeat --attempt <64hex>
    release --attempt <64hex> --outcome completed|blocked
    observe --attempt <64hex>

Each command waits for an exact durable acknowledgment from the real Fedora
workstation (up to 75 seconds). Root-only Strongsidecar queue is
/var/lib/topomare/rockingest/native-client-update/board-relay/queue.sqlite.
Each acquired/heartbeat reply carries actual board line SHA and deadline;
never treat a timeout, stale board, missing relay, unclear active line or WABP
release as permission. Renew before each stage and do not start further work
on a blocked/stale lease. If presently running a guarded or paid operation,
finish/stop it at its normal safe boundary; never remove another lease.
Release removes only the exact updater line under the shared flock and moves
it to Done; no other active or done lines are edited. Ambiguous or stale other
agent lines are not presumed inactive. The Strongsidecar heavy/pressure/storage
leases remain mandatory even with a valid board claim.

Fedora installation (normal workstation user, not root):

    install -d -m 0700 "$HOME/.local/libexec" "$HOME/.local/state/topomare-native-client-relay"
    install -d -m 0700 "$HOME/.config/systemd/user"
    install -m 0700 ops/native-clients/board-relay.py "$HOME/.local/libexec/topomare-native-client-board-relay.py"
    install -m 0644 ops/native-clients/topomare-native-client-board-relay.service "$HOME/.config/systemd/user/"
    systemctl --user daemon-reload
    systemctl --user enable --now topomare-native-client-board-relay.service

The existing workstation SSH alias strongsidecar must pass noninteractive
BatchMode and strict pinned host-key checks. The relay only invokes the exact
root-owned deployed stock script path through sudo -n, with pull or ack and
bounded JSON on stdin; no provider connection material is transferred. The
workstation stores one root-scoped request/receipt pair per actual event in
its private state directory for ack retry. To keep relay alive when logged
out, use the workstation's approved systemd user lingering policy if not
already configured. An absent or incompatible host script safely defers the
relay. The only authoritative plan is the actual board under
/home/sidecar/agent-guidelines/.agent-board.lock.

Observe records Fedora's actual available CLI versions in empty private
HOME and no account token, plus the known bounded native Codex model cache
if fresh and from the installed client version. It emits only listed model
identifiers/reasoning efforts, freshness, digest, and explicit identity
confidence: cache-declared but not independently bound to a Strongsidecar
subscription. Other clients lacking a genuine local cache report unknown,
not “no available models.” This observation is not a billing/provider
assignment or vision/schema commission. The native account route check remains
independently mandatory.

A fresh unrelated WABP/global signed release-set pointer need not invalidate
completed native image packaging. Re-read and authenticate the entire new
global set and its stock validators, then compare exact RockDB, RockDev and
(if explicitly present in the signed set) Rockexplorer service descriptors,
all relevant canonical image identities and active container observations,
and the installed signing tool bytes. Only the global-set SHA itself may
differ; any relevant image, layout/config/owner service or tool difference
holds the existing plan. The observed new signed-set SHA is retained in the
next actual qualification/activation witness. No bypass of WABP board or
application pressure priority.

Board lease conflict detection uses affirmative terminal/handoff evidence,
not age. Direct DONE and explicit no-running-work handoffs are inactive;
genuine unrelated Pixel/local fixtures and source-only preparations do not
block a heavy slot. Newer same-owner exact task-artifact installation
plus explicit later handback/withdrawal can discharge an old Active line;
a newer claim, mismatched owner/task or ambiguous stale lease remains a
blocker. The real current board is never edited except the updater's own
exact active/done line. A resumed attempt can acquire a new board epoch
after releasing a previous blocked epoch, retaining every prior acknowledgment.

The Fedora Claude observation uses the normally logged-in official client
with a metadata-only initialize control record, no user/assistant turn,
session persistence, tools or MCP; it validates the matching response and
accepts only a benign ui_invalidate ancillary event. Auth status and control
account identity may be compared in memory, but no account identifier,
session diagnostic, email or settings are emitted. Concrete resolved model
IDs and alias labels are separate fields; if only a label is returned it is
not called a concrete entitlement. The local authenticated account is not
asserted identical to any Strongsidecar subscription. The current assigned
candidate-image route canaries and actual six independent old/new check
rosters still govern stronger-model eligibility.

After a lost activation acknowledgement, the same approved transition may
reconcile the exact current direct source, immutable role identities, stock
active receipt and original private intent without issuing another deploy.
A previously settled receipt is retained byte-for-byte. An earlier intent
whose actual stock outcome remains the prior source is an explicit custody
hold, not a second blind activation. Verified current readback classifies
prior_active, candidate_active or rollback_active and includes the actual
stock receipt digest when applicable. A healthy recreation of an unchanged
signed reader container is an observation, not an app semantic revision;
the current container must independently pass stock verification with exact
same image/config service and its current identity remains in the witness.

The Fedora Grok visibility check uses the normally logged-in official
grok models metadata command, not an empty-home fallback or a model turn.
It requires the explicit logged-in header and exact available/default model
roster, emits only concrete model IDs (reasoning effort unknown), and does
not bind the workstation login to any remote provider account. The user unit
is ordered by the normal default target dependency, never After=default.target
while also WantedBy it.

### Low-I/O native engine packaging

The daily engine adapter installs the four signed-off packages once into a
new pins-digest-specific final directory using the exact official Node base
from the stock Dockerfile. The sole guarded RUN bind-mounts the already
reviewed installer and pin roster and publishes the actual resulting Node
runtime manifest. The independent registry composer checks the exact five
official Node layer descriptors/diff IDs and the inherited metadata, streams
the new tar layer at a bounded rate without extraction, rejects unrelated
paths/whiteouts and escaping links, and checks the installed pin/installer,
native build receipt and executable hashes. It then attaches only that
new filesystem layer to the exact active engine manifest; the older
engine layers are authenticated by descriptor and HEAD only. Runtime
configuration, other layers and history are preserved except the intended
release label/engine revision. Canonical global command/package links
point to the new pinned prefix. Previous isolated pins-digest prefixes
are part of the retained base history; these are not canonical entrypoints
or a claim that historic layer bytes have been removed. Current pins and
execution are still re-opened from the final immutable image in the stock
network-disabled non-root check. The normal cold automation recipe remains
separate. A published pending payload may resume its composition without
repeating a native install; an unproven prior push or differing tag is a
hold, not a force overwrite. A stock Node base update also requires
independently refreshed raw manifest/config, not a floating base assumption.

The daily build subprocess requires the inherited, already exclusively
locked stock heavy-work file descriptor (`ROCKINGEST_HEAVY_WORK_FD`).
The release operator independently checks the stock root-owned file's
device/inode against the inherited FD and the Linux open-file-description
FLOCK record, without acquiring or unlocking it. The FD enters the exact
stock guarded build/pull/push/composition wrapper, so an unresolved process
or its supervised work cannot release the slot merely because the updater
or release operator exited. Timeout defers to exact guard reconciliation;
it does not terminate the stock wrapper. Activation instead takes its
own normal nonblocking host lock and refuses an inherited lock; a busy
slot returns a typed pre-dispatch deferral before activation intent.
